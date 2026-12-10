#!/usr/bin/env python3
"""WA local invoice core, candidate v1. No kiosk hooks or network side effects.
All tests use synthetic data in a temporary directory. Not a live installer.
"""
import argparse
import ast
import copy
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

DEFAULT_DB = Path.home()/'.local/share/wa-invoices/invoices.sqlite3'


def clean(value, maxlen=500):
    value = str(value or '').strip()
    if not value or len(value)>maxlen or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ValueError('Missing or invalid text')
    return value


def money(value):
    try:
        d=Decimal(str(value))
        if not d.is_finite() or d<0 or d != d.quantize(Decimal('.01')):
            raise ValueError('Invalid money amount')
        return int(d*100)
    except InvalidOperation as e:
        raise ValueError('Invalid money amount') from e


def eur(cents):
    return f'{Decimal(cents)/100:.2f}'.replace('.', ',')+' EUR'


def json_text(data):
    return json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def snapshot(*, seller, invoice_number, issue_datetime_iso, items, buyer=None, mode='confirmation'):
    # The canonical record contains only selected, allow-listed fields.
    if mode not in ('confirmation','invoice') or (buyer and mode!='invoice'):
        raise ValueError('Unexpected document mode')
    s={k:clean(seller.get(k)) for k in ('tax_number','business_premise_id','electronic_device_id','name','address','premise_name','premise_address')}
    if not re.fullmatch(r'[1-9][0-9]{7}',s['tax_number']):
        raise ValueError('Invalid seller tax number')
    if not all(re.fullmatch(r'[A-Za-z0-9-]{1,20}',s[k]) for k in ('business_premise_id','electronic_device_id')):
        raise ValueError('Invalid seller identity')
    s['vat_registered']=seller.get('vat_registered')
    if s['vat_registered'] is not False:
        raise ValueError('Candidate v1 supports the confirmed exempt seller only')
    n=clean(invoice_number,20)
    if not re.fullmatch(r'[0-9]{1,20}',n) or int(n)<=0:
        raise ValueError('Invalid invoice sequence')
    stamp=clean(issue_datetime_iso,40)
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}',stamp):
        raise ValueError('Expected original FURS local timestamp')
    datetime.fromisoformat(stamp)
    b=None
    if buyer is not None:
        if not isinstance(buyer,dict):
            raise ValueError('Expected buyer dictionary')
        b={k:clean(buyer.get(k)) for k in ('tax_number','name','address')}
        if not re.fullmatch(r'[1-9][0-9]{7}',b['tax_number']):
            raise ValueError('Invalid buyer tax number')
        # Do not infer a VAT-registration status from a domestic tax number.
        b['registration_number']=str(buyer.get('registration_number') or '')
        if b['registration_number']:
            clean(b['registration_number'],40)
        email=buyer.get('email')
        if email:
            email=clean(email,254)
            if not email.isascii() or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",email):
                raise ValueError('Invalid email')
            local,domain=email.split('@')
            if local.startswith('.') or local.endswith('.') or '..' in local or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',x) for x in domain.split('.')):
                raise ValueError('Invalid email')
        b['email']=email or None
    rows=[]
    seen=set()
    for item in items:
        pos=int(item['panel_position']); iid=int(item['id'])
        if pos<0 or iid<1 or (pos,iid) in seen:
            raise ValueError('Invalid or duplicate item identity')
        seen.add((pos,iid))
        if Decimal(str(item['tax_pct']))!=0:
            raise ValueError('Exempt seller requires zero VAT')
        rows.append({'id':iid,'panel_position':pos,'label':clean(item['label']), 'price_cents':money(item['price']),'tax_pct':0})
    total=sum(x['price_cents'] for x in rows)
    if not rows or total<=0:
        raise ValueError('Empty or zero-value purchase')
    key='/'.join([s['tax_number'],s['business_premise_id'],s['electronic_device_id'],n])
    return {'key':key,'seller':s,'invoice_number':n,'issue_datetime_iso':stamp,'items':rows,'total_cents':total,'buyer':b,'mode':mode}


class Store:
    def __init__(self,path=DEFAULT_DB):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
        if self.path.parent.is_symlink() or self.path.parent.stat().st_uid!=os.getuid() or self.path.parent.stat().st_mode & 0o077:
            raise PermissionError('Invoice directory must be owned by this user and mode 0700')
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        os.close(fd)
        if self.path.stat().st_uid!=os.getuid() or self.path.stat().st_mode & 0o077:
            raise PermissionError('Invoice database must be owned by this user and mode 0600')
        with self.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS invoices(
                key TEXT PRIMARY KEY, digest TEXT NOT NULL, snapshot TEXT NOT NULL,
                payment TEXT NOT NULL DEFAULT 'prepared', zoi TEXT, eor TEXT,
                print_state TEXT NOT NULL DEFAULT 'pending', email_state TEXT NOT NULL DEFAULT 'pending')''')
    @contextmanager
    def tx(self):
        c=sqlite3.connect(self.path,timeout=10,isolation_level=None)
        c.row_factory=sqlite3.Row
        try:
            c.execute('PRAGMA synchronous=FULL')
            c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()
    def prepare(self,data):
        raw=json_text(data); digest=hashlib.sha256(raw.encode()).hexdigest()
        with self.tx() as c:
            old=c.execute('SELECT digest FROM invoices WHERE key=?',(data['key'],)).fetchone()
            if old:
                if old['digest']!=digest: raise ValueError('Invoice identity already has different data')
                return False
            c.execute('INSERT INTO invoices(key,digest,snapshot,email_state) VALUES(?,?,?,?)',
                      (data['key'],digest,raw,'pending' if (data.get('buyer') or {}).get('email') else 'not_requested'))
        return True
    def get(self,key):
        with self.tx() as c:
            row=c.execute('SELECT * FROM invoices WHERE key=?',(key,)).fetchone()
        if not row: raise KeyError('Invoice record missing')
        d=dict(row); raw=d.pop('snapshot')
        if hashlib.sha256(raw.encode()).hexdigest()!=d['digest']: raise ValueError('Invoice snapshot integrity failure')
        d['data']=json.loads(raw)
        return d
    def payment(self,key,state):
        if state not in ('started','paid','declined','unknown','aborted'): raise ValueError('Invalid payment state')
        allowed={'started':('prepared',),'paid':('started','unknown'),'declined':('started','unknown'), 'unknown':('started',),'aborted':('prepared',)}
        with self.tx() as c:
            old=c.execute('SELECT payment FROM invoices WHERE key=?',(key,)).fetchone()
            if not old: raise KeyError(key)
            if old['payment']==state: return False
            if old['payment'] not in allowed[state]: raise ValueError('Invalid payment transition')
            c.execute('UPDATE invoices SET payment=? WHERE key=?',(state,key))
        return True
    def confirm(self,key,zoi,eor):
        zoi=str(zoi).lower(); eor=str(eor).lower()
        if not re.fullmatch(r'[0-9a-f]{32}',zoi) or str(UUID(eor))!=eor: raise ValueError('Invalid FURS marks')
        with self.tx() as c:
            row=c.execute('SELECT payment,zoi,eor FROM invoices WHERE key=?',(key,)).fetchone()
            if not row or row['payment']!='paid': raise ValueError('Cannot confirm unpaid purchase')
            if row['eor']:
                if (row['zoi'],row['eor'])!=(zoi,eor): raise ValueError('Conflicting fiscal confirmation')
                return False
            c.execute('UPDATE invoices SET zoi=?,eor=? WHERE key=?',(zoi,eor,key))
        return True
    def claim_delivery(self,key,channel):
        col={'print':'print_state','email':'email_state'}[channel]
        # A crash while sending/printing is ambiguous. Never automatically repeat a claim.
        with self.tx() as c:
            n=c.execute(f"UPDATE invoices SET {col}='sending' WHERE key=? AND payment='paid' AND eor IS NOT NULL AND {col}='pending'",(key,)).rowcount
        return n==1
    def finish_delivery(self,key,channel,result):
        col={'print':'print_state','email':'email_state'}[channel]
        if result not in ('sent','pending','unknown'): raise ValueError('Invalid delivery result')
        # pending is only appropriate for a proven pre-send failure, never an ambiguous timeout.
        with self.tx() as c:
            n=c.execute(f"UPDATE invoices SET {col}=? WHERE key=? AND {col}='sending'",(result,key)).rowcount
            if n!=1: raise ValueError('No outstanding delivery claim')


def buyer_payload(original,row):
    """Pure pre-signing helper. Does not transmit, sign or change caller payload."""
    if row['payment']!='paid': raise ValueError('Payment not confirmed')
    d=row['data']; s=d['seller']; p=copy.deepcopy(original)
    inv=p['InvoiceRequest']['Invoice']; ident=inv['InvoiceIdentifier']
    actual=(str(inv['TaxNumber']),str(ident['BusinessPremiseID']),str(ident['ElectronicDeviceID']),str(ident['InvoiceNumber']),str(inv['IssueDateTime']),money(inv['InvoiceAmount']),money(inv['PaymentAmount']))
    expected=(s['tax_number'],s['business_premise_id'],s['electronic_device_id'],d['invoice_number'],d['issue_datetime_iso'],d['total_cents'],d['total_cents'])
    if actual!=expected: raise ValueError('FURS request does not match immutable sale')
    taxes=inv.get('TaxesPerSeller')
    if not isinstance(taxes,list) or len(taxes)!=1 or set(taxes[0])!={'ExemptVATTaxableAmount'} or money(taxes[0]['ExemptVATTaxableAmount'])!=d['total_cents']:
        raise ValueError('Exempt VAT breakdown mismatch')
    buyer=d.get('buyer'); current=inv.get('CustomerVATNumber')
    if buyer:
        if current not in (None,'',buyer['tax_number']): raise ValueError('Conflicting buyer')
        inv['CustomerVATNumber']=buyer['tax_number']
    elif current not in (None,''):
        raise ValueError('Ordinary sale contains a buyer tax number')
    return p


def document_data(row):
    if row['payment']!='paid' or not row.get('zoi') or not row.get('eor'):
        raise ValueError('Confirmed document not available')
    d=copy.deepcopy(row['data']); s=d['seller']; buyer=d.pop('buyer')
    # Email is for delivery only and is not embedded in printable documents.
    if buyer: buyer.pop('email',None)
    return {'title':'RAČUN' if d['mode']=='invoice' else 'POTRDILO O NAKUPU',
            'number': '-'.join([s['business_premise_id'],s['electronic_device_id'],d['invoice_number']]),
            'invoice_number':d['invoice_number'],'issue_datetime_iso':d['issue_datetime_iso'],
            'seller':s,'buyer':buyer,'items':d['items'],'total_cents':d['total_cents'],
            'zoi':row['zoi'],'eor':row['eor'],'mode':d['mode'],'payment_method':'Kartica'}


def pdf_bytes(doc,*,font_path=None,test_only=True):
    """Generate marked draft PDF. Live final documents intentionally disabled in v1."""
    if not test_only: raise ValueError('Live PDF rendering not enabled in candidate v1')
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet,ParagraphStyle
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle
    from xml.sax.saxutils import escape
    font_path=Path(font_path or '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
    if not font_path.is_file(): raise FileNotFoundError('Unicode PDF font unavailable')
    font='WAInvoiceUnicode'; pdfmetrics.registerFont(TTFont(font,str(font_path)))
    green=colors.HexColor('#33543B'); gray=colors.HexColor('#E7EBE6')
    styles=getSampleStyleSheet()
    body=ParagraphStyle('WA_body',parent=styles['BodyText'],fontName=font,fontSize=10,leading=15)
    title=ParagraphStyle('WA_title',parent=body,fontSize=22,leading=30,textColor=green)
    right=ParagraphStyle('WA_right',parent=body,alignment=TA_RIGHT)
    def p(value,style=body): return Paragraph(escape(str(value)),style)
    story=[p('TESTNI DOKUMENT – NI RAČUN',title),p(doc['title']+'  |  '+doc['number']),p(doc['issue_datetime_iso'].replace('T',' ')),Spacer(1,14)]
    s=doc['seller']; story.extend([p('PRODAJALEC'),p(s['name']),p(s['address']),p('Davčna številka: '+s['tax_number']),p(s['premise_name']+' | '+s['premise_address']),Spacer(1,14)])
    b=doc.get('buyer')
    if b: story.extend([p('KUPEC'),p(b['name']),p(b['address']),p('Davčna številka: '+b['tax_number']),Spacer(1,14)])
    rows=[[p('Artikel'),p('Količina',right),p('Znesek',right)]]+[[p(x['label']),p('1',right),p(eur(x['price_cents']),right)] for x in doc['items']]
    rows.append([p('SKUPAJ'),p(''),p(eur(doc['total_cents']),right)])
    table=Table(rows,colWidths=[300,65,122],repeatRows=1,hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),gray),('BACKGROUND',(0,-1),(-1,-1),gray),('VALIGN',(0,0),(-1,-1),'TOP'),('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7),('LINEBELOW',(0,0),(-1,0),.5,green)]))
    story.extend([table,Spacer(1,14),p('DDV ni obračunan.'),p('Plačilo: '+doc['payment_method']),p('ZOI: '+doc['zoi']),p('EOR: '+doc['eor'])])
    out=io.BytesIO(); SimpleDocTemplate(out,pagesize=A4,leftMargin=54,rightMargin=54,topMargin=48,bottomMargin=48,title='WA test document').build(story)
    return out.getvalue()


def preflight(root):
    targets={'Panel.py':{'checkout_from_detail','start_cart_checkout','_start_payment_for_items','_handle_payment_result','_handle_payment_failure','_block_payment_before_start'},'Panel_backend_merged.py':{'_rp_cart','_rp_idle','_country_process_transaction','_worker_send_with_auto_receipt','_build_last_receipt_data','_worker_print_last_receipt'},'Fiscalisation.py':{'build_invoice_payload','process_transaction','send_one_invoice','resend_failed_invoices'},'receipt_printer.py':{'build_receipt_si','print_receipt'},'wa_b2b_checkout_ui.py':{'build_ui'},'wa_si_company_registry.py':{'lookup'}}
    for file,names in targets.items():
        src=(root/file).read_text(encoding='utf-8'); tree=ast.parse(src); compile(tree,file,'exec')
        found={n.name for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
        if names-found: raise ValueError(file+': missing '+', '.join(sorted(names-found)))
        print('PASS:',file,'syntax and expected hooks')
    print('Read-only preflight; no production files changed.')


def self_test():
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',name='Testni prodajalec',address='Testna 1, Maribor',premise_name='Testni avtomat',premise_address='Testna 2, Maribor',vat_registered=False)
    items=[dict(id=1,panel_position=0,label='Šopek čžš',price=27,tax_pct=0),dict(id=1,panel_position=2,label='Drugi artikel',price=10,tax_pct=0)]
    buyer=dict(tax_number='87654321',name='Testno podjetje d.o.o.',address='Testna 3, Maribor',email='test@example.invalid')
    stamp='2026-12-10T12:00:00'
    with tempfile.TemporaryDirectory() as temp:
        path=Path(temp)/'test.sqlite3'; store=Store(path)
        a=snapshot(seller=seller,invoice_number='101',issue_datetime_iso=stamp,items=items,buyer=buyer,mode='invoice')
        b=snapshot(seller=seller,invoice_number='102',issue_datetime_iso=stamp,items=items)
        assert store.prepare(a) and not store.prepare(a) and store.prepare(b)
        def rejects(fn):
            try: fn()
            except (ValueError,KeyError): return
            raise AssertionError('Expected rejection')
        changed=copy.deepcopy(a); changed['buyer']['name']='Different buyer'
        rejects(lambda:store.prepare(changed)); rejects(lambda:store.confirm(a['key'],'a'*32,'00000000-0000-4000-8000-000000000001'))
        for d in (a,b): store.payment(d['key'],'started'); store.payment(d['key'],'paid')
        store=Store(path) # restart/reopen simulation
        def request(d):
            return {'InvoiceRequest':{'Invoice':{'TaxNumber':12345678,'InvoiceIdentifier':{'BusinessPremiseID':'TEST','ElectronicDeviceID':'0001','InvoiceNumber':d['invoice_number']},'IssueDateTime':stamp,'InvoiceAmount':37,'PaymentAmount':37,'TaxesPerSeller':[{'ExemptVATTaxableAmount':37}]}}}
        req=request(a); result=buyer_payload(req,store.get(a['key'])); assert 'CustomerVATNumber' not in req['InvoiceRequest']['Invoice']
        assert result['InvoiceRequest']['Invoice']['CustomerVATNumber']=='87654321'
        assert 'test@example.invalid' not in json_text(result)
        assert 'CustomerVATNumber' not in buyer_payload(request(b),store.get(b['key']))['InvoiceRequest']['Invoice']
        rejects(lambda:buyer_payload(request(b),store.get(a['key'])))
        assert not store.claim_delivery(a['key'],'print')
        for i,d in enumerate((a,b),1): store.confirm(d['key'],'a'*32,f'00000000-0000-4000-8000-{i:012d}')
        assert store.claim_delivery(a['key'],'print') and not store.claim_delivery(a['key'],'print')
        store=Store(path); assert not store.claim_delivery(a['key'],'print')
        store.finish_delivery(a['key'],'print','sent'); assert not store.claim_delivery(a['key'],'print')
        assert store.claim_delivery(a['key'],'email') and not store.claim_delivery(b['key'],'email')
        store.finish_delivery(a['key'],'email','pending'); assert store.claim_delivery(a['key'],'email')
        store.finish_delivery(a['key'],'email','unknown'); assert not store.claim_delivery(a['key'],'email')
        doc=document_data(store.get(a['key'])); assert doc['buyer']['tax_number']=='87654321' and 'email' not in doc['buyer'] and doc['total_cents']==3700
        assert document_data(store.get(b['key']))['buyer'] is None
        pdf=pdf_bytes(doc); assert pdf.startswith(b'%PDF-') and len(pdf)>1000
        assert path.stat().st_mode & 0o777 ==0o600
    print('PASS: immutable snapshots, separate buyer records, restart persistence, unpaid rejection, FURS matching, B2C isolation, delivery claims, ambiguous delivery hold, PDF draft and private DB permissions')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); g=p.add_mutually_exclusive_group(required=True); g.add_argument('--self-test',action='store_true'); g.add_argument('--preflight',action='store_true'); p.add_argument('--root',type=Path,default=Path.cwd()); args=p.parse_args()
    if args.self_test: self_test()
    else: preflight(args.root)
