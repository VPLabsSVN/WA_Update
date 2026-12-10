#!/usr/bin/env python3
"""WA Tropicarium production-runtime candidate, v1.

Contains real POS instrumentation, an adapter for the existing FURS sender,
a persistent retry worker, and shared document delivery. The CLI only
checks source and runs isolated tests. It cannot activate production.
A reviewed commissioning policy (including registration and offline issuance)
is still required before installing the live hooks.
"""
import argparse
import ast
import copy
import inspect
import os
import textwrap
import threading
import time
from pathlib import Path
from types import FunctionType, SimpleNamespace
from tempfile import TemporaryDirectory
from uuid import UUID

import wa_invoice_core as core
import wa_invoice_lifecycle as life
import wa_invoice_delivery as delivery
import wa_b2b_checkout_bridge as bridge
from wa_b2b_integrated_check import inject_payment_hooks, unique_function

def compiled_function(node,globals_dict):
    """Compile the selected body only. Preserve original runtime globals."""
    node=copy.deepcopy(node)
    if node.decorator_list or node.args.defaults or any(x is not None for x in node.args.kw_defaults):
        raise RuntimeError('Unexpected function decorators/defaults')
    node.returns=None
    for a in node.args.posonlyargs+node.args.args+node.args.kwonlyargs:
        a.annotation=None
    if node.args.vararg:node.args.vararg.annotation=None
    if node.args.kwarg:node.args.kwarg.annotation=None
    namespace=dict(globals_dict)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),
                 '<WA isolated function>','exec'),namespace)
    return FunctionType(namespace[node.name].__code__,globals_dict,node.name)

def instrument_payment(original):
    node=unique_function(ast.parse(textwrap.dedent(inspect.getsource(original))),
                         '_start_payment_for_items')
    return compiled_function(inject_payment_hooks(node),original.__globals__)

def sender_with_payload(sender,payload,*,expected):
    """Reuse the exact existing signing, TLS, response validation and ZOI code.
    No global monkeypatch and no shared current buyer. Scope the payload to one
    invocation; do not allow it to be used for a different invoice.
    """
    sent=False
    def build(n,stamp,amount,taxes):
        nonlocal sent
        if sent or (str(n),str(stamp),core.money(amount))!=expected:
            raise ValueError('FURS sender identity mismatch')
        sent=True
        return copy.deepcopy(payload)
    g=dict(sender.__globals__)
    g['build_invoice_payload']=build
    return FunctionType(sender.__code__,g,sender.__name__,sender.__defaults__,sender.__closure__)

class FiscalAdapter:
    """One fiscal queue for managed invoices; leave legacy rows in legacy queue."""
    def __init__(self,lifecycle,fiscal,session_factory):
        self.lifecycle=lifecycle
        self.fiscal=fiscal
        self.session_factory=session_factory
        self.lock=threading.RLock()

    def build(self,d):
        amount=d['total_cents']/100
        items=[dict(id=x['id'],label=x['label'],panel_position=x['panel_position'],
                    price=x['price_cents']/100,tax_pct=x['tax_pct']) for x in d['items']]
        resolved,taxes=self.fiscal.get_amount_and_tax_entries(amount=None,tax_entries=None,items=items)
        if core.money(resolved)!=d['total_cents']:
            raise ValueError('Fiscal total mismatch')
        return self.fiscal.build_invoice_payload(d['invoice_number'],d['issue_datetime_iso'],resolved,taxes)

    def attempt(self,key):
        with self.lock:
            row=self.lifecycle.store.get(key)
            if row['payment']!='paid':
                return {'status':'reconcile'}
            if row['eor']:
                return dict(status='confirmed',zoi=row['zoi'],eor=row['eor'])
            bp,allowed=self.fiscal.read_state()
            if int(bp)!=1 or int(allowed)!=1:
                return {'status':'pending'}
            d=row['data']
            # FURS request remains local and is never returned to backend.
            def submit(payload):
                sender=sender_with_payload(self.fiscal.send_one_invoice,payload,
                    expected=(d['invoice_number'],d['issue_datetime_iso'],d['total_cents']))
                amount=d['total_cents']/100
                with self.session_factory() as session:
                    return sender(session,d['invoice_number'],d['issue_datetime_iso'],amount,[])
            return self.lifecycle.fiscal_attempt(key,self.build,submit)

    def route(self,original,invoice_number,issue_datetime_iso,amount=None,*,tax_entries=None,
              items=None,allowed_override=None):
        with self.lock:
            try:row=self.lifecycle.row(invoice_number,issue_datetime_iso)
            except KeyError:
                return original(invoice_number=invoice_number,issue_datetime_iso=issue_datetime_iso,
                                amount=amount,tax_entries=tax_entries,items=items,
                                allowed_override=allowed_override)
            # Never silently fall back to ordinary fiscalization for a managed sale.
            if allowed_override is not None and int(allowed_override)==0:
                return dict(skipped=True,reason='allowed=0',country_code='SI')
            if row['payment']!='paid':
                return dict(inv_ok=False,country_code='SI',reason='payment reconciliation required')
            result=self.attempt(row['data']['key'])
            if result['status']=='confirmed':
                return dict(inv_ok=True,country_code='SI',
                            inv=dict(zoi=result['zoi'],eor=result['eor']))
            return dict(inv_ok=False,queued_failed=True,country_code='SI',
                        reason='managed local retry pending')

class RuntimeLifecycle(life.Lifecycle):
    """The activation gate intentionally stays closed in candidate v1."""
    def enabled(self,app):
        return False
    def business_ready(self,app):
        return False

class Runtime:
    def __init__(self,lifecycle,fiscal_adapter,printer_module,policy):
        self.lifecycle=lifecycle
        self.fiscal=fiscal_adapter
        self.printer=printer_module
        self.policy=dict(policy)
        self.stop=threading.Event()
        self.thread=None
        self.hold=False
        self.app=None
        self.archive_lock=threading.RLock()

    def row(self,n,stamp):
        try:return self.lifecycle.row(n,stamp)
        except KeyError:return None

    def before_pos(self,n,stamp):
        row=self.row(n,stamp)
        if row:
            if self.hold:raise RuntimeError('Payment reconciliation required')
            self.lifecycle.before_pos(n,stamp)

    def blocked(self,n,stamp):
        row=self.row(n,stamp)
        if row:self.lifecycle.blocked(n,stamp)

    def result(self,n,stamp,total,result):
        try:
            if self.row(n,stamp):
                if self.lifecycle.result(n,stamp,total,result)=='unknown':
                    self.hold=True
        except Exception:
            # Preserve the committed payment's original delivery callback.
            self.hold=True
            print('[WA B2B] Payment record reconciliation required')

    def exception(self,n,stamp):
        try:
            row=self.row(n,stamp)
            if row and row['payment']=='prepared':
                self.lifecycle.blocked(n,stamp)
            elif row and row['payment']=='started':
                self.lifecycle.payment_exception(n,stamp)
                self.hold=True
        except Exception:
            self.hold=True
            print('[WA B2B] Payment record reconciliation required')

    def model(self,doc):
        # The future installer must supply reviewed legal wording.
        return delivery.canonical(doc,self.printer.build_furs_qr_payload,
                                  draft=True,exemption_note=self.policy.get('exemption_note'),
                                  operator_label=self.policy.get('operator_label'))

    def archive(self,model):
        if not model['draft']:
            raise RuntimeError('Candidate permits draft documents only')
        number=core.clean(model['number'],80)
        if not all(c.isascii() and (c.isalnum() or c=='-') for c in number):
            raise ValueError('Unsafe archive identifier')
        folder=self.lifecycle.store.path.parent/'draft-pdf'
        with self.archive_lock:
            folder.mkdir(mode=0o700,exist_ok=True)
            st=folder.stat()
            if folder.is_symlink() or st.st_uid!=os.getuid() or st.st_mode & 0o077:
                raise PermissionError('Unsafe PDF directory')
            target=folder/('WA-'+number+'.pdf')
            if target.exists():
                if target.is_symlink() or target.stat().st_uid!=os.getuid() or target.stat().st_mode & 0o077:
                    raise PermissionError('Unsafe PDF archive')
                data=target.read_bytes()
                if not data.startswith(b'%PDF-'):raise ValueError('Corrupt PDF')
                return data
            pdf=delivery.pdf_bytes(model)
            from tempfile import NamedTemporaryFile
            with NamedTemporaryFile(dir=folder,delete=False) as tmp:
                name=tmp.name
                try:
                    tmp.write(pdf);tmp.flush();os.fsync(tmp.fileno())
                    os.replace(name,target)
                finally:
                    if os.path.exists(name):os.unlink(name)
            return pdf

    def retry_once(self):
        # This method is usable with injected mock transports. No POS
        # operations or hardware delivery are called by the retry worker.
        for key in self.lifecycle.pending_fiscal():
            try:self.fiscal.attempt(key)
            except Exception:
                print('[WA B2B] Managed fiscal attempt requires review')
        # Actual paper/email delivery is deliberately not commissioned.
        # Delayed fiscal confirmation must not print a previous customer's
        # invoice while a different customer is at the machine.

    def start_worker(self):
        raise RuntimeError('Live retry worker not commissioned in candidate v1')

    def install(self,cls,base):
        raise RuntimeError('Live installation withheld until registration, offline issuance and delivery policy are reviewed')

def stage_plan(root):
    root=Path(root)
    names=('Panel.py','Panel_backend_merged.py','Fiscalisation.py','receipt_printer.py')
    trees={}
    sources={}
    for name in names:
        source=(root/name).read_text(encoding='utf-8')
        compile(source,name,'exec')
        sources[name]=source;trees[name]=ast.parse(source)
    p=trees['Panel.py']
    f=trees['Fiscalisation.py']
    m=trees['Panel_backend_merged.py']
    payment=unique_function(p,'_start_payment_for_items')
    instrumented=inject_payment_hooks(payment)
    compile(ast.fix_missing_locations(ast.Module(body=[instrumented],type_ignores=[])),
            '<candidate POS patch>','exec')
    sender=unique_function(f,'send_one_invoice')
    calls={ast.unparse(n.func) for n in ast.walk(sender) if isinstance(n,ast.Call)}
    if not {'build_invoice_payload','build_jws_token','post_token','decode_jws'}<=calls:
        raise RuntimeError('Fiscal sender anchors changed')
    cls=[n for n in m.body if isinstance(n,ast.ClassDef) and n.name=='PanelBackendReservationApp']
    if len(cls)!=1:raise RuntimeError('Expected single runtime app class')
    methods={n.name:n for n in cls[0].body if isinstance(n,ast.FunctionDef)}
    for name in ('start_cart_checkout','checkout_from_detail'):
        node=methods.get(name)
        if not node:raise RuntimeError('Backend checkout override missing: '+name)
        calls={ast.unparse(n.func) for n in ast.walk(node) if isinstance(n,ast.Call)}
        if 'super().'+name not in calls or 'self._is_item_reserved' not in calls:
            raise RuntimeError('Backend reservation guard changed: '+name)
    guards=[n for n in m.body if isinstance(n,ast.If) and ast.unparse(n.test)=="__name__ == '__main__'"]
    if len(guards)!=1:raise RuntimeError('Expected single application entry point')
    rp=[n for n in m.body if isinstance(n,ast.Assign) and ast.unparse(n.value)=='_rp_cart'
        and any(ast.unparse(t)=='_RP_CLASS.start_cart_checkout' for t in n.targets)]
    if len(rp)!=1 or rp[0].lineno>=guards[0].lineno:
        raise RuntimeError('Reservation runtime assignment changed')
    if 'WA_TROPICARIUM_CUSTOMER_REOPEN_V1' not in sources['Panel_backend_merged.py']:
        raise RuntimeError('Tropicarium customer reopen patch missing')
    if 'WA_B2B_ADMIN_PREVIEW_V1' in sources['Panel_backend_merged.py']:
        raise RuntimeError('Old admin preview still installed')
    print('PASS: exact POS instrumentation anchors and original fiscal sender anchors')
    print('PASS: actual backend direct/cart reservation guards and final app entry point')
    print('PASS: customer reopen patch present, old admin preview absent')
    print('Runtime candidate compiled in memory only; no source files patched.')
    return sender

def check_sender(root,sender_node):
    # Execute ACTUAL installed send_one_invoice body with isolated mock
    # signing/HTTP/response functions, without importing Fiscalisation.py.
    stamp='2026-12-10T12:00:00'
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',
                name='Test seller',address='Test 1',premise_name='Test kiosk',
                premise_address='Test 2',vat_registered=False)
    buyer=dict(tax_number='87654321',name='Test business',address='Test 3',email='test@example.invalid')
    items=[dict(id=1,panel_position=0,label='Šopek',price=27,tax_pct=0)]
    zoi='a'*32;eor='00000000-0000-4000-8000-000000000001'
    signed=[];posts=[];available=[False]
    def builder(n,t,a,taxes):
        return {'InvoiceRequest':{'Invoice':{'TaxNumber':12345678,'InvoiceIdentifier':{
            'BusinessPremiseID':'TEST','ElectronicDeviceID':'0001','InvoiceNumber':n},
            'IssueDateTime':t,'InvoiceAmount':a,'PaymentAmount':a,'TaxesPerSeller':[{'ExemptVATTaxableAmount':a}],
            'ProtectedID':zoi}}}
    def sign(payload):
        signed.append(copy.deepcopy(payload))
        return 'SYNTHETIC_TOKEN'
    def post(session,path,token):
        posts.append(token)
        if not available[0]:raise OSError('synthetic unavailable')
        return SimpleNamespace(status_code=200,text='synthetic',json=lambda:{'token':'mock-response'})
    def decode(token):
        return {},{'InvoiceResponse':{'Header':{},'UniqueInvoiceID':eor}}
    namespace=dict(requests=SimpleNamespace(Session=object),Tuple=tuple,Dict=dict,List=list,Any=object,
                   build_invoice_payload=builder,build_jws_token=sign,post_token=post,
                   decode_jws=decode,INVOICE_PATH='/mock')
    sender=compiled_function(sender_node,namespace)
    class Session:
        def __enter__(self):return self
        def __exit__(self,*a):pass
    fake=SimpleNamespace(send_one_invoice=sender,build_invoice_payload=builder,
                         read_state=lambda:(True,1),
                         get_amount_and_tax_entries=lambda **kw:(sum(x['price'] for x in kw['items']),[]))
    with TemporaryDirectory() as temp:
        path=Path(temp)/'test.sqlite3'
        l=life.Lifecycle(core.Store(path),seller,commissioned=True)
        a=l.prepare(None,items,'101',stamp,buyer)
        b=l.prepare(None,items,'102',stamp,None)
        for n in ('101','102'):
            l.before_pos(n,stamp);l.result(n,stamp,27,{'outcome':'committed'})
        transport=FiscalAdapter(l,fake,Session)
        calls=[]
        def original(**kw):calls.append(kw);return {'legacy':True}
        assert transport.route(original,'999',stamp,items=items)=={'legacy':True}
        assert transport.route(original,'101',stamp,items=items)['queued_failed']
        assert len(posts)==1 and len(calls)==1
        assert signed[-1]['InvoiceRequest']['Invoice']['CustomerVATNumber']==buyer['tax_number']
        # Reopen durable record, same original FURS sender and invoice.
        l=life.Lifecycle(core.Store(path),seller,commissioned=True)
        transport=FiscalAdapter(l,fake,Session)
        available[0]=True
        assert transport.attempt(a)['status']=='confirmed'
        assert signed[0]==signed[1]
        assert transport.route(original,'101',stamp,items=items)['inv_ok']
        assert len(posts)==2
        assert transport.attempt(b)['status']=='confirmed'
        assert 'CustomerVATNumber' not in signed[-1]['InvoiceRequest']['Invoice']
        assert buyer['email'] not in core.json_text(signed)
        assert not l.pending_fiscal()
        print('PASS: actual installed FURS sender body with mock signing/HTTP; original buyer on retry, no buyer on private sale, confirmed result reused, legacy route unchanged')
    print('Synthetic transport only; no actual FURS requests.')

def check(root):
    sender=stage_plan(root)
    check_sender(root,sender)
    print('Candidate v1 is not an installer and cannot enable live payments.')
    print('No application restart, production file modification, fiscal request or delivery.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true',required=True)
    p.add_argument('--root',type=Path,default=Path.cwd())
    a=p.parse_args()
    check(a.root)
