#!/usr/bin/env python3
"""WA checkout bridge V2 with native kiosk-shell context. Importing or testing does not install hooks.
The final production installer must provide a complete invoice lifecycle adapter.
No live payment, printer, network or fiscal operation is performed by CLI tests.
"""
import argparse
import ast
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from pathlib import Path

MESSAGES={
    'si':('Nakup se je spremenil. Poskusite znova.','Račun na podjetje trenutno ni na voljo.'),
    'en':('Purchase has changed. Please try again.','Business invoicing is currently unavailable.'),
    'de':('Der Einkauf wurde geändert. Bitte erneut versuchen.','Firmenrechnungen sind derzeit nicht verfügbar.'),
    'hr':('Kupnja je promijenjena. Pokušajte ponovno.','Račun za tvrtku trenutačno nije dostupan.'),
}

def signature(app):
    entries=tuple((int(x['panel_position']),int(x['id'])) for x in app.cart_entries)
    rows=tuple(sorted((int(x['panel_position']),int(x['id']),str(x.get('label','')),
                       Decimal(str(x['price'])),Decimal(str(x['tax_pct'])),bool(x.get('enabled',False)))
                      for x in app.cart_items()))
    if not entries or len(entries)!=len(rows) or len(set(entries))!=len(entries):
        return None
    if set(entries)!={(r[0],r[1]) for r in rows} or not all(r[-1] for r in rows):
        return None
    if not all(r[3].is_finite() and r[3]>=0 and r[4].is_finite() for r in rows):
        return None
    return entries,rows

def busy(app):
    return bool(getattr(app,'_checkout_in_progress',False) or getattr(app,'_wa_rp_busy',False))

def notify(app,kind):
    lang=getattr(app,'lang','si')
    message=MESSAGES.get(lang,MESSAGES['si'])[kind]
    try:
        from kivy.uix.label import Label
        from kivy.uix.popup import Popup
        label=Label(text=message,halign='center',valign='middle')
        label.bind(size=lambda obj,size:setattr(obj,'text_size',size))
        popup=Popup(title='',content=label,size_hint=(.85,.35),auto_dismiss=True)
        popup.open()
    except Exception:
        print('[WA B2B] Checkout notification:',message)

def open_dialog(app,finish,cancel):
    """Reuse the actual themed UI, not a second administrator-only UI."""
    from kivy.uix.modalview import ModalView
    import wa_b2b_checkout_ui as ui
    import wa_si_company_registry as registry
    modal=ModalView(size_hint=(1,1),auto_dismiss=False)
    manager=app.root
    screen=manager.current_screen
    widget=None
    finished=False
    def close():
        nonlocal finished
        if finished:return False
        finished=True
        manager.unbind(current=on_navigation)
        if widget is not None:widget.dispose()
        modal.dismiss(animation=False)
        return True
    def confirmed(buyer):
        if close():finish(buyer)
    def cancelled(*_):
        if close():cancel()
    def on_navigation(_manager,current):
        if current!=screen.name:cancelled()
    def dismissed(*_):
        # Unexpected external dismissal must not resume checkout.
        nonlocal finished
        if not finished:
            finished=True
            manager.unbind(current=on_navigation)
            if widget is not None:widget.dispose()
            cancel()
    def lookup(tax):
        result=registry.lookup(registry.DEFAULT_DB,tax)
        if result.get('status') not in ('found','ambiguous','not_found'):
            raise RuntimeError('Company registry unavailable')
        return result
    try:
        widget=ui.build_ui(getattr(app,'lang','si'),lookup,confirmed,cancelled,
                           preview=False,timeout=90,
                           background_source=getattr(screen,'bg_image_source',None),
                           font_name=getattr(app,'FONT_MAIN',None),kiosk_app=app)
        modal.add_widget(widget)
        manager.bind(current=on_navigation)
        modal.bind(on_dismiss=dismissed)
        modal.open(animation=False)
    except Exception:
        cancelled()
        raise

def install(cls,*,lifecycle,dialog=open_dialog,notice=notify):
    """Install on final runtime class after reservation wrappers.
    lifecycle must provide:
      enabled(app): True only for an explicitly commissioned target
      business_ready(app): True only if buyer-aware fiscal, retry and delivery ready
      prepare(app,items,invoice_number,issue_datetime_iso,buyer): persist snapshot
          before the existing POS path (buyer None for ordinary sales)
    The full installer must also bind payment outcomes and fiscal delivery to
    this persistent lifecycle. This bridge deliberately does not enable them.
    """
    if cls.__dict__.get('_wa_b2b_bridge_installed',False):
        raise RuntimeError('Checkout bridge already installed')
    for name in ('enabled','business_ready','prepare'):
        if not callable(getattr(lifecycle,name,None)):
            raise TypeError('Incomplete invoice lifecycle: '+name)
    original_cart=cls.start_cart_checkout
    original_payment=cls._start_payment_for_items

    def start(app,*args,**kwargs):
        if not lifecycle.enabled(app):
            return original_cart(app,*args,**kwargs)
        if busy(app) or getattr(app,'_wa_b2b_active',None) is not None:
            return
        if getattr(app.root,'current',None) not in ('item_detail','cart'):
            return original_cart(app,*args,**kwargs)
        # Preserve the existing country's and reservation's original guards.
        if (not getattr(app,'_backend_country_confirmed',False)
            or getattr(app,'_backend_confirmed_country',None)!='SI'
            or getattr(app,'machine_country_code',None)!='SI'):
            return original_cart(app,*args,**kwargs)
        try:
            before=signature(app)
        except (ValueError,TypeError,KeyError,ArithmeticError):
            before=None
        if before is None:
            return original_cart(app,*args,**kwargs)
        if not lifecycle.business_ready(app):
            # No partial customer release: the original ordinary flow stays intact.
            return original_cart(app,*args,**kwargs)
        origin=app.root.current
        token=object()
        app._wa_b2b_active=token
        def cancel():
            if getattr(app,'_wa_b2b_active',None) is token:
                app._wa_b2b_active=None
                app._reset_inactivity_timer()
        def finish(buyer):
            if getattr(app,'_wa_b2b_active',None) is not token:
                return
            app._wa_b2b_active=None
            try:
                app._reset_inactivity_timer()
                if busy(app) or app.root.current!=origin or signature(app)!=before:
                    notice(app,0)
                    return
                if not lifecycle.enabled(app) or not lifecycle.business_ready(app):
                    notice(app,1)
                    return
                if buyer is not None:
                    if is_dataclass(buyer):buyer=asdict(buyer)
                    if not isinstance(buyer,dict):raise ValueError('Invalid confirmed buyer')
                    buyer={k:buyer.get(k) for k in ('tax_number','name','address','registration_number','email')}
                # Original cart checkout is synchronous until the existing
                # _start_payment_for_items call launches its payment worker.
                # This transient handoff is never inserted into items/backend messages.
                app._wa_b2b_handoff={'buyer':buyer,'used':False}
                try:
                    original_cart(app,*args,**kwargs)
                finally:
                    app._wa_b2b_handoff=None
            except Exception:
                print('[WA B2B] Checkout continuation failed; no automatic retry')
                notice(app,1)
        try:
            app._reset_inactivity_timer()
            dialog(app,finish,cancel)
        except Exception:
            cancel()
            print('[WA B2B] Checkout dialog failed; no automatic payment')
            notice(app,1)

    def pay(app,items,invoice_number,issue_datetime_iso):
        handoff=getattr(app,'_wa_b2b_handoff',None)
        if handoff is None:
            return original_payment(app,items,invoice_number,issue_datetime_iso)
        if handoff['used']:
            print('[WA B2B] Duplicate payment entry blocked')
            return
        handoff['used']=True
        try:
            lifecycle.prepare(app,items,invoice_number,issue_datetime_iso,handoff['buyer'])
        except Exception:
            # Never initiate a business charge without its durable invoice context.
            print('[WA B2B] Invoice preparation failed; payment not initiated')
            app._block_payment_before_start(items,MESSAGES.get(getattr(app,'lang','si'),MESSAGES['si'])[1])
            return
        return original_payment(app,items,invoice_number,issue_datetime_iso)

    cls.start_cart_checkout=start
    cls._start_payment_for_items=pay
    cls._wa_b2b_bridge_installed=True

def preflight(root):
    def tree(file):
        src=(root/file).read_text(encoding='utf-8')
        compile(src,file,'exec')
        return ast.parse(src)
    panel=tree('Panel.py')
    merged=tree('Panel_backend_merged.py')
    ui=tree('wa_b2b_checkout_ui.py')
    registry=tree('wa_si_company_registry.py')
    core=tree('wa_invoice_core.py')
    def funcs(t,name):return [n for n in ast.walk(t) if isinstance(n,ast.FunctionDef) and n.name==name]
    def require(ok,message):
        if not ok:raise RuntimeError(message)
    def selfcall(node,name):
        return any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and isinstance(n.func.value,ast.Name) and n.func.value.id=='self'
                   and n.func.attr==name for n in ast.walk(node))
    require(any(selfcall(n,'start_cart_checkout') for n in funcs(panel,'checkout_from_detail')),'Direct item checkout hook changed')
    require(any(selfcall(n,'_start_payment_for_items') for n in funcs(panel,'start_cart_checkout')),'Cart payment hook changed')
    require(bool(funcs(panel,'_block_payment_before_start')),'Payment block hook missing')
    require(bool(funcs(panel,'_reset_inactivity_timer')),'Timer hook missing')
    require(any(isinstance(n,ast.ClassDef) and n.name=='PanelBackendReservationApp' for n in merged.body),'Application class missing')
    require(any(isinstance(n,ast.Assign) and ast.unparse(n.value)=='_rp_cart' and any(ast.unparse(t)=='_RP_CLASS.start_cart_checkout' for t in n.targets) for n in merged.body),'Reservation wrapper changed')
    for t,name in [(ui,'build_ui'),(registry,'lookup'),(core,'snapshot'),(core,'buyer_payload')]:
        require(bool(funcs(t,name)),'Required dependency missing: '+name)
    args=funcs(ui,'build_ui')[0].args
    require({'preview','timeout','background_source','font_name'}<={a.arg for a in args.args+args.kwonlyargs},'Themed UI signature changed')
    print('PASS: direct item and cart share the same payment entry, reservation wrapper intact, themed UI and invoice core hooks available')
    print('Read-only preflight; no production files changed.')

def self_test():
    from types import SimpleNamespace
    class Lifecycle:
        def __init__(self):self.ready=True;self.on=True;self.fail=False;self.prepared=[]
        def enabled(self,app):return self.on
        def business_ready(self,app):return self.ready
        def prepare(self,app,items,n,t,buyer):
            if self.fail:raise ValueError('Synthetic storage failure')
            self.prepared.append((n,buyer))
    class App:
        def __init__(self):
            self.root=SimpleNamespace(current='item_detail')
            self.cart_entries=[dict(panel_position=0,id=1)]
            self.items=[dict(panel_position=0,id=1,label='Test',price=27,tax_pct=0,enabled=True)]
            self._backend_country_confirmed=True
            self._backend_confirmed_country=self.machine_country_code='SI'
            self._checkout_in_progress=False
            self.calls=0;self.sales=0;self.blocks=0;self.next=100
        def cart_items(self):return self.items
        def _reset_inactivity_timer(self):pass
        def start_cart_checkout(self):
            self.calls+=1;self.next+=1
            self._start_payment_for_items(self.items,str(self.next),'2026-12-10T12:00:00')
        def _start_payment_for_items(self,items,n,t):
            assert all('buyer' not in x and 'email' not in x for x in items)
            self.sales+=1
        def _block_payment_before_start(self,items,msg):self.blocks+=1
        def checkout_from_detail(self):self.start_cart_checkout()
    lifecycle=Lifecycle();callbacks=[];messages=[]
    def dialog(app,finish,cancel):callbacks.append((finish,cancel))
    install(App,lifecycle=lifecycle,dialog=dialog,notice=lambda app,kind:messages.append(kind))
    a=App()
    a.checkout_from_detail();assert a.sales==0 and a.calls==0
    a.start_cart_checkout();assert len(callbacks)==1
    finish,cancel=callbacks[-1];finish(None);finish(None)
    assert a.sales==1 and lifecycle.prepared==[('101',None)] and a._wa_b2b_handoff is None
    a.root.current='cart';a.start_cart_checkout()
    finish,cancel=callbacks[-1];cancel();finish(None)
    assert a.sales==1
    a.start_cart_checkout();finish,cancel=callbacks[-1]
    a.items[0]['price']=30;finish(None)
    assert a.sales==1 and messages[-1]==0
    a.start_cart_checkout();finish,cancel=callbacks[-1]
    buyer=dict(tax_number='12345678',name='Test',address='Test',email='test@example.invalid')
    finish(buyer);assert a.sales==2 and lifecycle.prepared[-1][1]['email']==buyer['email']
    a.start_cart_checkout();callbacks[-1][0](None)
    assert lifecycle.prepared[-1][1] is None
    a.start_cart_checkout();lifecycle.fail=True;callbacks[-1][0](buyer)
    assert a.sales==3 and a.blocks==1 and a._wa_b2b_handoff is None
    lifecycle.fail=False;lifecycle.ready=False
    count=len(callbacks);a.start_cart_checkout()
    assert a.sales==4 and len(callbacks)==count
    lifecycle.ready=True;a._wa_rp_busy=True;a.start_cart_checkout()
    assert a.sales==4 and len(callbacks)==count
    a._wa_rp_busy=False;lifecycle.on=False;a.start_cart_checkout()
    assert a.sales==5 and len(callbacks)==count
    print('PASS: real checkout entry adapter, no POS before choice, single continuation, cancellation, changed cart rejection, buyer isolation, storage failure block, reservation busy guard, disabled bypass')
    print('Synthetic callbacks only; no kiosk hooks installed in production.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--self-test',action='store_true')
    g.add_argument('--preflight',action='store_true')
    p.add_argument('--root',type=Path,default=Path.cwd())
    a=p.parse_args()
    if a.self_test:self_test()
    else:preflight(a.root)
