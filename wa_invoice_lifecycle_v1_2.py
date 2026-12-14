#!/usr/bin/env python3
"""WA invoice lifecycle candidate v1.

Standalone adapter and synthetic tests. Does not install kiosk hooks, start
a worker, connect to FURS, print or email. Injected transports are for testing
until the final production installer commissions the complete lifecycle.
"""
import argparse
import ast
import copy
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import wa_invoice_core as core


class Lifecycle:
    def __init__(self,store,seller,*,commissioned=False,ordinary_mode='confirmation'):
        self.store=store
        self.seller=copy.deepcopy(seller)
        self.commissioned=commissioned is True
        if ordinary_mode not in ('confirmation','invoice'):
            raise ValueError('Invalid ordinary document mode')
        self.ordinary_mode=ordinary_mode

    def enabled(self,app):
        # This candidate alone cannot commission a live application.
        return False

    def business_ready(self,app):
        return False

    def key(self,n):
        n=str(n)
        if not n.isascii() or not n.isdecimal() or not 1<=len(n)<=20 or int(n)<=0:
            raise ValueError('Invalid invoice number')
        s=self.seller
        return '/'.join((s['tax_number'],s['business_premise_id'],s['electronic_device_id'],n))

    def prepare(self,app,items,n,stamp,buyer):
        if not self.commissioned:
            raise RuntimeError('Invoice lifecycle not commissioned')
        d=core.snapshot(seller=self.seller,invoice_number=n,issue_datetime_iso=stamp,
                        items=items,buyer=buyer,mode='invoice' if buyer else self.ordinary_mode)
        if not self.store.prepare(d):
            raise RuntimeError('Existing invoice must be reconciled, not charged again')
        return d['key']

    def row(self,n,stamp=None):
        d=self.store.get(self.key(n))
        if stamp is not None and d['data']['issue_datetime_iso']!=stamp:
            raise ValueError('Invoice timestamp mismatch')
        return d

    def before_pos(self,n,stamp):
        self.row(n,stamp)
        # Repeated entry is not permission for another charge.
        if not self.store.payment(self.key(n),'started'):
            raise RuntimeError('Payment attempt already started')

    def blocked(self,n,stamp):
        self.row(n,stamp)
        return self.store.payment(self.key(n),'aborted')

    def result(self,n,stamp,total,result):
        row=self.row(n,stamp)
        if core.money(total)!=row['data']['total_cents']:
            raise ValueError('POS total does not match original invoice')
        outcome=(result or {}).get('outcome')
        # Only an explicitly committed result marks a purchase paid.
        # Unknown or unclassified outcomes need operator reconciliation.
        if outcome=='committed':
            state='paid'
        elif outcome in ('declined','cancelled','canceled'):
            state='declined'
        elif (
            outcome == 'authorization_failed'
            and type(result.get('requested_minor')) is int
            and result['requested_minor'] == row['data']['total_cents']
            and type(result.get('delivered_minor')) is int
            and result['delivered_minor'] == 0
            and 'approval' in result and result['approval'] is None
            and result.get('receipts') == []
            and str(result.get('error', '')).strip()
                in ('ta_terminal_transaction failed, rc=53',
                    'ta_terminal_transaction failed, rc=54')
        ):
            # Observed TIM cardholder stop or timeout during authorization.
            # No approval, dispense callback or commit was reached.
            # Other authorization failures remain ambiguous.
            state='declined'
        else:
            state='unknown'
        self.store.payment(self.key(n),state)
        return state

    def payment_exception(self,n,stamp):
        self.row(n,stamp)
        return self.store.payment(self.key(n),'unknown')

    def recoverable(self):
        # No retry or restart may replay a POS request.
        with self.store.tx() as c:
            return [dict(r) for r in c.execute(
                "SELECT key,payment,print_state,email_state FROM invoices "
                "WHERE payment IN ('prepared','started','unknown') "
                "OR print_state IN ('sending','unknown') "
                "OR email_state IN ('sending','unknown') ORDER BY rowid")]

    def pending_fiscal(self):
        with self.store.tx() as c:
            return [r['key'] for r in c.execute(
                "SELECT key FROM invoices WHERE payment='paid' AND eor IS NULL ORDER BY rowid")]

    @contextmanager
    def fiscal_lock(self):
        # A single owner serializes fiscal attempts across threads/processes.
        path=self.store.path.parent/('fiscal-'+self.store.path.name+'.lock')
        fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            st=os.fstat(fd)
            if st.st_uid!=os.getuid() or st.st_mode & 0o077:
                raise PermissionError('Unsafe fiscal lock')
            fcntl.flock(fd,fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def fiscal_attempt(self,key,build,submit):
        """Use ONE authoritative queue; never run alongside legacy resend for
        managed records. build receives the immutable sale. submit receives
        the buyer-aware payload before signing and returns (accepted, marks).
        The commissioned transport must validate the FURS response.
        """
        with self.fiscal_lock():
            row=self.store.get(key)
            if row['payment']!='paid':
                raise ValueError('No confirmed payment')
            if row['eor']:
                return {'status':'confirmed','zoi':row['zoi'],'eor':row['eor']}
            original=build(copy.deepcopy(row['data']))
            payload=core.buyer_payload(original,row)
            # Do not log payload or buyer data.
            try:
                accepted,info=submit(payload)
            except Exception:
                return {'status':'pending'}
            if accepted is not True:
                return {'status':'pending'}
            # Store only validated identifiers; never send raw buyer context
            # or arbitrary FURS response bodies to the WA Connect backend.
            try:
                zoi=str(info['zoi']).lower()
                eor=str(info['eor']).lower()
                if zoi!=str(payload['InvoiceRequest']['Invoice']['ProtectedID']).lower():
                    raise ValueError('ZOI mismatch')
                if str(UUID(eor))!=eor:
                    raise ValueError('Invalid EOR')
                self.store.confirm(key,zoi,eor)
            except (ValueError,TypeError,KeyError,AttributeError):
                return {'status':'pending'}
            return {'status':'confirmed','zoi':zoi,'eor':eor}

    def document(self,key):
        return core.document_data(self.store.get(key))

    def deliver(self,key,channel,transport):
        """transport(doc,recipient) returns sent or not_sent (proven failure
        before the side effect). All other outcomes are held for reconciliation.
        Caller must supply the actual validated printer/PDF/email transport.
        This candidate's self-test uses recording functions only.
        """
        row=self.store.get(key)
        doc=core.document_data(row)
        recipient=(row['data'].get('buyer') or {}).get('email') if channel=='email' else None
        if channel=='email' and not recipient:
            return 'not_requested'
        if channel=='print' and not row['data'].get('buyer'):
            return 'manual_only'
        if not self.store.claim_delivery(key,channel):
            return self.store.get(key)[channel+'_state']
        try:
            outcome=transport(doc,recipient)
        except Exception:
            outcome='unknown'
        status={'sent':'sent','not_sent':'pending'}.get(outcome,'unknown')
        self.store.finish_delivery(key,channel,status)
        return status


def preflight(root):
    root=Path(root)
    core.preflight(root)
    targets={
        'Panel.py':{'_block_payment_before_start','_start_payment_for_items','_handle_payment_result','_handle_payment_failure'},
        'Panel_backend_merged.py':{'_worker_send','_country_process_transaction','_worker_send_with_auto_receipt','_build_last_receipt_data','_worker_print_last_receipt'},
        'Fiscalisation.py':{'send_one_invoice','resend_failed_invoices','append_failed_invoice','append_invoice_log','build_invoice_payload','process_transaction'},
        'receipt_printer.py':{'build_receipt_si','print_receipt','build_receipt_escpos'},
    }
    for file,names in targets.items():
        src=(root/file).read_text(encoding='utf-8')
        tree=ast.parse(src)
        found={n.name for n in ast.walk(tree) if isinstance(n,ast.FunctionDef)}
        if names-found:raise RuntimeError(file+': missing '+', '.join(sorted(names-found)))
        print('PASS:',file,'lifecycle integration points')
    print('Read-only checks; no runtime installation.')

def self_test():
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    seller=dict(tax_number='12345678',business_premise_id='TEST',electronic_device_id='0001',
                name='Test seller',address='Test 1',premise_name='Test kiosk',
                premise_address='Test 2',vat_registered=False)
    buyer=dict(tax_number='87654321',name='Test buyer',address='Test 3',email='test@example.invalid')
    items=[dict(id=1,panel_position=0,label='Šopek',price=27,tax_pct=0)]
    stamp='2026-12-10T12:00:00'
    eor='00000000-0000-4000-8000-000000000001'
    zoi='a'*32
    def build(d):
        return {'InvoiceRequest':{'Invoice':{'TaxNumber':12345678,
            'InvoiceIdentifier':{'BusinessPremiseID':'TEST','ElectronicDeviceID':'0001','InvoiceNumber':d['invoice_number']},
            'IssueDateTime':stamp,'InvoiceAmount':27,'PaymentAmount':27,
            'TaxesPerSeller':[{'ExemptVATTaxableAmount':27}],'ProtectedID':zoi}}}
    def rejects(fn):
        try:fn()
        except (ValueError,RuntimeError,KeyError):return
        raise AssertionError('Expected rejection')
    with TemporaryDirectory() as temp:
        path=Path(temp)/'test.sqlite3'
        l=Lifecycle(core.Store(path),seller,commissioned=True)
        assert not l.enabled(None) and not l.business_ready(None)
        a=l.prepare(None,items,'101',stamp,buyer)
        b=l.prepare(None,items,'102',stamp,None)
        c=l.prepare(None,items,'103',stamp,buyer)
        d=l.prepare(None,items,'104',stamp,buyer)
        e=l.prepare(None,items,'105',stamp,buyer)
        rejects(lambda:l.prepare(None,items,'101',stamp,buyer))
        l.blocked(c.split('/')[-1],stamp)
        l.before_pos('104',stamp);l.payment_exception('104',stamp)
        l.before_pos('105',stamp);assert l.result('105',stamp,27,{'outcome':'declined'})=='declined'
        l.before_pos('101',stamp);rejects(lambda:l.before_pos('101',stamp))
        rejects(lambda:l.result('101',stamp,28,{'outcome':'committed'}))
        rejects(lambda:l.fiscal_attempt(a,build,lambda p:(_ for _ in ()).throw(AssertionError())))
        assert l.result('101',stamp,27,{'outcome':'committed'})=='paid'
        l.before_pos('102',stamp);l.result('102',stamp,27,{'outcome':'committed'})
        calls=[]
        def unavailable(payload):
            calls.append(copy.deepcopy(payload))
            return False,{}
        assert l.fiscal_attempt(a,build,unavailable)=={'status':'pending'}
        # Restart; the buyer must be retrieved from the original durable record.
        l=Lifecycle(core.Store(path),seller,commissioned=True)
        assert set(l.pending_fiscal())=={a,b}
        def accepted(payload):
            calls.append(copy.deepcopy(payload))
            return True,{'zoi':zoi,'eor':eor}
        assert l.fiscal_attempt(a,build,accepted)['status']=='confirmed'
        assert calls[0]==calls[1]
        assert calls[1]['InvoiceRequest']['Invoice']['CustomerVATNumber']==buyer['tax_number']
        assert buyer['email'] not in core.json_text(calls[1])
        assert l.fiscal_attempt(a,build,accepted)['status']=='confirmed' and len(calls)==2
        assert l.fiscal_attempt(b,build,accepted)['status']=='confirmed'
        assert 'CustomerVATNumber' not in calls[-1]['InvoiceRequest']['Invoice']
        assert not l.pending_fiscal()
        deliveries=[]
        def print_test(doc,recipient):
            assert recipient is None
            deliveries.append(('print',doc))
            return 'sent'
        def mail_test(doc,recipient):
            assert recipient==buyer['email']
            assert core.pdf_bytes(doc).startswith(b'%PDF-')
            deliveries.append(('email',doc))
            return 'sent'
        assert l.deliver(a,'print',print_test)=='sent'
        assert l.deliver(a,'print',print_test)=='sent'
        assert l.deliver(a,'email',lambda doc,recipient:'not_sent')=='pending'
        assert l.deliver(a,'email',mail_test)=='sent'
        assert l.deliver(a,'email',mail_test)=='sent'
        assert len(deliveries)==2 and deliveries[0][1]==deliveries[1][1]
        assert l.deliver(b,'print',print_test)=='manual_only'
        assert l.deliver(b,'email',mail_test)=='not_requested'
        assert any(x['key']==d and x['payment']=='unknown' for x in l.recoverable())
        assert l.store.get(c)['payment']=='aborted'
        assert l.store.get(e)['payment']=='declined'
        # Exact response captured from Tropicarium TIM API on cardholder timeout.
        timeout_response=dict(outcome='authorization_failed',requested_minor=2700,
                              delivered_minor=0,approval=None,receipts=[],
                              error='ta_terminal_transaction failed, rc=54')
        cases=[
            (timeout_response,'declined'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=53'),'declined'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=530'),'unknown'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=53',delivered_minor=1),'unknown'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=53',approval={'test':True}),'unknown'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=60'),'unknown'),
            (dict(timeout_response,error='ta_terminal_transaction failed, rc=540'),'unknown'),
            (dict(timeout_response,requested_minor=2600),'unknown'),
            (dict(timeout_response,delivered_minor=1),'unknown'),
            (dict(timeout_response,approval={'test':True}),'unknown'),
            (dict(timeout_response,receipts=['test']),'unknown'),
            ({k:v for k,v in timeout_response.items() if k!='approval'},'unknown'),
            (dict(timeout_response,outcome='partial_commit'),'unknown'),
            (dict(timeout_response,outcome='dispense_error_rollback_failed'),'unknown'),
        ]
        for n,(response,expected) in enumerate(cases,201):
            n=str(n)
            key=l.prepare(None,items,n,stamp,buyer)
            l.before_pos(n,stamp)
            assert l.result(n,stamp,27,response)==expected
            assert l.store.get(key)['payment']==expected
            assert key not in l.pending_fiscal()
            assert any(r['key']==key and r['payment']=='unknown'
                       for r in l.recoverable()) == (expected=='unknown')
        print('PASS: observed TIM rc=53 stop and rc=54 timeout do not lock checkout; ambiguous outcomes remain unknown')
    print('PASS: durable payment transitions, duplicate charge prevention, unpaid fiscal block, restart-safe buyer retry, confirmed fiscal reuse, B2C isolation, matching print/PDF data, duplicate delivery protection, unknown-payment reconciliation')
    print('Synthetic transports only; no live payment, FURS, printing or email.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--self-test',action='store_true')
    g.add_argument('--preflight',action='store_true')
    p.add_argument('--root',type=Path,default=Path.cwd())
    a=p.parse_args()
    if a.self_test:self_test()
    else:preflight(a.root)
