#!/usr/bin/env python3
"""Integrated offline checkout test against the installed Panel.py functions.

Does not import Panel.py/Panel_backend_merged.py/Fiscalisation.py, start Kivy,
connect to devices, alter invoice counters, send email, print or call FURS.
Only selected functions are compiled in an isolated namespace with mocks.
No production installer is included; commissioning remains a separate step.
"""
import argparse
import ast
import copy
import inspect
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from dataclasses import dataclass

import wa_invoice_core as core
import wa_invoice_lifecycle as life
import wa_invoice_delivery as delivery
import wa_b2b_checkout_bridge as bridge

def unique_function(tree,name):
    nodes=[n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name==name]
    if len(nodes)!=1:raise RuntimeError('Expected exactly one '+name)
    return copy.deepcopy(nodes[0])

def inject_payment_hooks(node):
    """Instrument exact pre-charge, result, relay-block and exception points."""
    hits=dict(block=0,start=0,result=0,exception=0)
    def hook(name,*args):
        return ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id='self',ctx=ast.Load()),attr=name,ctx=ast.Load()),
                                     args=[ast.Name(id=a,ctx=ast.Load()) for a in args],keywords=[]))
    class Patch(ast.NodeTransformer):
        def visit_Expr(self,n):
            if isinstance(n.value,ast.Call) and ast.unparse(n.value.func)=='self._block_payment_before_start':
                hits['block']+=1
                return [hook('_wa_payment_blocked','invoice_number','issue_datetime_iso'),n]
            return self.generic_visit(n)
        def visit_Assign(self,n):
            if isinstance(n.value,ast.Call) and ast.unparse(n.value.func)=='self.payment_service.take_payment':
                if [ast.unparse(x) for x in n.targets]!=['result'] or ast.unparse(n.value)!='self.payment_service.take_payment(total)':
                    raise RuntimeError('POS call shape changed')
                hits['start']+=1;hits['result']+=1
                return [hook('_wa_before_pos','invoice_number','issue_datetime_iso'),n,
                        hook('_wa_payment_result','invoice_number','issue_datetime_iso','total','result')]
            if len(n.targets)==1 and ast.unparse(n.targets[0])=='error_text' and ast.unparse(n.value)=='str(e)':
                hits['exception']+=1
                return [hook('_wa_payment_exception','invoice_number','issue_datetime_iso'),n]
            return self.generic_visit(n)
    node=Patch().visit(copy.deepcopy(node))
    if hits!={'block':1,'start':1,'result':1,'exception':1}:
        raise RuntimeError('Unexpected payment anchors: '+str(hits))
    return ast.fix_missing_locations(node)

class PaymentHooks:
    """Reusable hooks for managed checkout only; unmanaged purchases bypass."""
    def __init__(self,lifecycle):
        self.lifecycle=lifecycle
        self.hold=False
    def managed(self,n,stamp):
        try:return self.lifecycle.row(n,stamp)
        except KeyError:return None
    def blocked(self,n,stamp):
        if self.managed(n,stamp):
            self.lifecycle.blocked(n,stamp)
    def before(self,n,stamp):
        if self.managed(n,stamp):
            if self.hold:raise RuntimeError('Invoice storage reconciliation required')
            self.lifecycle.before_pos(n,stamp)
    def result(self,n,stamp,total,result):
        # A committed charge must still go through existing delivery callback
        # even if a disk error prevents the new store from being updated.
        try:
            if self.managed(n,stamp):
                self.lifecycle.result(n,stamp,total,result)
        except Exception:
            self.hold=True
            print('[WA B2B] Payment record reconciliation required')
    def exception(self,n,stamp):
        try:
            row=self.managed(n,stamp)
            if row and row['payment']=='prepared':self.lifecycle.blocked(n,stamp)
            elif row and row['payment']=='started':self.lifecycle.payment_exception(n,stamp)
        except Exception:
            self.hold=True
            print('[WA B2B] Payment outcome reconciliation required')

def compile_function(node,namespace):
    # Execute only a single selected definition, not its source module.
    # No decorators or default expressions may run at definition time.
    if node.decorator_list or node.args.defaults or any(x is not None for x in node.args.kw_defaults):
        raise RuntimeError('Unexpected decorator/default on '+node.name)
    node=copy.deepcopy(node)
    node.returns=None
    for a in node.args.posonlyargs+node.args.args+node.args.kwonlyargs:
        a.annotation=None
    if node.args.vararg:node.args.vararg.annotation=None
    if node.args.kwarg:node.args.kwarg.annotation=None
    module=ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[]))
    ns=dict(namespace)
    exec(compile(module,'<isolated production function>','exec'),ns)
    return ns[node.name]

class ImmediateClock:
    # Production callbacks are asynchronous. Here run deterministically.
    @staticmethod
    def schedule_once(fn,delay=0):fn(delay)

class ImmediateThread:
    def __init__(self,target,daemon=True,args=(),kwargs=None):
        self.target=target;self.args=args;self.kwargs=kwargs or {}
    def start(self):self.target(*self.args,**self.kwargs)

class FakePOS:
    def __init__(self,app):self.app=app
    def take_payment(self,total):
        a=self.app;a.charges.append(total)
        if a.outcome=='exception':raise OSError('Synthetic terminal failure')
        return {'outcome':a.outcome}

class FakeLifecycle(life.Lifecycle):
    def enabled(self,app):return True
    def business_ready(self,app):return not app.hooks.hold

def run(root):
    root=Path(root)
    core.preflight(root)
    bridge.preflight(root)
    delivery.preflight(root)
    source=(root/'Panel.py').read_text(encoding='utf-8')
    tree=ast.parse(source)
    selected=('checkout_from_detail','cart_items','start_cart_checkout',
              '_start_payment_for_items','_handle_payment_result','_handle_payment_failure',
              '_block_payment_before_start')
    nodes={n:unique_function(tree,n) for n in selected}
    nodes['_start_payment_for_items']=inject_payment_hooks(nodes['_start_payment_for_items'])
    merged=ast.parse((root/'Panel_backend_merged.py').read_text(encoding='utf-8'))
    rp=unique_function(merged,'_rp_cart')
    country=unique_function(merged,'_start_cart_checkout_country_safe')
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',
                name='Test seller',address='Test 1',premise_name='Test kiosk',
                premise_address='Test 2',vat_registered=False)
    counter=[1000];logs=[]
    def next_number():counter[0]+=1;return str(counter[0])
    ns=dict(PANEL_POSITION=0,DEFAULT_TAX_PERCENT=0,deepcopy=copy.deepcopy,
            next_invoice_number=next_number,datetime=datetime,Clock=ImmediateClock,
            threading=SimpleNamespace(Thread=ImmediateThread),
            append_payment_terminal_log=lambda x:logs.append(x))
    class App:
        def __init__(self,lifecycle):
            self.hooks=PaymentHooks(lifecycle)
            self.root=SimpleNamespace(current='item_detail',get_screen=lambda name:SimpleNamespace(ids=SimpleNamespace(cart_checkout_btn=SimpleNamespace(disabled=False))))
            self.current_item_position=0;self.current_item_id=1
            self.cart_entries=[]
            self.catalog={(0,1):dict(id=1,label='Test A',price=27,tax_pct=0,enabled=True),
                          (2,1):dict(id=1,label='Test B',price=10,tax_pct=0,enabled=True)}
            self._backend_country_confirmed=True
            self._backend_confirmed_country=self.machine_country_code='SI'
            self._checkout_in_progress=False
            self.payment_ready=True;self.payment_start_error=''
            self.payment_service=FakePOS(self)
            self.charges=[];self.completed=[];self.outcome='committed';self.relay_ready=True
        def _get_panel_item(self,p,i):return self.catalog.get((int(p),int(i)))
        def update_cart_badge(self):pass
        def refresh_cart_screen(self):pass
        def goto_cart(self):self.root.current='cart'
        def _reset_inactivity_timer(self):pass
        def t(self,k):return k
        def _format_bouquet_name(self,i):return str(i['label'])
        def _check_items_ready_for_payment(self,items):return self.relay_ready,'relay unavailable'
        def _show_payment_message(self,lines,footer):pass
        def backend_post_event_async(self,*a,**kw):pass
        def _complete_successful_purchase(self,items,n,stamp,total):
            # Real hardware, inventory and backend are deliberately mocked.
            self.completed.append((copy.deepcopy(items),n,stamp,total))
            self.cart_entries.clear();self._checkout_in_progress=False
            self.root.current='thanks'
        def _wa_payment_blocked(self,*a):self.hooks.blocked(*a)
        def _wa_before_pos(self,*a):self.hooks.before(*a)
        def _wa_payment_result(self,*a):self.hooks.result(*a)
        def _wa_payment_exception(self,*a):self.hooks.exception(*a)
    for name,node in nodes.items():setattr(App,name,compile_function(node,ns))
    # Reuse the production country and reservation wrappers in their real order.
    App.start_cart_checkout=compile_function(country,dict(_PRE_COUNTRY_SAFE_START_CART_CHECKOUT=App.start_cart_checkout))
    App.start_cart_checkout=compile_function(rp,dict(_rp_target=lambda:True,_RP_OLD_CART=App.start_cart_checkout))
    @dataclass(frozen=True)
    class Buyer:
        tax_number:str='87654321'
        name:str='Test business'
        address:str='Test 3'
        registration_number:str='1'
        email:str='test@example.invalid'
    dialogs=[];notices=[]
    def dialog(app,finish,cancel):dialogs.append((finish,cancel))
    with tempfile.TemporaryDirectory() as temp:
        db=Path(temp)/'test.sqlite3'
        l=FakeLifecycle(core.Store(db),seller,commissioned=True)
        bridge.install(App,lifecycle=l,dialog=dialog,notice=lambda app,kind:notices.append(kind))
        a=App(l)
        a.checkout_from_detail()
        assert len(dialogs)==1 and not a.charges and counter[0]==1000
        a.checkout_from_detail();assert len(dialogs)==1
        finish,cancel=dialogs[-1];cancel();finish(Buyer())
        assert not a.charges and counter[0]==1000
        a.checkout_from_detail();dialogs[-1][0](Buyer())
        assert a.charges==[27] and len(a.completed)==1
        items,n,stamp,total=a.completed[-1]
        assert l.row(n,stamp)['payment']=='paid' and l.row(n)['data']['buyer']['email']==Buyer().email
        assert all('buyer' not in x and 'email' not in x for x in items)
        first=n
        a.root.current='cart';a.cart_entries=[dict(panel_position=0,id=1),dict(panel_position=2,id=1)]
        a.start_cart_checkout();dialogs[-1][0](None)
        assert a.charges==[27,37] and len(a.completed)==2
        second=a.completed[-1][1]
        assert l.row(second)['data']['buyer'] is None
        a.root.current='item_detail';a.relay_ready=False
        a.checkout_from_detail();dialogs[-1][0](Buyer())
        assert a.charges==[27,37] and l.row(str(counter[0]))['payment']=='aborted'
        a.relay_ready=True;a.outcome='declined';a.root.current='cart'
        a.start_cart_checkout();dialogs[-1][0](Buyer())
        assert l.row(str(counter[0]))['payment']=='declined' and len(a.completed)==2
        a.outcome='exception';a.start_cart_checkout();dialogs[-1][0](Buyer())
        assert l.row(str(counter[0]))['payment']=='unknown' and len(a.completed)==2
        a.outcome='committed';a._wa_rp_busy=True
        count=len(dialogs);a.start_cart_checkout();assert len(dialogs)==count
        a._wa_rp_busy=False;a.root.current='cart'
        a.start_cart_checkout();a.catalog[(0,1)]['price']=30;dialogs[-1][0](Buyer())
        assert notices[-1]==0 and len(a.completed)==2
        # Fiscal retry and document delivery after reopening the database.
        l=life.Lifecycle(core.Store(db),seller,commissioned=True)
        zoi='a'*32;eor='00000000-0000-4000-8000-000000000001'
        def build(d):
            amount=d['total_cents']/100
            return {'InvoiceRequest':{'Invoice':{'TaxNumber':12345678,
                'InvoiceIdentifier':{'BusinessPremiseID':'TEST','ElectronicDeviceID':'0001','InvoiceNumber':d['invoice_number']},
                'IssueDateTime':d['issue_datetime_iso'],'InvoiceAmount':amount,'PaymentAmount':amount,
                'TaxesPerSeller':[{'ExemptVATTaxableAmount':amount}],'ProtectedID':zoi}}}
        requests=[]
        def accept(p):
            requests.append(p)
            return True,dict(zoi=zoi,eor=eor)
        key=l.key(first)
        assert l.fiscal_attempt(key,build,lambda p:(False,{}))['status']=='pending'
        assert l.fiscal_attempt(key,build,accept)['status']=='confirmed'
        assert requests[-1]['InvoiceRequest']['Invoice']['CustomerVATNumber']==Buyer().tax_number
        assert l.fiscal_attempt(l.key(second),build,accept)['status']=='confirmed'
        assert 'CustomerVATNumber' not in requests[-1]['InvoiceRequest']['Invoice']
        rendered=[]
        def printer(doc,recipient):
            m=delivery.canonical(doc,lambda *x:'1'*60)
            assert m['draft'] and delivery.paper_bytes(m,lambda x:b'MOCK QR')
            rendered.append(m);return 'sent'
        def email(doc,recipient):
            m=delivery.canonical(doc,lambda *x:'1'*60)
            pdf=delivery.pdf_bytes(m)
            msg=delivery.message(m,recipient,'sender@example.invalid',pdf)
            assert list(msg.iter_attachments())[0].get_payload(decode=True)==pdf
            rendered.append(m);return 'sent'
        assert l.deliver(key,'print',printer)=='sent'
        assert l.deliver(key,'email',email)=='sent' and rendered[0]==rendered[1]
        assert l.deliver(key,'print',printer)=='sent' and len(rendered)==2
        assert l.deliver(l.key(second),'print',printer)=='manual_only'
        assert len(a.completed)==2 and len(a.charges)==4
    print('PASS: actual installed direct/cart checkout and POS function bodies in isolated mock runtime')
    print('PASS: choice before invoice allocation/POS, cancellation, private/business, F+E2 cart, relay block, decline, unknown outcome, reservation guard, changed cart')
    print('PASS: persistent buyer fiscal retry and matching paper/PDF delivery; no duplicate print')
    print('OFFLINE ONLY: no kiosk installation, no real hardware, payment, FURS or SMTP calls.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true',required=True)
    p.add_argument('--root',type=Path,default=Path.cwd())
    a=p.parse_args()
    run(a.root)
