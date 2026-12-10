#!/usr/bin/env python3
"""WA shared document and delivery candidate v2 (offline rendering support).

CLI runs synthetic tests and a read-only preflight only. No live printing,
SMTP login, payment or fiscal requests. Final rendering requires an explicit
commissioning policy supplied by the future production installer.
"""
import argparse
import ast
import copy
import io
import re
import smtplib
import ssl
import textwrap
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from uuid import UUID

import wa_invoice_core as core

FONT=Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
SMTP_FIELDS={
    'MONTHLY_INVOICE_EMAIL_FROM','MONTHLY_INVOICE_SMTP_HOST',
    'MONTHLY_INVOICE_SMTP_PORT','MONTHLY_INVOICE_SMTP_USERNAME',
    'MONTHLY_INVOICE_SMTP_PASSWORD','MONTHLY_INVOICE_SMTP_USE_TLS',
}

def smtp_config(path):
    # Parse literals without importing the kiosk or printing credentials.
    tree=ast.parse(Path(path).read_text(encoding='utf-8'))
    values={}
    for n in tree.body:
        if isinstance(n,ast.Assign):
            for target in n.targets:
                if isinstance(target,ast.Name) and target.id in SMTP_FIELDS:
                    try:values[target.id]=ast.literal_eval(n.value)
                    except (ValueError,TypeError):values.pop(target.id,None)
    if SMTP_FIELDS-values.keys():
        raise ValueError('SMTP literal configuration incomplete')
    def get(s):return values['MONTHLY_INVOICE_'+s]
    cfg=dict(sender=get('EMAIL_FROM'),host=get('SMTP_HOST'),port=int(get('SMTP_PORT')),
             username=get('SMTP_USERNAME'),password=get('SMTP_PASSWORD'),starttls=get('SMTP_USE_TLS'))
    if cfg['host']!='smtp.titan.email' or (cfg['port'],cfg['starttls']) not in ((465,False),(587,True)):
        raise ValueError('Unexpected Titan SMTP configuration')
    if not all(isinstance(cfg[k],str) and cfg[k].strip() for k in ('sender','username','password')):
        raise ValueError('SMTP credentials incomplete')
    if not valid_email(cfg['sender']):raise ValueError('Invalid SMTP sender')
    return cfg

def valid_email(value):
    from wa_b2b_checkout_ui import valid_email as validate
    return isinstance(value,str) and validate(value)

def canonical(doc,qr_builder,*,draft=True,exemption_note=None,operator_label=None,offline=False):
    """Common display model. Both formats use identical lines and fiscal QR."""
    d=copy.deepcopy(doc)
    s=d['seller']; b=d.get('buyer')
    mode=d['mode']
    if mode not in ('confirmation','invoice') or (b and mode!='invoice'):
        raise ValueError('Unexpected document mode')
    if s.get('vat_registered') is not False:
        raise ValueError('Only the exempt-seller candidate is supported')
    for k in ('name','address','tax_number','business_premise_id','electronic_device_id','premise_name','premise_address'):
        core.clean(s[k])
    if not re.fullmatch(r'[1-9][0-9]{7}',s['tax_number']):
        raise ValueError('Invalid seller tax number')
    if b:
        for k in ('name','address','tax_number'):core.clean(b[k])
        if not re.fullmatch(r'[1-9][0-9]{7}',b['tax_number']):
            raise ValueError('Invalid buyer tax number')
    if not re.fullmatch(r'[0-9a-f]{32}',str(d['zoi']).lower()):
        raise ValueError('Invalid ZOI')
    if offline:
        if mode!='invoice' or d.get('eor') not in (None,''):
            raise ValueError('Offline document requires an invoice without EOR')
    elif not d.get('eor') or str(UUID(d['eor']))!=d['eor'].lower():
        raise ValueError('Invalid EOR')
    number='-'.join((s['business_premise_id'],s['electronic_device_id'],str(d['invoice_number'])))
    if number!=d['number']:raise ValueError('Invoice number mismatch')
    stamp=datetime.fromisoformat(d['issue_datetime_iso'])
    if stamp.tzinfo is not None:raise ValueError('Expected original local issue timestamp')
    items=[]
    for row in d['items']:
        amount=row['price_cents']
        if type(amount) is not int or amount<0 or row['tax_pct']!=0:
            raise ValueError('Invalid exempt invoice line')
        items.append((core.clean(row['label']),1,core.eur(amount),core.eur(amount)))
    if not items or sum(x['price_cents'] for x in d['items'])!=d['total_cents'] or d['total_cents']<=0:
        raise ValueError('Invoice total mismatch')
    if not draft and (not exemption_note or not operator_label):
        raise ValueError('Final documents require reviewed exemption and operator text')
    exemption=core.clean(exemption_note or 'DDV ni obračunan.')
    operator=core.clean(operator_label or 'TEST')
    qr=None
    if mode=='invoice':
        qr=qr_builder(d['zoi'],s['tax_number'],d['issue_datetime_iso'])
        if not isinstance(qr,str) or not re.fullmatch(r'[0-9]{60}',qr):
            raise ValueError('Invalid FURS QR payload')
    seller_lines=[s['name'],s['address'],'Davčna številka: '+s['tax_number'],
                  s['premise_name'],s['premise_address']]
    buyer_lines=[b['name'],b['address'],'Davčna številka: '+b['tax_number']] if b else []
    footer=[exemption,'Plačilo: Kartica','Oznaka operaterja: '+operator,
            'ZOI: '+d['zoi']]
    if offline:
        footer.append('EOR: naknadna davčna potrditev')
    else:
        footer.append('EOR: '+d['eor'])
    if mode=='confirmation':footer.append('Potrdilo o nakupu - ni račun.')
    return dict(draft=bool(draft),offline=bool(offline),title='RAČUN' if mode=='invoice' else 'POTRDILO O NAKUPU',
                number=number,stamp=stamp.strftime('%d.%m.%Y %H:%M:%S'),
                seller=seller_lines,buyer=buyer_lines,items=items,
                total=core.eur(d['total_cents']),footer=footer,qr=qr)

def paper_bytes(model,qr_encoder,*,width=42,cut=True):
    """StarPRNT CP852, same protocol as the existing SI formatter."""
    if not 32<=int(width)<=64:raise ValueError('Invalid paper width')
    width=int(width)
    def line(s=''):
        # Replacement could corrupt legal names. Reject instead.
        return (str(s)+'\n').encode('cp852','strict')
    def wrap(s):
        return b''.join(line(x) for x in textwrap.wrap(str(s),width) or [''])
    sep=line('-'*width)
    out=bytearray(b'\x1b@\x1b\x1d\x74\x05\x1ba\x01\x1bE\x01')
    if model['draft']:out+=wrap('TESTNI DOKUMENT - NI RAČUN')
    out+=line(model['title'])
    out+=b'\x1bE\x00'
    for x in model['seller']:out+=wrap(x)
    out+=b'\x1ba\x00'+sep
    out+=wrap('Št. / sklic: '+model['number'])+wrap(model['stamp'])
    if model['buyer']:
        out+=sep+line('KUPEC')
        for x in model['buyer']:out+=wrap(x)
    out+=sep
    for name,qty,unit,total in model['items']:
        out+=wrap(name)+wrap(f'{qty} x {unit} = {total}')
    out+=sep+b'\x1bE\x01'+wrap('SKUPAJ: '+model['total'])+b'\x1bE\x00'+sep
    for x in model['footer']:out+=wrap(x)
    if model['qr']:
        out+=b'\x1b\x1d\x61\x01'+qr_encoder(model['qr'])+b'\x1b\x1d\x61\x00'
        out+=line()+line('QR koda za preverjanje računa')
    out+=line()+line('Hvala za nakup!')+b'\n\n'
    if cut:out+=b'\x1b\x64\x02'
    return bytes(out)

def pdf_bytes(model,*,font=FONT):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle,Image
    from xml.sax.saxutils import escape
    import qrcode
    pdfmetrics.registerFont(TTFont('WA_Delivery',str(font)))
    green=colors.HexColor('#33543B'); pale=colors.HexColor('#E7EBE6')
    base=ParagraphStyle('WA_body',fontName='WA_Delivery',fontSize=10,leading=15)
    title=ParagraphStyle('WA_title',parent=base,fontSize=20,leading=26,textColor=green)
    right=ParagraphStyle('WA_right',parent=base,alignment=TA_RIGHT)
    def p(value,style=base):return Paragraph(escape(str(value)),style)
    story=[]
    if model['draft']:story.append(p('TESTNI DOKUMENT – NI RAČUN',title))
    story.extend([p(model['title'],title),p(model['number']),p(model['stamp']),Spacer(1,14),p('PRODAJALEC')])
    story.extend(p(x) for x in model['seller'])
    if model['buyer']:
        story.extend([Spacer(1,12),p('KUPEC')]+[p(x) for x in model['buyer']])
    story.append(Spacer(1,16))
    rows=[[p('Artikel'),p('Kol.',right),p('Cena',right),p('Znesek',right)]]
    rows.extend([[p(x),p(q,right),p(u,right),p(t,right)] for x,q,u,t in model['items']])
    rows.append([p('SKUPAJ'),p(''),p(''),p(model['total'],right)])
    table=Table(rows,colWidths=[245,42,100,100],repeatRows=1,hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),pale),('BACKGROUND',(0,-1),(-1,-1),pale),
        ('VALIGN',(0,0),(-1,-1),'TOP'),('TOPPADDING',(0,0),(-1,-1),7),
        ('BOTTOMPADDING',(0,0),(-1,-1),7),('LINEBELOW',(0,0),(-1,0),.5,green)]))
    story.extend([table,Spacer(1,14)])
    story.extend(p(x) for x in model['footer'])
    if model['qr']:
        qr=io.BytesIO()
        qrcode.make(model['qr']).save(qr,format='PNG');qr.seek(0)
        story.extend([Spacer(1,12),Image(qr,width=100,height=100),p('QR koda za preverjanje računa')])
    out=io.BytesIO()
    SimpleDocTemplate(out,pagesize=A4,leftMargin=54,rightMargin=54,topMargin=48,bottomMargin=48,
                      title=('TEST ' if model['draft'] else '')+model['number']).build(story)
    return out.getvalue()

def message(model,recipient,sender,pdf):
    if not valid_email(recipient) or not valid_email(sender):raise ValueError('Invalid email address')
    if not pdf.startswith(b'%PDF-'):raise ValueError('Invalid PDF attachment')
    number=model['number']
    if not re.fullmatch(r'[A-Za-z0-9-]+',number):raise ValueError('Invalid filename')
    msg=EmailMessage();msg['From']=sender;msg['To']=recipient
    msg['Subject']=('TEST – ' if model['draft'] else '')+'Račun '+number
    msg.set_content(('TESTNI DOKUMENT – NI RAČUN.\n\n' if model['draft'] else '')+
                    'Pozdravljeni,\n\nv priponki je dokument za vaš nakup.\n\nHvala za nakup!')
    msg.add_attachment(pdf,maintype='application',subtype='pdf',filename='WA-'+number+'.pdf')
    return msg

def smtp_send(cfg,msg,*,commissioned=False,ssl_factory=smtplib.SMTP_SSL,tls_factory=smtplib.SMTP):
    """Return sent/not_sent/unknown. Never replay an ambiguous DATA attempt."""
    if not commissioned or str(msg['Subject']).startswith('TEST'):
        raise RuntimeError('Live delivery not commissioned')
    smtp=None;attempted=False
    try:
        context=ssl.create_default_context()
        if cfg['starttls'] and cfg['port']==587:
            smtp=tls_factory(cfg['host'],587,timeout=30)
            smtp.ehlo();smtp.starttls(context=context);smtp.ehlo()
        elif not cfg['starttls'] and cfg['port']==465:
            smtp=ssl_factory(cfg['host'],465,timeout=30,context=context)
        else:return 'not_sent'
        smtp.login(cfg['username'],cfg['password'])
        attempted=True
        refused=smtp.send_message(msg,from_addr=cfg['sender'],to_addrs=[str(msg['To'])])
        return 'not_sent' if refused else 'sent'
    except smtplib.SMTPRecipientsRefused:
        return 'not_sent'
    except Exception:
        return 'unknown' if attempted else 'not_sent'
    finally:
        if smtp is not None:
            try:smtp.quit()
            except Exception:
                try:smtp.close()
                except Exception:pass

def print_send(model,data,cfg,writer,*,commissioned=False):
    if not commissioned or model['draft']:raise RuntimeError('Live printing not commissioned')
    if not cfg.enabled:return 'not_sent'
    try:
        writer(data,cfg)
        return 'sent'
    except Exception:
        # A partial write or printer timeout may already have printed.
        return 'unknown'

def preflight(root):
    root=Path(root)
    cfg=smtp_config(root/'Panel_backend_merged.py')
    if not FONT.is_file():raise RuntimeError('Unicode PDF font missing')
    import importlib.util
    for module in ('reportlab','qrcode','PIL'):
        if importlib.util.find_spec(module) is None:raise RuntimeError('Missing '+module)
    tree=ast.parse((root/'receipt_printer.py').read_text(encoding='utf-8'))
    names={n.name for n in ast.walk(tree) if isinstance(n,ast.FunctionDef)}
    required={'build_furs_qr_payload','_starprnt_si_qr_model2','_write_bytes_to_printer'}
    if required-names:raise RuntimeError('Printer helpers missing: '+', '.join(sorted(required-names)))
    print('PASS: existing secure Titan configuration found; password not displayed')
    print('PASS: Unicode font, PDF and QR dependencies, existing StarPRNT transport helpers')
    print('Read-only preflight; no SMTP connection, printing or source edits.')

def self_test():
    from types import SimpleNamespace
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',
                name='Testni prodajalec',address='Testna 1',premise_name='Testni avtomat',premise_address='Testna 2',vat_registered=False)
    doc=dict(title='RAČUN',number='TEST-0001-101',invoice_number='101',issue_datetime_iso='2026-12-10T12:00:00',
             seller=seller,buyer=dict(tax_number='87654321',name='Testno podjetje čžš',address='Testna 3'),
             items=[dict(id=1,panel_position=0,label='Šopek',price_cents=2700,tax_pct=0)],
             total_cents=2700,zoi='a'*32,eor='00000000-0000-4000-8000-000000000001',mode='invoice',payment_method='Kartica')
    qr=lambda *args:'1'*60
    draft=canonical(doc,qr)
    raw=paper_bytes(draft,lambda q:b'QR:'+q.encode())
    pdf=pdf_bytes(draft)
    assert b'TESTNI DOKUMENT' in raw and 'Testno podjetje čžš'.encode('cp852') in raw
    assert b'27,00 EUR' in raw and b'QR:'+b'1'*60 in raw and pdf.startswith(b'%PDF-')
    msg=message(draft,'test@example.invalid','sender@example.invalid',pdf)
    assert list(msg.iter_attachments())[0].get_payload(decode=True)==pdf
    assert 'TEST' in msg['Subject']
    offline_doc=copy.deepcopy(doc);offline_doc['eor']=None
    offline_model=canonical(offline_doc,qr,offline=True)
    assert offline_model['offline'] and offline_model['qr']==draft['qr']
    assert offline_model['footer'][-1]=='EOR: naknadna davčna potrditev'
    assert pdf_bytes(offline_model).startswith(b'%PDF-')
    assert 'naknadna'.encode('cp852') in paper_bytes(offline_model,lambda q:b'QR')
    ordinary=copy.deepcopy(doc);ordinary.update(buyer=None,mode='confirmation')
    b2c=canonical(ordinary,qr)
    assert not b2c['buyer'] and b2c['qr'] is None and 'ni račun' in b2c['footer'][-1]
    def rejects(fn):
        try:fn()
        except (ValueError,RuntimeError):return
        raise AssertionError('Expected rejection')
    rejects(lambda:canonical(doc,qr,draft=False))
    rejects(lambda:smtp_send({},msg))
    rejects(lambda:print_send(draft,raw,SimpleNamespace(enabled=True),lambda *x:None))
    final=canonical(doc,qr,draft=False,exemption_note='TEST EXEMPTION',operator_label='TEST')
    mail=message(final,'test@example.invalid','sender@example.invalid',pdf_bytes(final))
    config=dict(host='smtp.titan.email',port=465,starttls=False,username='test',password='synthetic',sender='sender@example.invalid')
    calls=[]
    class MockSMTP:
        def __init__(self,*a,**kw):calls.append('connect')
        def login(self,*a):calls.append('login')
        def send_message(self,msg,**kw):calls.append('send');return {}
        def quit(self):calls.append('quit')
    assert smtp_send(config,mail,commissioned=True,ssl_factory=MockSMTP)=='sent'
    class NoLogin(MockSMTP):
        def login(self,*a):raise OSError()
    assert smtp_send(config,mail,commissioned=True,ssl_factory=NoLogin)=='not_sent'
    class Unknown(MockSMTP):
        def send_message(self,*a,**kw):raise TimeoutError()
    assert smtp_send(config,mail,commissioned=True,ssl_factory=Unknown)=='unknown'
    assert print_send(final,paper_bytes(final,lambda q:b'QR'),SimpleNamespace(enabled=True),lambda *x:None,commissioned=True)=='sent'
    assert print_send(final,b'',SimpleNamespace(enabled=False),lambda *x:None,commissioned=True)=='not_sent'
    print('PASS: shared paper/PDF data, Slovenian text, QR payload, B2C/B2B layouts, exact PDF attachment, draft safeguards, mocked SMTP and printer outcome classification')
    print('Synthetic documents and transports only; no live delivery.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--self-test',action='store_true');g.add_argument('--preflight',action='store_true')
    p.add_argument('--root',type=Path,default=Path.cwd());a=p.parse_args()
    if a.self_test:self_test()
    else:preflight(a.root)
