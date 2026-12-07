#!/usr/bin/env python3
"""Replace the V1-V5.1 reservation add-on with the simple, non-blocking flow."""
import argparse
import ast
import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

START = '# WA_TROPICARIUM_RESERVATION_PAYMENT_V1'
END = '# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1'
MARKER = '# WA_TROPICARIUM_RESERVATION_SIMPLE_V6'

SAVE = '''
def _rp_save(record, first=False):
    # Audit only. No pending journal or inventory quarantine is a checkout gate.
    with _RP_LOCK:
        tmp = None
        try:
            path = _RP_PATH.with_name('wa_reservation_audit_' + record['request_id'] + '.json')
            fd, tmp = _rp_tempfile.mkstemp(prefix='.wa_reservation_audit_', dir=str(path.parent))
            with _rp_os.fdopen(fd, 'w', encoding='utf-8') as fp:
                _rp_json.dump(record, fp, ensure_ascii=False, allow_nan=False)
                fp.flush()
                _rp_os.fsync(fp.fileno())
            _rp_os.replace(tmp, path)
        except Exception as exc:
            _rp_log('V6 audit warning: ' + type(exc).__name__)
        finally:
            if tmp and _rp_os.path.exists(tmp):
                _rp_os.unlink(tmp)
'''

ARCHIVE = '''
def _rp_archive(record, phase):
    _rp_update(record, phase=phase, claim_token=None)
'''

STOP = '''
def _rp_stop(self, record, reason):
    _rp_archive(record, 'attempt_ended')
    _rp_update(record, review_reason=str(reason))
    _rp_log('V6 attempt ended: ' + str(reason) + '; no persistent checkout block')
    try:
        item = record.get('item') or {}
        self.backend_post_event_async('reservation_attempt_warning', severity='warning',
            payload={'error':str(reason), 'panel_position':item.get('panel_position'),
                     'item_id':item.get('id'), 'invoice_number':record.get('invoice')})
    except Exception:
        pass
    _rp_ui_done(self, _rp_message(self,'preflight'))
'''

RELEASE = '''
def _rp_release(self, record, reason, message):
    # Only called before actuation, for known no-payment outcomes.
    def worker():
        released = False
        try:
            result = self.reservation_client.release(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, released_by='panel', release_reason=reason)
            released = isinstance(result,dict) and result.get('released') is True
        except Exception as exc:
            _rp_log('V6 release warning: ' + type(exc).__name__)
        _rp_update(record, release_confirmed=released)
        _rp_archive(record, 'released_no_payment' if released else 'release_unconfirmed')
        _rp_log('V6 release confirmed=%s; no persistent checkout block' % released)
        def done(dt):
            try:
                if released:
                    self._set_local_reservation_status(record['code'],'active')
            finally:
                _rp_ui_done(self,message if released else _rp_message(self,'preflight'))
        Clock.schedule_once(done,0)
    _rp_threading.Thread(target=worker,daemon=True,name='reservation-release').start()
'''

E2 = '''
def _rp_e2_deliver(record):
    # Firmware already persists sold state before acknowledging the operation.
    # Do not require a second state readback or repeat the purchase command.
    iid = record['item']['id']
    rid = record['request_id']
    reply = _rp_e2_exchange({'type':'remote_purchase','items':[iid],'request_id':rid})
    rows = reply.get('results') or []
    if (reply.get('type') != 'remote_purchase_ack' or reply.get('request_id') != rid
            or reply.get('ok') is not True or len(rows) != 1
            or rows[0].get('id') != iid or rows[0].get('local_id') != iid
            or rows[0].get('ok') is not True or rows[0].get('duplicate') is not False):
        raise RuntimeError('E2 purchase ACK rejected')
    _rp_log('V6 E2 purchase acknowledged item=%s' % iid)
'''

SYNC = '''
def _rp_v6_sync(self, record):
    item = record['item']
    pos, iid = item['panel_position'], item['id']
    current = self._get_panel_item(pos,iid)
    if current is not None:
        current['enabled'] = False
        current['status'] = 'unavailable'
        if pos == 0:
            base.save_items_state(self.items)
        else:
            base.save_remote_panels_state(self.remote_panels)
    # E2 has its own registered backend; use the existing side-panel sync.
    if pos == 0:
        self.backend_sync_items_async()
    else:
        self._remote_panel_backend_update_async(pos)
    for name in ('refresh_selection_grid','refresh_check_price_grid','refresh_admin_grid','refresh_cart_screen'):
        try:
            getattr(self,name)()
        except Exception:
            pass


def _rp_confirm(self, record):
    def worker():
        confirmed = False
        try:
            result = self.reservation_client.confirm(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, redeemed_by='panel')
            confirmed = isinstance(result,dict) and result.get('confirmed') is True
        except Exception as exc:
            _rp_log('V6 collection confirmation warning: ' + type(exc).__name__)
        Clock.schedule_once(lambda dt: done(confirmed),0)

    def done(confirmed):
        _rp_update(record,confirmed=confirmed)
        try:
            if confirmed:
                self._set_local_reservation_status(record['code'],'redeemed')
        except Exception:
            _rp_log('V6 local reservation status warning')
        try:
            _rp_v6_sync(self,record)
        except Exception as exc:
            _rp_log('V6 inventory sync warning: ' + type(exc).__name__)
        if not confirmed:
            _rp_log('V6 delivery acknowledged; backend confirmation unconfirmed')
            try:
                self.backend_post_event_async('reservation_confirm_failed',severity='warning',
                    payload={'error':'delivery acknowledged; backend confirm not received',
                             'panel_position':record['item']['panel_position'],
                             'item_id':record['item']['id'],'invoice_number':record.get('invoice')})
            except Exception:
                pass
        try:
            _rp_finish_if_ready(self,record)
        except Exception as exc:
            _rp_log('V6 completion UI warning: ' + type(exc).__name__)
            _rp_ui_done(self)
    _rp_threading.Thread(target=worker,daemon=True,name='reservation-confirm').start()
'''

DELIVER = '''
def _rp_deliver(self, record, deadline, expected_screen):
    item = record['item']
    pos, iid = item['panel_position'], item['id']
    if _rp_time.monotonic() >= deadline or self.root.current != expected_screen:
        _rp_stop(self,record,'collection_session_ended')
        return
    _rp_update(record,phase='delivery_attempted')
    def opened(ok):
        if not ok:
            # Unknown or failed hardware outcome: never automatically replay.
            _rp_stop(self,record,'door_operation_not_acknowledged')
            return
        _rp_update(record,delivery_ok=True,phase='delivery_acknowledged')
        try:
            _rp_v6_sync(self,record)
        except Exception as exc:
            _rp_log('V6 inventory sync warning: ' + type(exc).__name__)
        if record['payment'] == 'paid':
            try:
                self.backend_post_event_async('purchase_completed',payload={
                    'invoice_number':record['invoice'],'issue_datetime_iso':record['issued'],
                    'total':item['price'],'items':[dict(item)]})
            except Exception:
                _rp_log('V6 purchase event warning')
        _rp_confirm(self,record)
    if pos == 0:
        try:
            self.open_doors_sequential([iid],pulse_ms=base.DOOR_PULSE_MS,
                gap_ms=base.DOOR_GAP_MS,
                on_complete=lambda rows: opened(any(r.get('id') == iid and r.get('ok') is True for r in rows or [])))
        except Exception as exc:
            _rp_log('V6 local door warning: ' + type(exc).__name__)
            _rp_stop(self,record,'local_delivery_exception')
    else:
        def worker():
            try:
                _rp_e2_deliver(record)
                ok = True
            except Exception as exc:
                _rp_log('V6 E2 delivery warning: ' + type(exc).__name__)
                ok = False
            Clock.schedule_once(lambda dt: opened(ok),0)
        _rp_threading.Thread(target=worker,daemon=True,name='reservation-e2').start()
'''

def once(src,a,b):
    if src.count(a)!=1:
        raise ValueError('Source anchor mismatch: ' + a[:90])
    return src.replace(a,b,1)

def original(root):
    p=root/'install_tropicarium_reservation_payment.py'
    tree=ast.parse(p.read_text(encoding='utf-8'))
    nodes=[n for n in tree.body if isinstance(n,ast.Assign)
           and any(isinstance(t,ast.Name) and t.id=='PATCH' for t in n.targets)]
    if len(nodes)!=1:
        raise ValueError('Original reservation installer required.')
    src=ast.literal_eval(nodes[0].value)
    if not isinstance(src,str) or START not in src or END not in src:
        raise ValueError('Unexpected original installer.')
    return src

def make_patch(src):
    tree=ast.parse(src)
    def get(name):
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name]
        if len(nodes)!=1:
            raise ValueError('Expected function: '+name)
        return ast.get_source_segment(src,nodes[0])
    out=src
    for name,repl in (('_rp_save',SAVE),('_rp_archive',ARCHIVE),('_rp_stop',STOP),
                      ('_rp_release',RELEASE),('_rp_e2_deliver',E2),('_rp_confirm',SYNC),
                      ('_rp_deliver',DELIVER)):
        out=once(out,get(name),repl.strip())
    # No extra inventory confirmation or fiscal wait in the customer UI.
    finish=get('_rp_finish_if_ready')
    a=finish.index("    _rp_archive(record, 'completed')")
    finish2="def _rp_finish_if_ready(self, record):\n    if record.get('delivery_ok') is not True:\n        return\n    _rp_archive(record, 'completed' if record.get('confirmed') else 'delivered_confirmation_unconfirmed')\n"+finish[a+len("    _rp_archive(record, 'completed')\n"):]
    finish2=once(finish2,"    _rp_log('COMPLETED panel=%s item=%s invoice=%s' % (pos, iid, record['invoice']))",
                 "    _rp_log('V6 DELIVERED panel=%s item=%s invoice=%s confirmed=%s' % (pos,iid,record['invoice'],record.get('confirmed')))")
    out=once(out,finish,finish2)
    fiscal=get('_rp_start_fiscal')
    fiscal2=once(fiscal,"            _rp_finish_if_ready(self, record)",
                  "            _rp_log('V6 fiscal result invoice=%s status=%s' % (invoice,status))")
    out=once(out,fiscal,fiscal2)
    collect=get('_rp_collect')
    collect2=once(collect,"    if _RP_PATH.exists():\n        screen.ids.reservation_status.text = _rp_message(self, 'blocked')\n        return\n","")
    collect2=once(collect2,"    if not _rp_target():\n        return _RP_OLD_COLLECT(self)",
                  "    if not _rp_target():\n        _rp_log('V6 target mismatch; reservation unavailable')\n        return")
    out=once(out,collect,collect2)
    ready=get('_rp_ready')
    ready2=once(ready,"(getattr(self, '_wa_rp_busy', False) or _RP_PATH.exists())",
                "getattr(self, '_wa_rp_busy', False)")
    out=once(out,ready,ready2)
    claimed=get('_rp_claimed')
    c=once(claimed,"    if not _rp_target():\n        return _RP_OLD_CLAIMED(self, code, claim_token, reservation)",
           "    if not _rp_target():\n        _rp_log('V6 target mismatch; reservation unavailable')\n        return")
    c=once(c,"if not getattr(self, '_wa_rp_busy', False) or _RP_PATH.exists():",
           "if not getattr(self, '_wa_rp_busy', False):")
    c=once(c,"        if not raw or raw.get('enabled') is not True:",
           "        if not raw:")
    # Backend claim is authoritative for prepaid reservations. For paid
    # reservations retain ordinary hardware readiness, price and POS checks.
    c=once(c,"        ready, error = _RP_OLD_READY(self, [item])\n        if not ready:\n            raise ValueError('existing relay readiness check rejected')",
           "        if record['payment'] != 'prepaid':\n            ready, error = _RP_OLD_READY(self, [item])\n            if not ready:\n                raise ValueError('existing relay readiness check rejected')")
    c=once(c,"if _rp_time.monotonic() + 20 >= deadline:","if _rp_time.monotonic() >= deadline:")
    c=once(c,"_rp_time.monotonic() + 180 >= deadline","_rp_time.monotonic() >= deadline")
    c=once(c,"        _rp_log('Preflight refused: ' + type(exc).__name__)",
           "        _rp_log('V6 preflight refused: ' + type(exc).__name__ + ': ' + str(exc))")
    # Keep basic single-flight behavior, normal payment outcome validation and
    # no automatic replay. Catch unexpected UI/start errors so the current
    # session cannot leave the kiosk stuck in a busy state.
    out=once(out,claimed,c)
    out=once(out,"_RP_CLASS._reservation_collect_claimed = _rp_claimed",
        """def _rp_v6_claimed_safe(self, code, claim_token, reservation):
    try:
        return _rp_claimed(self,code,claim_token,reservation)
    except Exception as exc:
        _rp_log('V6 claim callback warning: ' + type(exc).__name__)
        _rp_ui_done(self,_rp_message(self,'preflight'))

_RP_CLASS._reservation_collect_claimed = _rp_v6_claimed_safe""")
    out=once(out,"_rp_log('V1 installed; Tropicarium-only; PLA/WOLT prepaid; others payment required')",
             MARKER+"\n_rp_log('V6 simple reservations installed; no persistent checkout or compartment blocks')")
    # Replace the V1 path variable with an audit-directory anchor, avoiding
    # even a dependency on the historic global pending filename.
    out=once(out,"with_name('wa_reservation_pending.json')","with_name('wa_reservation_audit.json')")
    compile(out,'<simple-v6>','exec')
    return out

def prepare(root):
    p=root/'Panel_backend_merged.py'
    src=p.read_text(encoding='utf-8')
    if MARKER in src:
        raise ValueError('Already V6; use --status.')
    if src.count(START+'\n')!=1 or src.count(END)!=1:
        raise ValueError('Expected one installed reservation patch block.')
    if 'WA_TROPICARIUM_RESERVATION_V5' not in src:
        raise ValueError('Expected V5 or V5.1.')
    start=src.index(START+'\n')
    end=src.index(END,start)+len(END)
    required={'_remote_panel_backend_update_async','_set_local_reservation_status',
              '_show_reservation_success_screen','_worker_send','backend_sync_items_async'}
    names={n.name for n in ast.walk(ast.parse(src[:start]+src[end:])) if isinstance(n,ast.FunctionDef)}
    if not required<=names:
        raise ValueError('Missing pre-existing functions: '+', '.join(sorted(required-names)))
    patch=make_patch(original(root))
    updated=src[:start]+patch.strip('\n')+src[end:]
    compile(updated,str(p),'exec')
    return p,updated,patch

def selftest(patch):
    import types
    import threading
    tree=ast.parse(patch)
    functions={'_rp_prepaid','_rp_payment_outcome','_rp_ready','_rp_e2_deliver','_rp_save','_rp_update','_rp_archive'}
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in functions]
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/'wa_reservation_pending.json'
        path.write_text('{"phase":"operator_review"}')
        env={'_RP_PATH':path,'_RP_LOCK':threading.RLock(),'_rp_os':os,'_rp_json':json,
             '_rp_tempfile':tempfile,'_rp_log':lambda x:None,'_rp_target':lambda:True,
             '_RP_OLD_READY':lambda self,items:(True,''),'_rp_message':lambda self,key:key}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'<selftest>','exec'),env)
        prepaid=env['_rp_prepaid']
        assert prepaid({'reserved_for':'PLA'}) and prepaid({'reserved_for':'wolt'})
        assert not prepaid({'reserved_for':'other'}) and not prepaid({'code':'PLA'})
        outcome=env['_rp_payment_outcome']
        assert outcome({'outcome':'committed','requested_minor':100,'delivered_minor':100},100)=='paid'
        assert outcome({'outcome':'authorization_failed','requested_minor':100,'delivered_minor':0},100)=='not_paid'
        assert outcome({'outcome':'committed','requested_minor':100,'delivered_minor':50},100)=='uncertain'
        assert env['_rp_ready'](types.SimpleNamespace(_wa_rp_busy=False),[{'id':1}])[0]
        assert not env['_rp_ready'](types.SimpleNamespace(_wa_rp_busy=True),[{'id':1}])[0]
        calls=[]
        def exchange(payload):
            calls.append(payload)
            return {'type':'remote_purchase_ack','request_id':payload['request_id'],'ok':True,
                    'results':[{'id':1,'local_id':1,'ok':True,'duplicate':False}]}
        env['_rp_e2_exchange']=exchange
        r={'request_id':'test','item':{'id':1},'claim_token':'dummy'}
        env['_rp_e2_deliver'](r)
        assert len(calls)==1 and calls[0]['items']==[1]
        env['_rp_save'](r,first=True)
        env['_rp_archive'](r,'completed')
        assert json.loads(path.read_text())=={'phase':'operator_review'}
        assert json.loads((path.parent/'wa_reservation_audit_test.json').read_text())['phase']=='completed'
    for name in ('_rp_collect','_rp_claimed','_rp_ready'):
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
        assert '_RP_PATH.exists()' not in ast.get_source_segment(patch,node)
    print('PASS: prepaid/payment outcomes, ordinary checkout independent of old pending file, single E2 ACK and independent audit')

def legacy(root):
    paths=[]
    p=root/'wa_reservation_pending.json'
    if p.exists():
        paths.append(p)
    paths.extend(sorted(root.glob('wa_reservation_quarantine_*.json')))
    return paths

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes=parser.add_mutually_exclusive_group(required=True)
    for flag in ('check','apply','status'):
        modes.add_argument('--'+flag,action='store_true')
    args=parser.parse_args()
    root=Path(args.root)
    if args.status:
        print('Simple V6 installed:',MARKER in (root/'Panel_backend_merged.py').read_text(encoding='utf-8'))
        print('Legacy pending/quarantine files (not checkout gates in V6):',len(legacy(root)))
        print('Preserved legacy reviews:',len(list(root.glob('wa_reservation_legacy_review_*.json'))))
        return
    p,updated,patch=prepare(root)
    selftest(patch)
    old=legacy(root)
    print('Legacy pending/quarantine records to preserve as review history:',len(old))
    if args.check:
        print('PASS: full source compiled; no files modified.')
        return
    backup=p.with_name(p.name+'.bak_reservation_simple_v6_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p,backup)
    fd,tmp=tempfile.mkstemp(prefix='.reservation_simple_v6_',dir=str(p.parent))
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as fp:
            fp.write(updated)
            fp.flush()
            os.fsync(fp.fileno())
        shutil.copymode(p,tmp)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    # Run --apply only with kiosk stopped. Preserve old records without
    # declaring them reconciled, without replay or stock mutation.
    for q in old:
        dest=root/('wa_reservation_legacy_review_'+uuid.uuid4().hex+'.json')
        try:
            os.rename(q,dest)
            print('Preserved legacy review:',dest.name)
        except OSError as exc:
            print('Legacy archive warning:',type(exc).__name__,'; V6 ignores old gate file.')
    print('SUCCESS: simple V6 installed. Backup:',backup)
    print('No inventory, payment, fiscal or door requests made by installer.')

if __name__=='__main__':
    main()
