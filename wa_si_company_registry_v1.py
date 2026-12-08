#!/usr/bin/env python3
"""Slovenian business lookup, stage 1. No checkout, network listener or fiscal calls.
Source: FURS public business taxpayer lists and Opisi_datotek.txt.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import urllib.request
import zipfile

BASE = 'https://www.fu.gov.si/fileadmin/prenosi/'
SOURCES = {'PO': BASE+'DURS_zavezanci_PO.zip', 'DEJ': BASE+'DURS_zavezanci_DEJ.zip'}
MAX_BYTES = 100 * 1024 * 1024
DEFAULT_DB = Path.home()/'.local/share/wa-company-registry/si_companies.sqlite3'


def normalize_tax(value):
    n = str(value).strip().upper()
    if n.startswith('SI'): n = n[2:]
    if not re.fullmatch(r'[1-9][0-9]{7}', n):
        raise ValueError('Enter an eight-digit Slovenian tax number')
    # Existence is established by exact registry lookup, not a checksum alone.
    return n


def parse_line(line, kind):
    if kind == 'PO':
        tax, reg, name, addr = line[5:13], line[13:24], line[42:144], line[144:258]
    elif kind == 'DEJ':
        tax, reg, name, addr = line[0:9], line[9:20], line[27:309], line[309:423]
    else:
        raise ValueError('Unknown source kind')
    tax = normalize_tax(tax)
    reg, name, addr = (v.strip() for v in (reg, name, addr))
    if not re.fullmatch(r'[0-9]+', reg) or not name or not addr:
        raise ValueError('Incomplete or unexpected fixed-width record')
    if any(ord(c)<32 for c in name+addr):
        raise ValueError('Unexpected control character')
    return tax, reg, name, addr, kind


def get_zip(url):
    request = urllib.request.Request(url, headers={'User-Agent':'WA-Company-Registry/1.0'})
    with urllib.request.urlopen(request, timeout=60) as response:
        if not response.geturl().startswith('https://www.fu.gov.si/'):
            raise ValueError('Unexpected source redirect')
        data = response.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES: raise ValueError('Archive size limit exceeded')
    return data


def iter_records(data, kind):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = [x for x in archive.infolist() if not x.is_dir() and x.filename.lower().endswith('.txt')]
        if len(members)!=1 or members[0].file_size>MAX_BYTES:
            raise ValueError('Unexpected archive layout or size')
        with archive.open(members[0]) as raw:
            with io.TextIOWrapper(raw, encoding='utf-8-sig', errors='strict') as stream:
                for i,line in enumerate(stream,1):
                    if not line.strip(): continue
                    try: yield parse_line(line.rstrip('\r\n'),kind)
                    except ValueError as exc:
                        # Do not log full records containing names and addresses.
                        raise ValueError(f'{kind}: row {i}: {exc}') from None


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
            for kind,data in archives.items():
                before=db.total_changes
                db.executemany('INSERT OR IGNORE INTO companies VALUES(?,?,?,?,?)',iter_records(data,kind))
                counts[kind]=db.total_changes-before
                if counts[kind]<min_rows: raise ValueError(f'{kind}: suspiciously few records: {counts[kind]}')
            if set(counts)!=set(SOURCES): raise ValueError('Both business lists are required')
            db.executemany('INSERT INTO metadata VALUES(?,?)', [('refreshed_at',dt.datetime.now(dt.timezone.utc).isoformat()),('counts',json.dumps(counts))])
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
        return build_db(path,{k:get_zip(url) for k,url in SOURCES.items()})
    finally: os.close(fd)


def open_registry(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)


def status(path):
    with contextlib.closing(open_registry(path)) as db:
        meta=dict(db.execute('SELECT key,value FROM metadata'))
    age=(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(meta['refreshed_at'])).total_seconds()/3600
    return {'refreshed_at':meta['refreshed_at'],'counts':json.loads(meta['counts']),'age_hours':round(age,2),'fresh':0<=age<=48}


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
    def pack(kind,tax,reg,name,addr):
        buf=[' ']*430
        offsets=[(5,tax),(13,reg),(42,name),(144,addr)] if kind=='PO' else [(0,tax),(9,reg),(27,name),(309,addr)]
        for start,value in offsets: buf[start:start+len(value)]=value
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('fixture.txt',''.join(buf)+'\n')
        return data.getvalue()
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'test.sqlite3'
        a={'PO':pack('PO','12345678','1234567000','TEST Ž d.o.o.','Ulica 1, 2000 Maribor'),'DEJ':pack('DEJ','23456789','2345678000','TEST Č s.p.','Ulica 2, 1000 Ljubljana')}
        assert build_db(p,a,min_rows=1)=={'PO':1,'DEJ':1}
        assert lookup(p,'SI12345678')['matches'][0]['name']=='TEST Ž d.o.o.'
        assert lookup(p,'23456789')['matches'][0]['name']=='TEST Č s.p.'
        assert lookup(p,'34567890')['status']=='not_found'
        before=p.read_bytes()
        try: build_db(p,{'PO':a['PO'],'DEJ':b'broken'},min_rows=1)
        except zipfile.BadZipFile: pass
        else: raise AssertionError('Invalid refresh accepted')
        assert p.read_bytes()==before
        try: normalize_tax('123')
        except ValueError: pass
        else: raise AssertionError('Invalid number accepted')
        with sqlite3.connect(p) as db:
            db.execute("UPDATE metadata SET value='2000-01-01T00:00:00+00:00' WHERE key='refreshed_at'")
        try: lookup(p,'12345678')
        except RuntimeError: pass
        else: raise AssertionError('Stale lookup accepted')
    print('PASS: PO/DEJ parsing, Unicode, exact lookup, invalid input, atomic failed refresh, stale registry rejection')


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
