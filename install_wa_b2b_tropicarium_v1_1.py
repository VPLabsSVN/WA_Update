#!/usr/bin/env python3
"""Tropicarium B2B runtime and reversible installer.
--check validates candidate source without importing the kiosk.
--apply explicitly installs the customer checkout hook; restart separately.
--remove restores the exact pre-install source (invoice DB is never removed).
Run only on the commissioned Tropicarium SI machine.
"""
import argparse
import ast
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import FunctionType, SimpleNamespace

import wa_invoice_core as core
import wa_invoice_lifecycle as life
import wa_invoice_delivery as delivery
import wa_b2b_checkout_bridge as bridge
import wa_b2b_runtime as candidate

BEGIN='# BEGIN WA_TROPICARIUM_B2B_LIVE_V1'
END='# END WA_TROPICARIUM_B2B_LIVE_V1'
BACKUP='Panel_backend_merged.py.bak_wa_b2b_live_v1'
EXPECTED=('45966923','WAF260005','0005')
NETWORK_ERRORS={'ConnectionError','ConnectTimeout','ReadTimeout','Timeout'}
INTERVAL=30

def seller_from_cfg(cfg):
    seller=dict(tax_number=str(cfg.tax_number),business_premise_id=str(cfg.business_premise_id),
        electronic_device_id=str(cfg.electronic_device_id),name=' / '.join(dict.fromkeys((str(cfg.business_name),str(cfg.operator_name)))), 
        address=str(cfg.address_line),premise_name=str(cfg.premise_name),
        premise_address=str(cfg.premise_address),vat_registered=cfg.vat_registered)
    if tuple(seller[x] for x in ('tax_number','business_premise_id','electronic_device_id'))!=EXPECTED or seller['vat_registered'] is not False:
        raise RuntimeError('Wrong seller, premises, device or VAT mode')
    for key in ('name','address','premise_name','premise_address'):core.clean(seller[key])
    return seller

def init_tables(store):
    with store.tx() as c:
        c.execute('CREATE TABLE IF NOT EXISTS wa_b2b_flags(key TEXT PRIMARY KEY, outage INTEGER NOT NULL DEFAULT 0)')
        c.execute('CREATE TABLE IF NOT EXISTS wa_b2b_documents(key TEXT PRIMARY KEY, model TEXT NOT NULL, pdf BLOB NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS wa_b2b_isolation(key TEXT PRIMARY KEY, digest TEXT NOT NULL, reviewed_at TEXT NOT NULL)')

def approve_isolation(store,key):
    # Operator must first verify no transaction is active or awaiting a
    # terminal commit/rollback. This does NOT determine whether money was taken.
    with store.tx() as c:
        row=c.execute('SELECT payment,digest,snapshot,zoi,eor FROM invoices WHERE key=?',(key,)).fetchone()
        if not row or row['payment']!='unknown' or row['zoi'] or row['eor']:
            raise RuntimeError('Only an unresolved unknown, unfiscalized transaction may be isolated')
        if hashlib.sha256(row['snapshot'].encode()).hexdigest()!=row['digest']:
            raise RuntimeError('Invoice integrity failure')
        d=json.loads(row['snapshot'])
        if d['key']!=key or not d['items']:
            raise RuntimeError('Invalid invoice snapshot')
        c.execute('INSERT INTO wa_b2b_isolation(key,digest,reviewed_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET digest=excluded.digest,reviewed_at=excluded.reviewed_at',
                  (key,row['digest'],time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())))

def isolation_reason(store,items):
    # Unreviewed ambiguous terminal outcome still requires an idle check.
    # Reviewed historical unknowns quarantine only their original products.
    with store.tx() as c:
        rows=c.execute("SELECT i.key,i.payment,i.digest,i.snapshot,a.digest AS reviewed FROM invoices i LEFT JOIN wa_b2b_isolation a ON a.key=i.key WHERE i.payment IN ('started','unknown')").fetchall()
    if not rows:return None
    selected={(int(x['panel_position']),int(x['id'])) for x in items}
    for r in rows:
        if r['payment']!='unknown' or r['reviewed']!=r['digest']:
            return 'unreviewed_terminal_outcome'
        if hashlib.sha256(r['snapshot'].encode()).hexdigest()!=r['digest']:
            raise RuntimeError('Invoice integrity failure')
        d=json.loads(r['snapshot'])
        if d['key']!=r['key'] or not d['items']:
            raise RuntimeError('Invalid invoice snapshot')
        affected={(int(x['panel_position']),int(x['id'])) for x in d['items']}
        if selected & affected:return 'affected_compartment'
    return None

class LiveLifecycle(life.Lifecycle):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.runtime=None
    def enabled(self,app):
        return self.runtime is not None and self.runtime.target(app)
    def prepare(self,app,items,n,stamp,buyer):
        if buyer:
            # Reject an unprintable company identity before taking payment.
            for value in (buyer.get('name'),buyer.get('address'),self.seller['name'],self.seller['address'],self.seller['premise_name'],self.seller['premise_address'],*(x.get('label','') for x in items)):
                str(value or '').encode('cp852','strict')
            if not self.business_ready(app):raise RuntimeError('Business delivery unavailable')
        return super().prepare(app,items,n,stamp,buyer)
    def business_ready(self,app):
        # Original private checkout remains available if B2B cannot be offered.
        if self.runtime.hold:return False
        try:
            cfg=app._receipt_printer_config()
            return bool(cfg.enabled and str(cfg.connection)=='usb_file' and os.access(str(cfg.device),os.W_OK))
        except Exception:return False

class Live:
    def __init__(self,lifecycle,fiscal,printer,base,clock,config):
        self.l=lifecycle;self.fiscal=fiscal;self.printer=printer;self.base=base;self.clock=clock
        self.config=config
        self.lock=threading.RLock()
        self.pending_initial=set()
        self.pending_lock=threading.Lock()
        self.stop=threading.Event()
        self.thread=None
        self.app=None
        self.hold=False
        self.old_sender=fiscal.send_one_invoice
        self.old_resend=fiscal.resend_failed_invoices
        self.old_append=fiscal.append_invoice_log
        self.old_process=base.process_transaction
        init_tables(self.l.store)
        self.l.runtime=self
        # Uncertain payment attempts are never retried automatically.
        if any(x['payment'] in ('started','unknown') for x in self.l.recoverable()):
            print('[WA B2B] Unresolved payments retained; checkout uses transaction isolation')

    def target(self,app):
        return (str(getattr(self.base,'PANEL_TYPE','')).upper()=='F'
            and getattr(app,'machine_country_code',None)=='SI'
            and getattr(app,'_backend_country_confirmed',False)
            and getattr(app,'_backend_confirmed_country',None)=='SI')

    def managed(self,n,stamp):
        try:return self.l.row(n,stamp)
        except KeyError:return None

    def before(self,app,n,stamp):
        row=self.managed(n,stamp)
        if row:
            if self.hold or isolation_reason(self.l.store,row['data']['items']):
                raise RuntimeError('Payment safety check blocked this checkout')
            self.l.before_pos(n,stamp)

    def blocked(self,app,n,stamp):
        if self.managed(n,stamp):self.l.blocked(n,stamp)

    def result(self,app,n,stamp,total,result):
        try:
            with self.pending_lock:
                row=self.managed(n,stamp)
                if row:
                    outcome=self.l.result(n,stamp,total,result)
                    if outcome=='paid':self.pending_initial.add(row['data']['key'])
                    elif outcome=='unknown':
                        print('[WA B2B] Unknown payment retained; terminal outcome needs review')
        except Exception:
            self.hold=True
            print('[WA B2B] Payment record reconciliation required')
        # Never prevent the original fulfilment callback after a committed payment.

    def exception(self,app,n,stamp):
        try:
            with self.pending_lock:
                row=self.managed(n,stamp)
                if row and row['payment']=='prepared':self.l.blocked(n,stamp)
                elif row and row['payment']=='started':
                    self.l.payment_exception(n,stamp)
                    print('[WA B2B] Interrupted payment retained; terminal outcome needs review')
        except Exception:
            self.hold=True
            print('[WA B2B] Payment outcome reconciliation required')

    def record_zoi(self,key,zoi):
        zoi=str(zoi).lower()
        if not re.fullmatch(r'[0-9a-f]{32}',zoi):raise ValueError('Invalid ZOI')
        with self.l.store.tx() as c:
            row=c.execute('SELECT payment,zoi FROM invoices WHERE key=?',(key,)).fetchone()
            if not row or row['payment']!='paid' or (row['zoi'] and row['zoi']!=zoi):
                raise ValueError('Original ZOI mismatch')
            c.execute('UPDATE invoices SET zoi=? WHERE key=?',(zoi,key))
        return zoi

    def set_outage(self,key):
        with self.l.store.tx() as c:
            c.execute('INSERT INTO wa_b2b_flags(key,outage) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET outage=1',(key,))

    def sender(self,session,invoice_number,issue_datetime_iso,amount,tax_entries):
        with self.lock:
            try:row=self.managed(invoice_number,issue_datetime_iso)
            except Exception:
                return False,{'reason':'local invoice identity reconciliation required'}
            if row is None:
                return self.old_sender(session,invoice_number,issue_datetime_iso,amount,tax_entries)
            try:
                d=row['data'];key=d['key']
                if row['payment']!='paid' or core.money(amount)!=d['total_cents']:
                    raise ValueError('Unpaid or mismatched managed invoice')
                if row['eor']:
                    return True,dict(zoi=row['zoi'],eor=row['eor'],reused=True)
                payload=core.buyer_payload(self.fiscal.build_invoice_payload(invoice_number,issue_datetime_iso,amount,tax_entries),row)
                zoi=self.record_zoi(key,payload['InvoiceRequest']['Invoice']['ProtectedID'])
                send=candidate.sender_with_payload(self.old_sender,payload,expected=(str(invoice_number),issue_datetime_iso,d['total_cents']))
                ok,info=send(session,invoice_number,issue_datetime_iso,amount,tax_entries)
                if ok:
                    if str(info.get('zoi','')).lower()!=zoi:raise ValueError('Confirmed ZOI mismatch')
                    self.l.store.confirm(key,zoi,info['eor'])
                    return True,dict(zoi=zoi,eor=info['eor'])
                # Only a positively identified network exception permits offline
                # issuance. Signing errors, rejected requests and invalid replies
                # remain pending and require review; never fabricate an EOR.
                exc=str(info.get('exception','')).split(':',1)[0].strip()
                if exc in NETWORK_ERRORS:self.set_outage(key)
                return False,dict(reason='managed fiscal confirmation pending',zoi=zoi)
            except Exception:
                print('[WA B2B] Managed fiscal attempt requires review')
                return False,{'reason':'managed fiscal confirmation pending'}

    def append_log(self,invoice_number,issue_datetime_iso,amount,tax_entries):
        with self.lock:
            row=self.managed(invoice_number,issue_datetime_iso)
            if row:
                # The original JSONL log remains authoritative for the old
                # monthly reports. A confirmed retry must not append twice.
                log=Path(self.fiscal.INVOICE_LOG_TXT)
                if log.is_file():
                    with log.open(encoding='utf-8') as f:
                        for line in f:
                            try:entry=json.loads(line)
                            except (ValueError,TypeError):continue
                            if not isinstance(entry,dict):continue
                            if str(entry.get('invoice_number'))==str(invoice_number) and str(entry.get('issue_datetime_iso'))==issue_datetime_iso:
                                if core.money(entry.get('amount'))!=core.money(amount):
                                    raise ValueError('Existing invoice log total mismatch')
                                return
            return self.old_append(invoice_number,issue_datetime_iso,amount,tax_entries)

    def resend(self,session):
        with self.lock:return self.old_resend(session)

    def process(self,invoice_number,issue_datetime_iso,amount=None,*,tax_entries=None,items=None,allowed_override=None):
        with self.lock:
            row=self.managed(invoice_number,issue_datetime_iso)
            try:
                return self.old_process(invoice_number=invoice_number,issue_datetime_iso=issue_datetime_iso,
                    amount=amount,tax_entries=tax_entries,items=items,allowed_override=allowed_override)
            finally:
                if row:
                    with self.pending_lock:self.pending_initial.discard(row['data']['key'])

    def model(self,key):
        with self.lock:
            with self.l.store.tx() as c:
                stored=c.execute('SELECT model,pdf FROM wa_b2b_documents WHERE key=?',(key,)).fetchone()
                if stored:return json.loads(stored['model']),bytes(stored['pdf'])
            row=self.l.store.get(key)
            d=row['data']
            if row['payment']!='paid' or not row['zoi']:return None
            offline=not row['eor']
            if offline:
                if d['mode']!='invoice':return None
                with self.l.store.tx() as c:
                    flag=c.execute('SELECT outage FROM wa_b2b_flags WHERE key=?',(key,)).fetchone()
                if not flag or not flag['outage']:return None
                s=d['seller'];buyer=copy.deepcopy(d.get('buyer'))
                if buyer:buyer.pop('email',None)
                doc=dict(title='RAČUN',number='-'.join((s['business_premise_id'],s['electronic_device_id'],d['invoice_number'])),
                    invoice_number=d['invoice_number'],issue_datetime_iso=d['issue_datetime_iso'],
                    seller=s,buyer=buyer,items=d['items'],total_cents=d['total_cents'],
                    zoi=row['zoi'],eor=None,mode=d['mode'],payment_method='Kartica')
            else:doc=core.document_data(row)
            # Retain existing seller's exemption wording. The policy does not
            # invent a VAT registration or an exemption article.
            m=delivery.canonical(doc,self.printer.build_furs_qr_payload,draft=False,
                exemption_note='DDV ni obračunan.',operator_label=self.config['operator'],offline=offline)
            # Normalize tuples to JSON lists so the first and recovered models match.
            m=json.loads(core.json_text(m))
            pdf=delivery.pdf_bytes(m)
            # Freeze the issued document (offline or confirmed) so paper and
            # email are identical even if EOR arrives between deliveries.
            with self.l.store.tx() as c:
                c.execute('INSERT INTO wa_b2b_documents(key,model,pdf) VALUES(?,?,?)',(key,core.json_text(m),pdf))
            return m,pdf

    def claim(self,key,channel):
        col={'print':'print_state','email':'email_state'}[channel]
        with self.l.store.tx() as c:
            return c.execute(f"UPDATE invoices SET {col}='sending' WHERE key=? AND payment='paid' AND {col}='pending' AND EXISTS (SELECT 1 FROM wa_b2b_documents WHERE key=?)",(key,key)).rowcount==1

    def send_email(self,key):
        row=self.l.store.get(key);recipient=(row['data'].get('buyer') or {}).get('email')
        if not recipient:return
        if row['email_state']!='pending':return
        doc=self.model(key)
        if not doc:return
        model,pdf=doc
        # Generate message before claiming to avoid ambiguous local failures.
        msg=delivery.message(model,recipient,self.config['smtp']['sender'],pdf)
        if not self.claim(key,'email'):return
        outcome='unknown'
        try:outcome=delivery.smtp_send(self.config['smtp'],msg,commissioned=True)
        finally:self.l.store.finish_delivery(key,'email',{'sent':'sent','not_sent':'pending'}.get(outcome,'unknown'))

    def print_invoice(self,app,key,*,manual=False):
        with app._receipt_print_lock:
            row=self.l.store.get(key);d=row['data']
            if not manual and not d.get('buyer'):return
            # No delayed unattended print for a previous customer.
            if str(getattr(app,'_last_invoice_number',''))!=d['invoice_number']:return
            if not manual and getattr(app.root,'current',None)!='thanks':return
            doc=self.model(key)
            if not doc:
                if manual:app._set_receipt_print_status('Fiscal confirmation pending')
                return
            model,pdf=doc
            cfg=app._receipt_printer_config()
            if not cfg or not cfg.enabled:return
            raw=delivery.paper_bytes(model,lambda q:self.printer._starprnt_si_qr_model2(q,module_size=int(cfg.qr_module_size)),
                width=int(cfg.paper_width_chars or 42),cut=bool(cfg.cut_paper))
            if not manual and (str(getattr(app,'_last_invoice_number',''))!=d['invoice_number'] or getattr(app.root,'current',None)!='thanks'):return
            state=self.l.store.get(key)['print_state']
            claimed=self.claim(key,'print') if state=='pending' else False
            # An explicit manual reprint of a previously printed invoice is
            # permitted. An ambiguous write requires operator review.
            if not claimed and not (manual and state=='sent'):return
            outcome='unknown'
            try:
                outcome=delivery.print_send(model,raw,cfg,self.printer._write_bytes_to_printer,commissioned=True)
                app._set_receipt_print_status('Receipt printed' if outcome=='sent' else 'Receipt print failed')
            finally:
                if claimed:self.l.store.finish_delivery(key,'print',{'sent':'sent','not_sent':'pending'}.get(outcome,'unknown'))

    def after_worker(self,app,n,stamp):
        try:
            row=self.managed(n,stamp)
            if not row:return
            key=row['data']['key']
            # On the original fiscal worker, queue UI-owned printing only for
            # the invoice still on the customer's thank-you screen.
            if row['data'].get('buyer'):
                def auto(_dt):
                    if str(getattr(app,'_last_invoice_number',''))==str(n) and getattr(app.root,'current',None)=='thanks':
                        def work():
                            try:self.print_invoice(app,key)
                            except Exception:print('[WA B2B] Paper delivery requires review')
                        threading.Thread(target=work,daemon=True).start()
                self.clock.schedule_once(auto,0)
            self.model(key)
            self.send_email(key)
        except Exception:
            print('[WA B2B] Document delivery requires review')

    def retry_once(self):
        if self.app is None or not self.target(self.app):return
        with self.lock:
            bp,allowed=self.fiscal.read_state()
            if not bp or int(allowed)!=1:return
            with self.pending_lock:keys=set(self.l.pending_fiscal())-self.pending_initial
            if keys:
                # Reuse the existing fiscal queue. Reconstruct only missing paid
                # managed entries after a restart; never charge or fulfil again.
                entries=self.fiscal.read_failed_invoices()
                present={(str(x['invoice_number']),str(x['issue_datetime_iso'])) for x in entries}
                for key in keys:
                    row=self.l.store.get(key);d=row['data']
                    pair=(d['invoice_number'],d['issue_datetime_iso'])
                    if pair not in present:
                        items=[dict(id=x['id'],label=x['label'],panel_position=x['panel_position'],
                                    price=x['price_cents']/100,tax_pct=x['tax_pct']) for x in d['items']]
                        amount,taxes=self.fiscal.get_amount_and_tax_entries(amount=None,tax_entries=None,items=items)
                        self.fiscal.append_failed_invoice(d['invoice_number'],d['issue_datetime_iso'],amount,taxes)
                # Select managed entries only; preserve legacy queue rows exactly.
                entries=self.fiscal.read_failed_invoices()
                selected=[];rest=[]
                for x in entries:
                    try:r=self.managed(x['invoice_number'],x['issue_datetime_iso'])
                    except Exception:r=None
                    (selected if r and r['data']['key'] in keys else rest).append(x)
                if selected:
                    g=dict(self.old_resend.__globals__)
                    g['read_failed_invoices']=lambda:selected
                    g['write_failed_invoices']=lambda kept:self.fiscal.write_failed_invoices(rest+kept)
                    retry=FunctionType(self.old_resend.__code__,g,self.old_resend.__name__,self.old_resend.__defaults__,self.old_resend.__closure__)
                    with self.fiscal.requests.Session() as session:retry(session)
        # Email recovery is safe away from the original screen. Do not print
        # receipts automatically during background retry or application startup.
        with self.l.store.tx() as c:
            rows=[r['key'] for r in c.execute("SELECT key FROM invoices WHERE payment='paid' AND email_state='pending'")]
        for key in rows:
            try:self.send_email(key)
            except Exception:print('[WA B2B] Email delivery requires review')

    def start_worker(self,app):
        self.app=app
        if self.thread is not None:return
        def loop():
            while not self.stop.wait(INTERVAL):
                try:self.retry_once()
                except Exception:print('[WA B2B] Fiscal retry requires review')
        self.thread=threading.Thread(target=loop,daemon=True,name='wa-invoice-retry')
        self.thread.start()

def install_live(ns):
    # Invoked by the inserted block immediately before the existing app entry.
    cls=ns['_RP_CLASS'];base=ns['base'];fiscal=ns['_fiscal_si']
    import receipt_printer as printer
    if str(getattr(base,'PANEL_TYPE','')).upper()!='F':
        raise RuntimeError('Tropicarium F only')
    if ns.get('_SI_PROCESS_TRANSACTION') is not fiscal.process_transaction:
        raise RuntimeError('Unexpected SI fiscal function binding')
    if tuple(str(getattr(fiscal,k)) for k in ('TAX_NUMBER','BUSINESS_PREMISE_ID','ELECTRONIC_DEVICE_ID'))!=EXPECTED:
        raise RuntimeError('Fiscal identity mismatch')
    cfg=SimpleNamespace(tax_number=ns['RECEIPT_PRINTER_TAX_NUMBER'],
        business_premise_id=ns['RECEIPT_PRINTER_BUSINESS_PREMISE_ID'],
        electronic_device_id=ns['RECEIPT_PRINTER_ELECTRONIC_DEVICE_ID'],
        business_name=ns['RECEIPT_PRINTER_BUSINESS_NAME'],
        operator_name=ns['RECEIPT_PRINTER_OPERATOR_NAME'],address_line=ns['RECEIPT_PRINTER_ADDRESS_LINE'],
        premise_name=ns['RECEIPT_PRINTER_PREMISE_NAME'],premise_address=ns['RECEIPT_PRINTER_PREMISE_ADDRESS'],
        vat_registered=ns['RECEIPT_PRINTER_VAT_REGISTERED'])
    seller=seller_from_cfg(cfg)
    policy={'operator':str(cfg.operator_name),'smtp':delivery.smtp_config(Path(ns['__file__']))}
    l=LiveLifecycle(core.Store(),seller,commissioned=True,ordinary_mode='confirmation')
    rt=Live(l,fiscal,printer,base,ns['Clock'],policy)
    original_payment=cls._start_payment_for_items
    original_worker=cls._worker_send
    original_print=cls._worker_print_last_receipt
    original_start=cls.on_start
    original_stop=cls.on_stop
    instrumented=candidate.instrument_payment(original_payment)
    def worker(app,n,stamp,*args,**kwargs):
        try:return original_worker(app,n,stamp,*args,**kwargs)
        finally:rt.after_worker(app,n,stamp)
    def manual(app,n):
        try:row=rt.l.row(n)
        except KeyError:return original_print(app,n)
        try:return rt.print_invoice(app,row['data']['key'],manual=True)
        except Exception:
            print('[WA B2B] Manual print requires review')
            app._set_receipt_print_status('Receipt print failed')
    def start(app,*a,**kw):
        result=original_start(app,*a,**kw)
        rt.start_worker(app)
        return result
    def stop(app,*a,**kw):
        rt.stop.set()
        return original_stop(app,*a,**kw)
    # Prepare and validate everything before replacing any runtime methods.
    cls._start_payment_for_items=instrumented
    cls._wa_before_pos=lambda app,*a:rt.before(app,*a)
    cls._wa_payment_blocked=lambda app,*a:rt.blocked(app,*a)
    cls._wa_payment_result=lambda app,*a:rt.result(app,*a)
    cls._wa_payment_exception=lambda app,*a:rt.exception(app,*a)
    cls._worker_send=worker
    cls._worker_print_last_receipt=manual
    cls.on_start=start;cls.on_stop=stop
    fiscal.send_one_invoice=rt.sender
    fiscal.resend_failed_invoices=rt.resend
    fiscal.append_invoice_log=rt.append_log
    base.process_transaction=rt.process
    bridge.install(cls,lifecycle=l)
    bridged_cart=cls.start_cart_checkout
    def guarded_cart(app,*a,**kw):
        if rt.target(app):
            try:
                reason='runtime_storage_error' if rt.hold else isolation_reason(l.store,app.cart_items())
            except Exception:
                rt.hold=True
                reason='runtime_storage_error'
            if reason:
                bridge.notify(app,1)
                print('[WA B2B] Checkout safety check:',reason)
                return
        return bridged_cart(app,*a,**kw)
    cls.start_cart_checkout=guarded_cart
    ns['_WA_B2B_LIVE_RUNTIME']=rt
    print('[WA B2B] Live customer checkout hooks installed (ordinary confirmation, business invoice)')

def atomic(path,data,mode):
    with NamedTemporaryFile(dir=path.parent,delete=False) as f:
        temp=Path(f.name)
        try:
            os.fchmod(f.fileno(),mode)
            f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(temp,path)
        finally:
            if temp.exists():temp.unlink()

def patched(source):
    if BEGIN in source or END in source:raise RuntimeError('Patch already present')
    tree=ast.parse(source)
    main=[n for n in tree.body if isinstance(n,ast.If) and ast.unparse(n.test)=="__name__ == '__main__'"]
    if len(main)!=1:raise RuntimeError('Unexpected main guard')
    lines=source.splitlines(keepends=True)
    nl='\r\n' if '\r\n' in source else '\n'
    block=nl.join([BEGIN,'from install_wa_b2b_tropicarium import install_live as _wa_b2b_install_live','_wa_b2b_install_live(globals())',END,'',''])
    lines.insert(main[0].lineno-1,block)
    out=''.join(lines)
    compile(out,'<patched kiosk>','exec')
    return out

def check_live(root):
    # Exercise new runtime hooks using exact installed sender and retry bodies.
    # No real network, device, fiscal state, credentials or application import.
    stamp='2026-12-10T12:00:00'
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',
        name='Test seller',address='Test 1',premise_name='Test kiosk',premise_address='Test 2',vat_registered=False)
    buyer=dict(tax_number='87654321',name='Test business',address='Test 3',email='test@example.invalid')
    items=[dict(id=1,panel_position=0,label='Šopek',price=27,tax_pct=0)]
    zoi='a'*32;eor='00000000-0000-4000-8000-000000000001'
    signed=[];online=[False];queue=[];legacy=[]
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
    def build(n,t,a,taxes):
        return {'InvoiceRequest':{'Invoice':{'TaxNumber':12345678,'InvoiceIdentifier':{
            'BusinessPremiseID':'TEST','ElectronicDeviceID':'0001','InvoiceNumber':str(n)},
            'IssueDateTime':t,'InvoiceAmount':a,'PaymentAmount':a,'TaxesPerSeller':[{'ExemptVATTaxableAmount':a}],
            'ProtectedID':zoi}}}
    def sign(payload):
        signed.append(copy.deepcopy(payload));return 'MOCK'
    def post(session,path,token):
        if not online[0]:raise ConnectionError('synthetic outage')
        return SimpleNamespace(status_code=200,text='synthetic',json=lambda:{'token':'mock'})
    def decode(token):
        return {},{'InvoiceResponse':{'Header':{},'UniqueInvoiceID':eor}}
    tree=ast.parse((root/'Fiscalisation.py').read_text(encoding='utf-8'))
    with TemporaryDirectory() as temp:
        log=Path(temp)/'log.jsonl'
        def old_append(n,t,a,taxes):
            with log.open('a',encoding='utf-8') as f:f.write(core.json_text(dict(invoice_number=n,issue_datetime_iso=t,amount=a,tax_entries=taxes))+'\n')
        def enqueue(n,t,a,taxes):
            queue.append(dict(invoice_number=n,issue_datetime_iso=t,amount=a,tax_entries=taxes))
        def write_queue(rows):queue[:]=rows
        g=dict(build_invoice_payload=build,build_jws_token=sign,post_token=post,decode_jws=decode,INVOICE_PATH='/mock',
            requests=SimpleNamespace(Session=Session),List=list,Dict=dict,Any=object,Tuple=tuple,
            read_failed_invoices=lambda:list(queue),write_failed_invoices=write_queue,append_invoice_log=old_append)
        sender=candidate.compiled_function(candidate.unique_function(tree,'send_one_invoice'),g)
        g['send_one_invoice']=sender
        resend=candidate.compiled_function(candidate.unique_function(tree,'resend_failed_invoices'),g)
        fiscal=SimpleNamespace(send_one_invoice=sender,resend_failed_invoices=resend,append_invoice_log=old_append,
            append_failed_invoice=enqueue,read_failed_invoices=lambda:list(queue),write_failed_invoices=write_queue,
            build_invoice_payload=build,read_state=lambda:(True,1),INVOICE_LOG_TXT=str(log),
            requests=SimpleNamespace(Session=Session),
            get_amount_and_tax_entries=lambda **kw:(sum(x['price'] for x in kw['items']),[]))
        def old_process(invoice_number,issue_datetime_iso,amount=None,*,tax_entries=None,items=None,allowed_override=None):
            if str(invoice_number)=='999':legacy.append(invoice_number);return {'legacy':True}
            amount=sum(x['price'] for x in items)
            ok,info=fiscal.send_one_invoice(None,invoice_number,issue_datetime_iso,amount,[])
            if ok:fiscal.append_invoice_log(invoice_number,issue_datetime_iso,amount,[])
            else:fiscal.append_failed_invoice(invoice_number,issue_datetime_iso,amount,[])
            return {'inv_ok':ok,'inv':info}
        base=SimpleNamespace(PANEL_TYPE='F',process_transaction=old_process)
        printer=SimpleNamespace(build_furs_qr_payload=lambda *a:'1'*60)
        l=LiveLifecycle(core.Store(Path(temp)/'db.sqlite3'),seller,commissioned=True)
        rt=Live(l,fiscal,printer,base,None,{'operator':'Test','smtp':{}})
        fiscal.send_one_invoice=rt.sender;fiscal.resend_failed_invoices=rt.resend;fiscal.append_invoice_log=rt.append_log
        g['send_one_invoice']=rt.sender;g['append_invoice_log']=rt.append_log
        base.process_transaction=rt.process
        app=SimpleNamespace(machine_country_code='SI',_backend_country_confirmed=True,_backend_confirmed_country='SI')
        rt.app=app
        key=life.Lifecycle.prepare(l,None,items,'101',stamp,buyer)
        rt.before(app,'101',stamp);rt.result(app,'101',stamp,27,{'outcome':'committed'})
        assert rt.process('999',stamp,items=items)=={'legacy':True}
        assert not rt.process('101',stamp,items=items)['inv_ok'] and len(queue)==1
        assert l.row('101')['zoi']==zoi and not l.row('101')['eor']
        m,pdf=rt.model(key);assert m['offline'] and not m['draft'] and pdf.startswith(b'%PDF-')
        assert 'test@example.invalid' not in core.json_text(signed)
        assert signed[-1]['InvoiceRequest']['Invoice']['CustomerVATNumber']==buyer['tax_number']
        # Another legacy row must survive independent managed retry.
        enqueue('999',stamp,12,[])
        online[0]=True
        rt.send_email=lambda k:None
        rt.retry_once()
        assert l.row('101')['eor']==eor and len(queue)==1 and queue[0]['invoice_number']=='999'
        assert rt.model(key)==(m,pdf) and len(log.read_text().splitlines())==1
        assert rt.sender(None,'101',stamp,27,[])[0] and len(signed)==2
        rt.append_log('101',stamp,27,[])
        assert len(log.read_text().splitlines())==1
        b=life.Lifecycle.prepare(l,None,items,'102',stamp,None)
        rt.before(app,'102',stamp);rt.result(app,'102',stamp,27,{'outcome':'committed'})
        assert rt.process('102',stamp,items=items)['inv_ok']
        assert 'CustomerVATNumber' not in signed[-1]['InvoiceRequest']['Invoice']
        assert not rt.model(b)[0]['buyer']
        assert rt.claim(key,'print') and not rt.claim(key,'print')
        l.store.finish_delivery(key,'print','sent')
        unknown=life.Lifecycle.prepare(l,None,items,'103',stamp,None)
        rt.before(app,'103',stamp)
        rt.result(app,'103',stamp,27,{'outcome':'unexpected'})
        other=[dict(id=2,panel_position=0,label='Other',price=27,tax_pct=0)]
        assert isolation_reason(l.store,other)=='unreviewed_terminal_outcome'
        assert not rt.hold
        approve_isolation(l.store,unknown)
        assert isolation_reason(l.store,items)=='affected_compartment'
        assert isolation_reason(l.store,other) is None
        assert isolation_reason(l.store,[dict(id=1,panel_position=2)]) is None
        assert l.store.get(unknown)['payment']=='unknown'
        assert unknown not in l.pending_fiscal()
        c=life.Lifecycle.prepare(l,None,other,'104',stamp,None)
        rt.before(app,'104',stamp)
        rt.result(app,'104',stamp,27,{'outcome':'declined'})
        assert l.store.get(c)['payment']=='declined'
        assert isolation_reason(l.store,other) is None
        print('PASS: reviewed unknown remains recorded; affected compartment blocked, unrelated checkout proceeds')
    print('PASS: new live adapter with actual FURS sender/retry functions, offline ZOI, frozen PDF, preserved legacy queue, no duplicate invoice log and isolated private sale')

def check(root):
    root=Path(root)
    candidate.check(root)
    delivery.preflight(root)
    source=(root/'Panel_backend_merged.py').read_bytes().decode('utf-8')
    patched(source)
    # Verify exact original fiscal queue helper names and expected bindings.
    f=ast.parse((root/'Fiscalisation.py').read_text(encoding='utf-8'))
    names={n.name for n in ast.walk(f) if isinstance(n,ast.FunctionDef)}
    required={'read_failed_invoices','write_failed_invoices','append_failed_invoice','append_invoice_log','get_amount_and_tax_entries','send_one_invoice','resend_failed_invoices'}
    if required-names:raise RuntimeError('Missing fiscal helpers: '+str(required-names))
    m=ast.parse(source)
    assignments={ast.unparse(t):ast.unparse(n.value) for n in m.body if isinstance(n,ast.Assign) for t in n.targets}
    if assignments.get('_SI_PROCESS_TRANSACTION') not in ('_fiscal_si.process_transaction','base.process_transaction'):raise RuntimeError('Unexpected SI binding')
    check_live(root)
    print('PASS: reversible live patch compiles; original fiscal queue helpers available')
    print('No application import or production source modification.')

def require_stopped():
    p=subprocess.run(['systemctl','--user','show','tropicarium-kiosk.service','--property=ActiveState','--value'],capture_output=True,text=True,check=True)
    if p.stdout.strip() not in ('inactive','failed'):
        raise RuntimeError('Stop tropicarium-kiosk.service before changing production source')

def check_rollback_db(root):
    # The unmodified sender cannot recover the buyer from this new database.
    # Never restore it while a managed paid/uncertain invoice is unresolved.
    if not core.DEFAULT_DB.exists():return
    import sqlite3
    with sqlite3.connect('file:'+str(core.DEFAULT_DB)+'?mode=ro',uri=True) as c:
        rows=c.execute("SELECT key,payment FROM invoices WHERE payment IN ('started','unknown') OR (payment='paid' AND eor IS NULL)").fetchall()
        paid=c.execute("SELECT snapshot FROM invoices WHERE payment='paid'").fetchall()
    if rows:raise RuntimeError('Rollback blocked: unresolved managed payment/fiscal records: '+str(len(rows)))
    # Even confirmed managed records must not remain in the old retry queue.
    # Resolve only known literal/local path expressions; never import fiscal code.
    business=[json.loads(r[0]) for r in paid if json.loads(r[0]).get('buyer')]
    if business:
        f=ast.parse((root/'Fiscalisation.py').read_text(encoding='utf-8'))
        values=[n.value for n in f.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FAILED_INVOICES_TXT' for t in n.targets)]
        try:
            if len(values)!=1:raise ValueError()
            queue=Path(ast.literal_eval(values[0]))
            if not queue.is_absolute():queue=root/queue
        except Exception:
            raise RuntimeError('Rollback after paid B2B requires checking the original failed-invoice queue path')
        if queue.exists():
            identities={(d['invoice_number'],d['issue_datetime_iso']) for d in business}
            for line in queue.read_text(encoding='utf-8').splitlines():
                if not line.strip():continue
                try:x=json.loads(line)
                except ValueError:raise RuntimeError('Review the original fiscal retry queue before rollback')
                if not isinstance(x,dict):raise RuntimeError('Review the original fiscal retry queue before rollback')
                if (str(x.get('invoice_number')),str(x.get('issue_datetime_iso'))) in identities:
                    raise RuntimeError('Rollback blocked: managed business invoice remains in legacy retry queue')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check',action='store_true');g.add_argument('--apply',action='store_true');g.add_argument('--remove',action='store_true')
    g.add_argument('--check-runtime',action='store_true')
    g.add_argument('--isolate-unknown',metavar='INVOICE_KEY')
    p.add_argument('--terminal-idle-confirmed',action='store_true')
    p.add_argument('--root',type=Path,default=Path.cwd())
    a=p.parse_args();root=a.root.resolve();target=root/'Panel_backend_merged.py';bak=root/BACKUP
    if a.check_runtime:check_live(root);return
    if a.isolate_unknown:
        if not a.terminal_idle_confirmed:
            raise RuntimeError('Verify POS has no active or pending authorization, commit or rollback first')
        require_stopped()
        if not core.DEFAULT_DB.is_file():raise RuntimeError('Production invoice DB missing')
        store=core.Store()
        init_tables(store)
        approve_isolation(store,a.isolate_unknown)
        print('Unknown payment retained; affected compartments isolated; unrelated purchases allowed after restart')
        return
    if a.check:check(root);return
    if a.apply:
        require_stopped()
        check(root)
        old=target.read_bytes()
        new=patched(old.decode('utf-8')).encode('utf-8')
        if bak.exists():
            if bak.is_symlink() or bak.read_bytes()!=old:raise RuntimeError('Existing backup differs; preserve/review it first')
        else:
            # The production source may contain SMTP credentials; restrict backup.
            fd=os.open(bak,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as f:f.write(old);f.flush();os.fsync(f.fileno())
        atomic(target,new,stat.S_IMODE(target.stat().st_mode))
        print('Installed customer checkout hook. Backup:',bak.name)
        print('Restart the kiosk separately to activate.')
    else:
        require_stopped()
        check_rollback_db(root)
        if not bak.is_file():raise RuntimeError('Backup missing')
        old=bak.read_bytes()
        expected=patched(old.decode('utf-8')).encode('utf-8')
        if target.read_bytes()!=expected:
            raise RuntimeError('Production source changed since install; refusing to overwrite')
        atomic(target,old,stat.S_IMODE(target.stat().st_mode))
        print('Original source restored byte-for-byte; invoice database retained.')
        print('Restart separately. Reconcile any paid managed invoices before returning to ordinary service.')

if __name__=='__main__':main()
