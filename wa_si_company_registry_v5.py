#!/usr/bin/env python3
"""Slovenian business lookup, stage 1. No checkout, network listener or fiscal calls.
Source: FURS public business taxpayer lists and Opisi_datotek.txt.
"""
import argparse
import contextlib
import csv
import unicodedata
import datetime as dt
import fcntl
import io
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import urllib.request
import zipfile

BASE = 'https://www.fu.gov.si/fileadmin/prenosi/'
SOURCES = {'PO': BASE+'DURS_zavezanci_PO_csv.zip', 'DEJ': BASE+'DURS_zavezanci_DEJ_csv.zip'}
MAX_BYTES = 100 * 1024 * 1024
DEFAULT_DB = Path.home()/'.local/share/wa-company-registry/si_companies.sqlite3'


def normalize_tax(value):
    n = str(value).strip().upper()
    if n.startswith('SI'): n = n[2:]
    if not re.fullmatch(r'[1-9][0-9]{7}', n):
        raise ValueError('Enter an eight-digit Slovenian tax number')
    # Existence is established by exact registry lookup, not a checksum alone.
    return n


# Column indices verified against actual FURS CSV files on Tropicarium.
LAYOUT = {'PO': (10, 2, 3, 6, 7), 'DEJ': (6, 0, 1, 3, 4)}


def header_text(value):
    return ''.join(c for c in unicodedata.normalize('NFKD',value.casefold())
                   if not unicodedata.combining(c))


def validate_header(row,kind):
    width, tax, reg, name, addr = LAYOUT[kind]
    if len(row)!=width:
        raise ValueError(f'{kind}: expected {width} header columns, got {len(row)}')
    h=[header_text(x) for x in row]
    if not ('davc' in h[tax] and 'matic' in h[reg] and
            any(x in h[name] for x in ('ime','naziv','firma')) and 'naslov' in h[addr]):
        raise ValueError(f'{kind}: unexpected header field names; inspect header before importing')


def validate_registration(value):
    # FURS PO includes blank, numeric and non-numeric identifiers.
    # Preserve the source text; this field is not the lookup key.
    if len(value)>10 or any(unicodedata.category(c).startswith('C') for c in value):
        raise ValueError('Invalid registration identifier')


def parse_row(row,kind):
    width,tax_i,reg_i,name_i,addr_i = LAYOUT[kind]
    if len(row)!=width:
        raise ValueError(f'Expected {width} columns, got {len(row)}')
    tax=normalize_tax(row[tax_i])
    reg=row[reg_i].strip()
    validate_registration(reg)
    name,addr=(' '.join(row[i].split()) for i in (name_i,addr_i))
    if not name or not addr:
        return None  # incomplete registry record; not safe to offer for invoices
    if any(unicodedata.category(c)=='Cc' for c in name+addr):
        raise ValueError('Unexpected control character')
    return tax,reg,name,addr,kind


def get_zip(url):
    request = urllib.request.Request(url, headers={'User-Agent':'WA-Company-Registry/1.0'})
    with urllib.request.urlopen(request, timeout=60) as response:
        if not response.geturl().startswith('https://www.fu.gov.si/'):
            raise ValueError('Unexpected source redirect')
        data = response.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES: raise ValueError('Archive size limit exceeded')
    return data


@contextlib.contextmanager
def archive_stream(data,extension):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members=[x for x in archive.infolist() if not x.is_dir() and x.filename.lower().endswith(extension)]
        if len(members)!=1 or members[0].file_size>MAX_BYTES:
            raise ValueError('Unexpected archive layout or size: '+extension)
        with archive.open(members[0]) as raw:
            with io.TextIOWrapper(raw,encoding='utf-8-sig',errors='strict',newline='') as stream:
                yield stream


def paired_rows(data,kind):
    # Both FURS snapshots contain one physical record per line.
    # Abort on missing lines, order changes or inconsistent identifiers.
    width,ti,ri,ni,ai=LAYOUT[kind]
    with archive_stream(data['csv'],'.csv') as cs, archive_stream(data['txt'],'.txt') as ts:
        header=next(cs,'')
        validate_header(next(csv.reader([header],delimiter=';',strict=True),[]),kind)
        csv_lines=(x for x in cs if x.strip())
        txt_lines=(x for x in ts if x.strip())
        for i,(cl,tl) in enumerate(itertools.zip_longest(csv_lines,txt_lines),2):
            if cl is None or tl is None:
                raise ValueError(f'{kind}: CSV/TXT record counts differ at row {i}')
            tl=tl.rstrip('\r\n')
            # Numeric identifiers precede all free-text fields in both CSV layouts.
            prefix=cl.split(';',ri+1)[:ri+1]
            if len(prefix)!=ri+1:
                raise ValueError(f'{kind}: missing identifier columns at row {i}')
            try:
                fields=next(csv.reader([';'.join(prefix)],delimiter=';',strict=True))
                tax=normalize_tax(fields[ti])
                reg=fields[ri].strip()
                validate_registration(reg)
                text_tax=normalize_tax(tl[4:12] if kind=='PO' else tl[0:8])
                text_reg=(tl[13:23] if kind=='PO' else tl[9:19]).strip()
            except (ValueError,IndexError,csv.Error):
                raise ValueError(f'{kind}: invalid identifier layout at row {i}') from None
            if (tax,reg)!=(text_tax,text_reg):
                raise ValueError(f'{kind}: CSV/TXT identifiers differ at row {i}; snapshots may be out of sync')
            try:
                row=next(csv.reader([cl],delimiter=';',quotechar='"',strict=True))
                if len(row)!=width:
                    row=None
            except csv.Error:
                row=None
            if row is not None:
                if normalize_tax(row[ti])!=tax or row[ri].strip()!=reg:
                    raise ValueError(f'{kind}: inconsistent parsed identifiers at row {i}')
            yield i,tax,reg,row,tl


def norm_field(value):
    return ' '.join(value.split())


def text_fields(line,layout):
    n,a,e=layout
    return norm_field(line[n:a]),norm_field(line[a:e])


def calibrate(data,kind,minimum=1):
    # FURS documentation uses approximate/inconsistent offsets. Determine
    # actual offsets using independently parsed, identifier-matched CSV rows.
    # A candidate must reproduce BOTH fields exactly.
    ns=range(40,45) if kind=='PO' else range(25,30)
    starts=range(139,147) if kind=='PO' else range(305,312)
    candidates=[(n,a,a+w) for n in ns for a in starts for w in range(112,117)]
    checked=0
    _,_,_,ni,ai=LAYOUT[kind]
    for i,tax,reg,row,tl in paired_rows(data,kind):
        if row is None: continue
        target=(norm_field(row[ni]),norm_field(row[ai]))
        if not all(target): continue
        candidates=[c for c in candidates if text_fields(tl,c)==target]
        if not candidates:
            raise ValueError(f'{kind}: no TXT layout agrees with CSV company fields at row {i}')
        checked+=1
        if checked>=1024: break
    if checked<minimum or not candidates:
        raise ValueError(f'{kind}: insufficient clean CSV records for TXT layout validation')
    return candidates,checked


def iter_dej_records(data,stats):
    # DEJ CSV has a consistent, independently inspected six-column layout.
    # TXT is an identifier cross-check, not an authority for free-text slices.
    stats.update({'strategy':'strict_csv_with_txt_identifier_check',
                  'identifier_verified':0,'csv_records':0,
                  'non_numeric_registration':0,'txt_lengths':{},
                  'csv_recovered_from_txt':0})
    for i,tax,reg,row,tl in paired_rows(data,'DEJ'):
        stats['records']+=1
        stats['identifier_verified']+=1
        length=str(len(tl))
        stats['txt_lengths'][length]=stats['txt_lengths'].get(length,0)+1
        if not reg: stats['missing_registration']+=1
        elif not reg.isascii() or not reg.isdigit(): stats['non_numeric_registration']+=1
        if row is None:
            raise ValueError(f'DEJ: malformed CSV at record {i}; previous database preserved')
        try: record=parse_row(row,'DEJ')
        except ValueError as exc:
            raise ValueError(f'DEJ: invalid CSV fields at record {i}: {exc}') from None
        stats['csv_records']+=1
        if record is None:
            stats['incomplete']+=1
            continue
        yield record


def iter_records(data,kind,stats):
    if kind=='DEJ':
        yield from iter_dej_records(data,stats)
        return
    stats['strategy']='csv_with_txt_field_validation_and_recovery'
    candidates,checked=calibrate(data,kind)
    stats['calibration_rows']=checked
    stats['csv_recovered_from_txt']=0
    stats['csv_verified']=0
    stats['non_numeric_registration']=0
    stats['txt_lengths']={}
    stats['field_conflicts']=0
    stats['ambiguous_recovery']=0
    stats['excluded_row_examples']=[]
    _,_,_,ni,ai=LAYOUT[kind]
    for i,tax,reg,row,tl in paired_rows(data,kind):
        stats['records']+=1
        length=str(len(tl))
        stats['txt_lengths'][length]=stats['txt_lengths'].get(length,0)+1
        if not reg: stats['missing_registration']+=1
        elif not reg.isascii() or not reg.isdigit(): stats['non_numeric_registration']+=1
        if row is not None:
            name,addr=norm_field(row[ni]),norm_field(row[ai])
            matched=[c for c in candidates if text_fields(tl,c)==(name,addr)]
            if not matched:
                # Do not let one discordant name/address invalidate an otherwise
                # sound registry or poison the candidate layouts. Exclude it.
                stats['field_conflicts']+=1
                if len(stats['excluded_row_examples'])<20:
                    stats['excluded_row_examples'].append({'row':i,'reason':'field_conflict'})
                continue
            candidates=matched
            stats['csv_verified']+=1
        else:
            values={text_fields(tl,c) for c in candidates}
            if len(values)!=1:
                stats['ambiguous_recovery']+=1
                if len(stats['excluded_row_examples'])<20:
                    stats['excluded_row_examples'].append({'row':i,'reason':'ambiguous_recovery'})
                continue
            name,addr=values.pop()
            stats['csv_recovered_from_txt']+=1
        if not name or not addr:
            stats['incomplete']+=1
            continue
        if any(unicodedata.category(c)=='Cc' for c in name+addr):
            raise ValueError(f'{kind}: control character at row {i}')
        yield tax,reg,name,addr,kind
    stats['validated_txt_layouts']=[list(c) for c in candidates]
    excluded=stats['field_conflicts']+stats['ambiguous_recovery']
    if excluded > max(10, stats['records']*0.001):
        raise ValueError(f'{kind}: excessive CSV/TXT field disagreements or ambiguous recoveries ({excluded}/{stats["records"]}); previous database preserved')


def build_db(path, archives, min_rows=10000):
    path = Path(path).resolve()
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp = tempfile.mkstemp(prefix='.registry-',suffix='.sqlite3',dir=path.parent)
    os.close(fd)
    try:
        with contextlib.closing(sqlite3.connect(tmp)) as db:
            db.execute('CREATE TABLE companies(tax_number TEXT,registration_number TEXT,name TEXT,address TEXT,source_kind TEXT,PRIMARY KEY(tax_number,registration_number,name,address,source_kind)) WITHOUT ROWID')
            db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            counts={}
            stats={}
            for kind,data in archives.items():
                stats[kind]={'records':0,'incomplete':0,'missing_registration':0}
                before=db.total_changes
                db.executemany('INSERT OR IGNORE INTO companies VALUES(?,?,?,?,?)',iter_records(data,kind,stats[kind]))
                counts[kind]=db.total_changes-before
                if stats[kind]['incomplete'] > max(10, stats[kind]['records'] * 0.1): raise ValueError(f'{kind}: unexpectedly many incomplete records')
                if counts[kind]<min_rows: raise ValueError(f'{kind}: suspiciously few records: {counts[kind]}')
            if set(counts)!=set(SOURCES): raise ValueError('Both business lists are required')
            db.executemany('INSERT INTO metadata VALUES(?,?)', [('refreshed_at',dt.datetime.now(dt.timezone.utc).isoformat()),('counts',json.dumps(counts)),('import_stats',json.dumps(stats))])
            db.commit()
            if db.execute('PRAGMA integrity_check').fetchone()!=('ok',): raise ValueError('Integrity check failed')
        with open(tmp,'rb') as f: os.fsync(f.fileno())
        os.chmod(tmp,0o600)
        os.replace(tmp,path)
        dirfd=os.open(path.parent,os.O_RDONLY)
        try: os.fsync(dirfd)
        finally: os.close(dirfd)
        return counts
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def refresh(path):
    path=Path(path).resolve()
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(path.parent/'.refresh.lock',os.O_CREAT|os.O_RDWR,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return build_db(path,{k:{'csv':get_zip(url),'txt':get_zip(url.replace('_csv.zip','.zip'))} for k,url in SOURCES.items()})
    finally: os.close(fd)


def open_registry(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)


def status(path):
    with contextlib.closing(open_registry(path)) as db:
        meta=dict(db.execute('SELECT key,value FROM metadata'))
    age=(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(meta['refreshed_at'])).total_seconds()/3600
    return {'refreshed_at':meta['refreshed_at'],'counts':json.loads(meta['counts']),'import_stats':json.loads(meta.get('import_stats','{}')),'age_hours':round(age,2),'fresh':0<=age<=48}


def lookup(path,tax):
    tax=normalize_tax(tax)
    with contextlib.closing(open_registry(path)) as db:
        db.row_factory=sqlite3.Row
        db.execute('BEGIN')
        stamp=db.execute("SELECT value FROM metadata WHERE key='refreshed_at'").fetchone()[0]
        age=(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(stamp)).total_seconds()/3600
        if not 0<=age<=48: raise RuntimeError('Registry is stale; refresh before lookup')
        rows=[dict(r) for r in db.execute('SELECT * FROM companies WHERE tax_number=? ORDER BY name,address,registration_number,source_kind',(tax,))]
    # Multiple registrations may share a tax number: do not auto-select.
    return {'source':'FURS','refreshed_at':stamp,'matches':rows,'status':'not_found' if not rows else 'found' if len(rows)==1 else 'ambiguous'}


def self_test():
    def pack(kind,tax,reg,name,addr,bad=False,txt_name=None):
        out=io.StringIO(newline='')
        w=csv.writer(out,delimiter=';')
        if kind=='PO':
            w.writerow(['Zastavica','DDV','Davčna številka zavezanca','Matična številka','Datum','Dejavnost','Ime zavezanca','Naslov zavezanca','Urad','Status'])
        else:
            w.writerow(['Davčna številka','Matična številka','Glavna dejavnost','Ime zavezanca','Naslov zavezanca','Davčni urad'])
        txt=[]
        def record(t,r,n,a,malformed=False):
            if kind=='PO':
                prefix=f'  * {t} {r:10} 01.01.2020 99.999 '
                row=['','*',t,r,'01.01.2020','99.999',n,a,'01','']
                text=prefix+n.ljust(100)+' '+a.ljust(114)+'01'+('123456789' if r=='XX 123456' else '')
            else:
                prefix=f'{t} {r:10} 99.999 '
                row=[t,r,'99.999',n,a,'01']
                text=prefix+(txt_name if txt_name is not None else n).ljust(280)+' '+a.ljust(114)+'01'
            txt.append(text+'\n')
            if malformed:
                # A non-delimiter following a quoted field is illegal CSV.
                out.write(';'.join(row)+'\n')
            else:
                w.writerow(row)
        record(tax,reg,name,addr)
        if bad:
            record('67890123','XX 123456','FOREIGN ENTITY','Ulica 4, 4000 Kranj')
            record('78901234','12-34-5678','OTHER ENTITY','Ulica 5, 5000 Nova Gorica')
        if bad:
            # One full-width reference record disambiguates field boundaries.
            # No real company or tax data in this fixture.
            record('56789012','5678901000','N'*100,'A'*114)
        if bad:
            record('45678901','4567890000','"BAD" NAME d.o.o.','Ulica 8, 8000 Novo mesto',True)
        def zipped(filename,content):
            b=io.BytesIO()
            with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
                z.writestr(filename,content.encode('utf-8-sig'))
            return b.getvalue()
        return {'csv':zipped('fixture.csv',out.getvalue()),'txt':zipped('fixture.txt',''.join(txt))}
    assert parse_row(['','','12345678','','','','Company','Address','',''],'PO')[1]==''
    assert parse_row(['12345678','','','Name','',''],'DEJ') is None
    try: validate_header(['x']*10,'PO')
    except ValueError: pass
    else: raise AssertionError('Unexpected header accepted')
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'test.sqlite3'
        # Force a quotation error after a correctly formatted row.
        a={'PO':pack('PO','12345678','1234567000','TEST Ž; "quoted" d.o.o.','Ulica 1, 2000 Maribor',bad=True),'DEJ':pack('DEJ','23456789','2345678000','TEST Č s.p.','Ulica 2, 1000 Ljubljana',txt_name='TEST Č druga oblika')}
        assert build_db(p,a,min_rows=1)=={'PO':5,'DEJ':1}
        assert lookup(p,'SI12345678')['matches'][0]['name']=='TEST Ž; "quoted" d.o.o.'
        assert lookup(p,'23456789')['matches'][0]['name']=='TEST Č s.p.'
        assert lookup(p,'45678901')['matches'][0]['name']=='"BAD" NAME d.o.o.'
        assert status(p)['import_stats']['PO']['csv_recovered_from_txt']==1
        assert lookup(p,'67890123')['matches'][0]['registration_number']=='XX 123456'
        assert lookup(p,'78901234')['matches'][0]['registration_number']=='12-34-5678'
        assert status(p)['import_stats']['PO']['non_numeric_registration']==2
        assert status(p)['import_stats']['DEJ']['identifier_verified']==1
        assert status(p)['import_stats']['DEJ']['csv_records']==1
        before=p.read_bytes()
        # A DEJ identifier mismatch must still reject the complete refresh.
        wrong_dej=pack('DEJ','98765432','2345678000','TEST Č s.p.','Ulica 2, 1000 Ljubljana')
        try: build_db(p,{'PO':a['PO'],'DEJ':{'csv':wrong_dej['csv'],'txt':a['DEJ']['txt']}},min_rows=1)
        except ValueError: pass
        else: raise AssertionError('DEJ identifier mismatch accepted')
        assert p.read_bytes()==before
        # A malformed DEJ CSV must never be treated as a valid record.
        malformed_dej=pack('DEJ','23456789','2345678000','TEST Č s.p.','Ulica 2, 1000 Ljubljana')
        with archive_stream(malformed_dej['csv'],'.csv') as stream:
            header=next(stream)
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('fixture.csv',header+'23456789;2345678000;99.999;"BAD" NAME;Address;01\n')
        malformed_dej['csv']=out.getvalue()
        try: build_db(p,{'PO':a['PO'],'DEJ':malformed_dej},min_rows=1)
        except ValueError: pass
        else: raise AssertionError('Malformed DEJ CSV accepted')
        assert p.read_bytes()==before
        try: build_db(p,{'PO':a['PO'],'DEJ':{'csv':b'broken','txt':a['DEJ']['txt']}},min_rows=1)
        except zipfile.BadZipFile: pass
        else: raise AssertionError('Invalid refresh accepted')
        assert p.read_bytes()==before
        wrong=pack('PO','34567890','3456789000','NEW COMPANY d.o.o.','Ulica 3, 3000 Celje')
        try: build_db(p,{'PO':{'csv':wrong['csv'],'txt':a['PO']['txt']},'DEJ':a['DEJ']},min_rows=1)
        except ValueError: pass
        else: raise AssertionError('Mismatched snapshots accepted')
        assert p.read_bytes()==before
        assert build_db(p,{'PO':wrong,'DEJ':a['DEJ']},min_rows=1)=={'PO':1,'DEJ':1}
        assert lookup(p,'34567890')['status']=='found'
        assert lookup(p,'12345678')['status']=='not_found'
        assert lookup(p,'23456789')['status']=='found'
        try: normalize_tax('123')
        except ValueError: pass
        else: raise AssertionError('Invalid number accepted')
        with sqlite3.connect(p) as db:
            db.execute("UPDATE metadata SET value='2000-01-01T00:00:00+00:00' WHERE key='refreshed_at'")
        try: lookup(p,'34567890')
        except RuntimeError: pass
        else: raise AssertionError('Stale lookup accepted')
    print('PASS: PO quotation recovery, text registration identifiers, extended TXT tail, DEJ CSV with identifier cross-check, DEJ malformed CSV rejection, Unicode, mismatch rejection, atomic refresh, new/removal, stale rejection')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=DEFAULT_DB)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--self-test',action='store_true'); g.add_argument('--refresh',action='store_true')
    g.add_argument('--status',action='store_true'); g.add_argument('--lookup')
    a=p.parse_args()
    if a.self_test: self_test(); return
    result=refresh(a.db) if a.refresh else status(a.db) if a.status else lookup(a.db,a.lookup)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
