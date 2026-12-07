#!/usr/bin/env python3
"""V5.1: isolate confirmed collections with unresolved stock sync, not the machine."""
import argparse
import ast
import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime

MARK = '# WA_TROPICARIUM_RESERVATION_V5_1'
PATCH = '''
# WA_TROPICARIUM_RESERVATION_V5_1
def _rp_v51_slot(record):
    item = record.get('item') or {}
    pos, iid = item.get('panel_position'), item.get('id')
    if type(pos) is not int or type(iid) is not int:
        return None
    if (pos == 0 and 1 <= iid <= 10) or (pos == 2 and 1 <= iid <= 9):
        return pos, iid
    return None


def _rp_v51_eligible(record):
    return (_rp_v51_slot(record) is not None
            and record.get('phase') == 'operator_review'
            and record.get('review_reason') == 'sold_inventory_sync_unconfirmed'
            and record.get('delivery_ok') is True
            and record.get('confirmed') is True
            and (record.get('payment') == 'prepaid'
                 or (record.get('payment') == 'paid' and record.get('fiscal_status') == 'ok')))


def _rp_v51_path(pos, iid):
    return _RP_PATH.with_name('wa_reservation_quarantine_%d_%d.json' % (pos, iid))


def _rp_v51_blocked(pos, iid):
    return _rp_v51_path(int(pos), int(iid)).exists()


def _rp_v51_isolate(record):
    # Atomic rename retains the only authoritative journal; the quarantine
    # already guards this slot before the global pending path disappears.
    with _RP_LOCK:
        if not _rp_v51_eligible(record) or not _RP_PATH.exists():
            return False
        actual = _rp_json.loads(_RP_PATH.read_text(encoding='utf-8'))
        if actual != record:
            return False
        pos, iid = _rp_v51_slot(record)
        dest = _rp_v51_path(pos, iid)
        if dest.exists():
            return False
        _rp_os.rename(_RP_PATH, dest)
        fd = _rp_os.open(str(dest.parent), _rp_os.O_RDONLY)
        try:
            _rp_os.fsync(fd)
        finally:
            _rp_os.close(fd)
    _rp_log('V5.1 ISOLATED panel=%s item=%s; other compartments enabled' % (pos,iid))
    return True


def _rp_v51_notify(self, record):
    try:
        pos, iid = _rp_v51_slot(record)
        self.backend_post_event_async('reservation_inventory_quarantined', severity='warning',
            payload={'error':'confirmed collection; inventory reconciliation pending',
                     'panel_position':pos,'item_id':iid,'invoice_number':record.get('invoice')})
    except Exception:
        _rp_log('V5.1 quarantine event notification failed')


def _rp_v51_warn(self, message):
    # Suppress identical periodic warnings for one minute.
    now = _rp_time.monotonic()
    last = getattr(self,'_rp_v51_warnings',{})
    if now-last.get(message, -1000) >= 60:
        _rp_log(message)
        last[message] = now
        self._rp_v51_warnings = last


_RP_V51_OLD_READY = _RP_CLASS._check_items_ready_for_payment
_RP_V51_OLD_TICK = _rp_v5_recovery_tick
_RP_V51_OLD_STOP = _rp_stop
_RP_V51_OLD_RESERVED = _RP_CLASS._is_item_reserved


def _rp_v51_ready(self, items):
    if _rp_target():
        try:
            for item in items:
                pos = int(item.get('panel_position', base.PANEL_POSITION))
                iid = int(item['id'])
                if _rp_v51_blocked(pos, iid):
                    _rp_log('V5.1 isolated item refused panel=%s item=%s' % (pos,iid))
                    return False, _rp_message(self,'preflight')
        except Exception:
            return False, _rp_message(self,'preflight')
    return _RP_V51_OLD_READY(self, items)


def _rp_v51_reserved(self, pos, iid):
    # Customer-facing availability only; do not change the stored stock or
    # fabricate a reservation code. Admin may inspect/restock normally.
    if _rp_target():
        try:
            if _rp_v51_blocked(pos, iid):
                return True
        except (ValueError,TypeError):
            pass
    return _RP_V51_OLD_RESERVED(self,pos,iid)


def _rp_v51_refresh(self):
    for name in ('refresh_selection_grid','refresh_check_price_grid','refresh_admin_grid','refresh_cart_screen'):
        try:
            getattr(self,name)()
        except Exception:
            _rp_log('V5.1 refresh warning: '+name)


def _rp_stop(self, record, reason):
    # Live customer completion with only post-delivery stock verification
    # outstanding: isolate that slot and finish the UI. Never do this for
    # unconfirmed delivery, uncertain payment, failed redemption or fiscal.
    if (reason == 'sold_inventory_sync_unconfirmed'
            and record.get('delivery_ok') is True and record.get('confirmed') is True
            and (record.get('payment') == 'prepaid'
                 or (record.get('payment') == 'paid' and record.get('fiscal_status') == 'ok'))):
        try:
            _rp_update(record, phase='operator_review', review_reason=reason)
            if _rp_v51_isolate(record):
                _rp_v51_notify(self,record)
                try:
                    if self.root.current in ('reservation','purchase_confirm'):
                        _rp_v51_finish_ui(self,record)
                    else:
                        _rp_ui_done(self)
                    _rp_v51_refresh(self)
                except Exception:
                    _rp_log('V5.1 isolated collection UI warning')
                    _rp_ui_done(self)
                return
        except Exception as exc:
            _rp_log('V5.1 isolation deferred: '+type(exc).__name__)
            # Do not recreate the global pending record after a successful
            # atomic rename followed by an unrelated UI/logging error.
            if not _RP_PATH.exists() and _rp_v51_slot(record) is not None and _rp_v51_blocked(*_rp_v51_slot(record)):
                _rp_ui_done(self)
                return
    return _RP_V51_OLD_STOP(self,record,reason)


def _rp_v51_reconcile(self):
    if getattr(self,'_rp_v51_stock_worker',False):
        return
    # Read stock only; never disable a possibly restocked compartment.
    work = []
    for pos,count in ((0,10),(2,9)):
        for iid in range(1,count+1):
            p = _rp_v51_path(pos,iid)
            if not p.exists():
                continue
            try:
                record = _rp_json.loads(p.read_text(encoding='utf-8'))
                if not _rp_v51_eligible(record) or _rp_v51_slot(record)!=(pos,iid):
                    raise ValueError('invalid quarantine journal')
                current = self._get_panel_item(pos,iid)
                if not current or current.get('enabled') is not False:
                    _rp_v51_warn(self,'V5.1 quarantine retained panel=%s item=%s: local stock not disabled' % (pos,iid))
                    continue
                work.append((p,record))
            except Exception:
                _rp_v51_warn(self,'V5.1 quarantine retained panel=%s item=%s: journal/stock unreadable' % (pos,iid))
    if not work:
        return
    self._rp_v51_stock_worker=True

    def worker():
        results=[]
        try:
            for p,record in work:
                try:
                    ok = _rp_v5_inventory(self,record,write=False)
                    results.append((p,record,ok,'backend or E2 stock not confirmed' if not ok else ''))
                except Exception as exc:
                    results.append((p,record,False,_rp_v5_reason(exc)))
        finally:
            Clock.schedule_once(lambda dt: done(results),0)

    def done(results):
        try:
            if (getattr(self,'_wa_rp_busy',False) or getattr(self,'_checkout_in_progress',False)
                    or _RP_PATH.exists()):
                return
            for p,record,ok,reason in results:
                pos,iid=_rp_v51_slot(record)
                if not ok:
                    _rp_v51_warn(self,'V5.1 quarantine retained panel=%s item=%s: %s' % (pos,iid,reason))
                    continue
                try:
                    with _RP_LOCK:
                        if not p.exists() or _rp_json.loads(p.read_text(encoding='utf-8'))!=record:
                            continue
                        current=self._get_panel_item(pos,iid)
                        if not current or current.get('enabled') is not False:
                            continue
                        # Preserve the original journal as audit history. The
                        # recovered filename marks verified reconciliation.
                        dest=p.with_name('wa_reservation_stock_reconciled_'+_rp_uuid.uuid4().hex+'.json')
                        _rp_os.rename(p,dest)
                        fd=_rp_os.open(str(dest.parent),_rp_os.O_RDONLY)
                        try:
                            _rp_os.fsync(fd)
                        finally:
                            _rp_os.close(fd)
                    _rp_log('V5.1 STOCK RECONCILED panel=%s item=%s; quarantine cleared' % (pos,iid))
                    _rp_v51_refresh(self)
                except Exception as exc:
                    _rp_log('V5.1 quarantine reconciliation deferred: '+type(exc).__name__)
        finally:
            self._rp_v51_stock_worker=False
    _rp_threading.Thread(target=worker,daemon=True,name='reservation-quarantine').start()


def _rp_v5_recovery_tick(self, dt):
    if not _rp_target():
        return
    if (getattr(self,'_wa_rp_busy',False) or getattr(self,'_checkout_in_progress',False)
            or getattr(self,'_rp_v5_recovering',False)):
        return _RP_V51_OLD_TICK(self,dt)
    if _RP_PATH.exists():
        try:
            record=_rp_json.loads(_RP_PATH.read_text(encoding='utf-8'))
            if _rp_v51_eligible(record) and _rp_v51_isolate(record):
                _rp_v51_notify(self,record)
                _rp_v51_refresh(self)
                try:
                    if self.root.current=='reservation':
                        self.root.get_screen('reservation').ids.reservation_status.text=''
                except Exception:
                    pass
        except Exception as exc:
            _rp_v51_warn(self,'V5.1 pending isolation deferred: '+type(exc).__name__)
    if _RP_PATH.exists():
        return _RP_V51_OLD_TICK(self,dt)
    _rp_v51_reconcile(self)


_RP_CLASS._check_items_ready_for_payment = _rp_v51_ready
_RP_CLASS._is_item_reserved = _rp_v51_reserved
_rp_log('V5.1 installed: confirmed collection quarantine; uncertain payment guard retained')
'''

def once(src,a,b):
    if src.count(a)!=1:
        raise ValueError('Source anchor mismatch; no files modified.')
    return src.replace(a,b,1)

def prepare(root):
    p=root/'Panel_backend_merged.py'
    src=p.read_text(encoding='utf-8')
    if '# WA_TROPICARIUM_RESERVATION_V5\n' not in src or MARK in src:
        raise ValueError('Expected V5 without V5.1')
    tree=ast.parse(src)
    names={n.name for n in ast.walk(tree) if isinstance(n,ast.FunctionDef)}
    if not {'_rp_v5_inventory','_rp_v5_recovery_tick','_rp_finish_if_ready','_is_item_reserved','_rp_v5_start'} <= names:
        raise ValueError('Missing V5 functions')
    # Both checkout entry paths must honor the quarantine.
    a="        _rp_update(record, claim_identity={'panel_position':pos,'id':iid})"
    updated=once(src,a,a+"\n        if _rp_v51_blocked(pos, iid):\n            _rp_log('V5.1 isolated reservation item refused panel=%s item=%s' % (pos,iid))\n            raise ValueError('compartment not stocked')")
    # Reuse the already-tested V4 completion UI, separating it from journal
    # archival. The normal confirmed path remains unchanged.
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_rp_finish_if_ready']
    if len(nodes)!=1:
        raise ValueError('Expected one finish function')
    original=ast.get_source_segment(src,nodes[0])
    anchor="    _rp_archive(record, 'completed')\n"
    if original.count(anchor)!=1:
        raise ValueError('Unexpected finish implementation')
    head,body=original.split(anchor,1)
    if "inventory_sync_confirmed" not in head or "self._show_reservation_success_screen()" not in body:
        raise ValueError('Unexpected V4 completion UI')
    replacement=head+anchor+"    _rp_v51_finish_ui(self, record)\n\n\ndef _rp_v51_finish_ui(self, record):\n"+body
    updated=once(updated,original,replacement)
    updated=once(updated,'# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1',
                 PATCH+'\n# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1')
    compile(updated,str(p),'exec')
    return p,updated

def selftest():
    import json
    import threading
    tree=ast.parse(PATCH)
    names={'_rp_v51_slot','_rp_v51_eligible','_rp_v51_path','_rp_v51_blocked','_rp_v51_isolate'}
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/'pending.json'
        env={'_RP_PATH':path,'_RP_LOCK':threading.RLock(),'_rp_json':json,'_rp_os':os,'_rp_log':lambda x:None}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'<selftest>','exec'),env)
        r=dict(phase='operator_review',review_reason='sold_inventory_sync_unconfirmed',
               delivery_ok=True,confirmed=True,payment='prepaid',item={'panel_position':2,'id':1})
        eligible=env['_rp_v51_eligible']
        assert eligible(r)
        assert not eligible(dict(r,confirmed=False))
        assert not eligible(dict(r,delivery_ok=False))
        assert not eligible(dict(r,payment='uncertain'))
        assert not eligible(dict(r,payment='paid',fiscal_status='failed'))
        assert eligible(dict(r,payment='paid',fiscal_status='ok'))
        assert not eligible(dict(r,review_reason='release_not_confirmed'))
        path.write_text(json.dumps(r))
        assert env['_rp_v51_isolate'](r)
        assert not path.exists()
        assert env['_rp_v51_blocked'](2,1)
        assert not env['_rp_v51_blocked'](2,2)
        assert not env['_rp_v51_blocked'](0,1)
        assert json.loads(env['_rp_v51_path'](2,1).read_text())==r
        path.write_text(json.dumps(r))
        assert not env['_rp_v51_isolate'](r)
        assert path.exists()
    print('PASS: eligibility, atomic journal isolation and unrelated-slot tests')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes=parser.add_mutually_exclusive_group(required=True)
    for flag in ('check','apply','status'):
        modes.add_argument('--'+flag,action='store_true')
    args=parser.parse_args()
    root=Path(args.root)
    if args.status:
        print('Global pending:',(root/'wa_reservation_pending.json').exists())
        files=sorted(root.glob('wa_reservation_quarantine_*.json'))
        print('Quarantined compartments:',len(files))
        for p in files:
            try:
                import json
                r=json.loads(p.read_text(encoding='utf-8'))
                item=r.get('item') or {}
                print('panel=%s item=%s reason=%s' % (item.get('panel_position'),item.get('id'),r.get('review_reason')))
            except Exception:
                print(p.name+': unreadable; retained')
        return
    selftest()
    p,updated=prepare(root)
    if args.check:
        print('PASS: V5 source anchors and compiled V5.1 candidate. No files modified.')
        return
    backup=p.with_name(p.name+'.bak_reservation_v5_1_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p,backup)
    fd,tmp=tempfile.mkstemp(prefix='.reservation_v51_',dir=str(p.parent))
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
    print('SUCCESS: V5.1 installed. Backup:',backup)
    print('Installer did not modify any pending journal, inventory, payment or doors.')

if __name__=='__main__':
    main()
