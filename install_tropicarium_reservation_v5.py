#!/usr/bin/env python3
"""V5: route E2 sold-inventory verification correctly; bounded retries and safe recovery."""
import argparse
import ast
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

MARKER = '# WA_TROPICARIUM_RESERVATION_V5'

HELPERS = '''
# WA_TROPICARIUM_RESERVATION_V5
def _rp_v5_backend(self, pos):
    if pos == 0:
        client = self.backend_client
        expected = BACKEND_PANEL_ID
    elif pos == 2:
        client = self._get_remote_backend_client(2)
        expected = BACKEND_PANEL_ID + '-E2-2'
    else:
        raise ValueError('unsupported_inventory_panel')
    if client is None or str(client.panel_id) != expected:
        raise RuntimeError('inventory_backend_identity_mismatch')
    return client


def _rp_v5_backend_row(cfg, pos, iid):
    rows = []
    for row in cfg.get('items') or []:
        if int(row.get('panel_position', pos)) == pos and int(row.get('item_id', -1)) == iid:
            rows.append(row)
    if len(rows) != 1:
        raise RuntimeError('inventory_backend_row_missing_or_duplicate')
    return rows[0]


def _rp_v5_e2_sold(iid):
    state = _rp_e2_exchange({'type':'remote_request_state'}, 3.0)
    rows = [r for r in state.get('items', []) if r.get('id') == iid]
    return (state.get('type') == 'panel_update' and len(rows) == 1
            and rows[0].get('enabled') is False and rows[0].get('status') == 'unavailable')


def _rp_v5_inventory(self, record, snapshot=None, write=False):
    item = record['item']
    pos, iid = item['panel_position'], item['id']
    client = _rp_v5_backend(self, pos)
    if pos == 2 and not _rp_v5_e2_sold(iid):
        raise RuntimeError('E2_sold_state_not_confirmed')
    row = _rp_v5_backend_row(client.get_config(), pos, iid)
    if row.get('enabled') is not False:
        if not write:
            return False
        if not snapshot or snapshot.get('enabled') is not False or snapshot.get('status') != 'unavailable':
            raise RuntimeError('invalid_sold_snapshot')
        result = client.sync_items([snapshot], replace_missing=False)
        if not isinstance(result, dict) or result.get('ok') is not True:
            raise RuntimeError('inventory_sync_refused')
        row = _rp_v5_backend_row(client.get_config(), pos, iid)
    if row.get('enabled') is not False:
        return False
    if pos == 2 and not _rp_v5_e2_sold(iid):
        return False
    return True


def _rp_v5_reason(exc):
    known = ('unsupported_inventory_panel','inventory_backend_identity_mismatch',
             'inventory_backend_row_missing_or_duplicate','E2_sold_state_not_confirmed',
             'invalid_sold_snapshot','inventory_sync_refused')
    return str(exc) if str(exc) in known else type(exc).__name__


def _rp_v5_release_once(self, record, reason):
    try:
        result = self.reservation_client.release(
            code=record['code'], claim_token=record['claim_token'],
            panel_id=BACKEND_PANEL_ID, released_by='panel', release_reason=reason)
        if isinstance(result, dict) and result.get('released') is True:
            return True
    except Exception:
        pass
    # A lost response or already-released claim may be resolved without a new claim.
    identity = record.get('item') or record.get('claim_identity') or {}
    try:
        v = self.reservation_client.verify(code=record['code'], panel_id=BACKEND_PANEL_ID)
        row = v.get('reservation') or {}
        return (v.get('ok') is True and v.get('valid') is True
                and row.get('status') == 'active'
                and str(row.get('code')) == record['code']
                and int(row.get('panel_position')) == int(identity['panel_position'])
                and int(row.get('item_id')) == int(identity['id']))
    except Exception:
        return False


def _rp_v5_recovery_kind(record):
    if record.get('phase') != 'operator_review':
        return None
    if (record.get('review_reason') == 'sold_inventory_sync_unconfirmed'
            and record.get('delivery_ok') is True and record.get('confirmed') is True
            and (record.get('payment') == 'prepaid'
                 or (record.get('payment') == 'paid' and record.get('fiscal_status') == 'ok'))):
        return 'inventory'
    # Never auto-resolve generic authorization_failed: terminal outcome can need
    # reconciliation. Only known no-payment or explicit rollback/rejection.
    if (record.get('review_reason') == 'release_not_confirmed'
            and not any(record.get(k) for k in ('delivery_ok','confirmed','fiscal_started','fiscal_status'))
            and (record.get('payment') in ('not_started','prepaid')
                 or (record.get('payment') == 'not_paid' and record.get('terminal_outcome') in
                     ('authorization_rejected','rolled_back','dispense_error_rolled_back')))
            and record.get('claim_token') and (record.get('item') or record.get('claim_identity'))):
        return 'release'
    return None


def _rp_v5_recovery_tick(self, dt):
    if (not _rp_target() or not _RP_PATH.exists()
            or getattr(self, '_wa_rp_busy', False)
            or getattr(self, '_checkout_in_progress', False)
            or getattr(self, '_rp_v5_recovering', False)):
        return
    try:
        with _RP_LOCK:
            record = _rp_json.loads(_RP_PATH.read_text(encoding='utf-8'))
        kind = _rp_v5_recovery_kind(record)
        if not kind:
            return
        if kind == 'inventory':
            item = record['item']
            current = self._get_panel_item(item['panel_position'], item['id'])
            # Never write an old sold state over an item which might be restocked.
            if not current or current.get('enabled') is not False:
                return
    except Exception:
        return
    self._rp_v5_recovering = True

    def worker():
        try:
            if kind == 'inventory':
                ok = _rp_v5_inventory(self, record, write=False)
            else:
                ok = _rp_v5_release_once(self, record, 'reservation_recovery_no_payment')
        except Exception as exc:
            ok = False
            _rp_log('V5 recovery deferred: ' + _rp_v5_reason(exc))
        Clock.schedule_once(lambda dt: done(ok), 0)

    def done(ok):
        try:
            if not ok or getattr(self, '_wa_rp_busy', False) or getattr(self, '_checkout_in_progress', False):
                return
            with _RP_LOCK:
                if not _RP_PATH.exists():
                    return
                latest = _rp_json.loads(_RP_PATH.read_text(encoding='utf-8'))
                if latest != record or _rp_v5_recovery_kind(latest) != kind:
                    return
                if kind == 'inventory':
                    item = latest['item']
                    current = self._get_panel_item(item['panel_position'], item['id'])
                    if not current or current.get('enabled') is not False:
                        return
                    latest['inventory_sync_confirmed'] = True
                    phase = 'completed'
                else:
                    phase = 'released_no_payment'
                latest['recovered_from'] = latest.get('review_reason')
                latest['review_reason'] = None
                _rp_archive(latest, phase)
            if kind == 'release':
                self._set_local_reservation_status(latest['code'], 'active')
            else:
                self._set_local_reservation_status(latest['code'], 'redeemed')
            _rp_log('V5 AUTO RECOVERED: ' + kind + '; no payment, fiscal replay or unlock')
            try:
                if self.root.current == 'reservation':
                    self.root.get_screen('reservation').ids.reservation_status.text = ''
                self.refresh_selection_grid()
                self.refresh_check_price_grid()
                self.refresh_admin_grid()
                self.refresh_cart_screen()
            except Exception:
                _rp_log('V5 recovery UI refresh warning')
        except Exception as exc:
            _rp_log('V5 recovery completion: ' + type(exc).__name__)
        finally:
            self._rp_v5_recovering = False

    _rp_threading.Thread(target=worker, daemon=True, name='reservation-recovery').start()


_RP_V5_OLD_START = _RP_CLASS.on_start
_RP_V5_OLD_STOP = _rp_stop


def _rp_v5_start(self, *args, **kwargs):
    result = _RP_V5_OLD_START(self, *args, **kwargs)
    if _rp_target():
        Clock.schedule_once(lambda dt: _rp_v5_recovery_tick(self, dt), 5)
        self._rp_v5_recovery_event = Clock.schedule_interval(
            lambda dt: _rp_v5_recovery_tick(self, dt), 15)
    return result


def _rp_stop(self, record, reason):
    _RP_V5_OLD_STOP(self, record, reason)
    try:
        item = record.get('item') or record.get('claim_identity') or {}
        self.backend_post_event_async('reservation_operator_review', severity='warning', payload={
            'error': str(reason), 'panel_position': item.get('panel_position'),
            'item_id': item.get('id'), 'invoice_number': record.get('invoice')})
    except Exception:
        _rp_log('V5 operator event notification failed')


_RP_CLASS.on_start = _rp_v5_start
_rp_log('V5 installed: panel-aware inventory, bounded retry, persistent safe recovery')
'''

# New release worker retains the original no-commit call sites.
RELEASE = '''
def _rp_release(self, record, reason, message):
    def worker():
        if (record.get('payment') not in ('not_started','not_paid','prepaid')
                or record.get('phase') not in ('claimed','payment_result')
                or any(record.get(k) for k in ('delivery_ok','confirmed','fiscal_started','fiscal_status'))):
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'unsafe_release_state'), 0)
            return
        # Persist release intent before contacting server.
        try:
            _rp_update(record, release_reason=reason)
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_journal_failed'), 0)
            return
        for attempt, delay in enumerate((0, 2, 5), 1):
            if delay:
                _rp_time.sleep(delay)
            if _rp_v5_release_once(self, record, reason):
                try:
                    _rp_archive(record, 'released_no_payment')
                except Exception:
                    Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_archive_failed'), 0)
                    return
                _rp_log('V5 release confirmed attempt=%s; no payment or unlock' % attempt)
                def done(dt):
                    try:
                        self._set_local_reservation_status(record['code'], 'active')
                    finally:
                        _rp_ui_done(self, message)
                Clock.schedule_once(done, 0)
                return
            _rp_log('V5 release retry unsuccessful attempt=%s' % attempt)
        Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_not_confirmed'), 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-release').start()
'''

SYNC = '''        def sync_worker():
            for attempt, delay in enumerate((0, 2, 5), 1):
                if delay:
                    _rp_time.sleep(delay)
                try:
                    if _rp_v5_inventory(self, record, snapshot=snapshot, write=True):
                        _rp_log('V5 inventory verified panel=%s item=%s attempt=%s' % (pos, iid, attempt))
                        Clock.schedule_once(synced, 0)
                        return
                    _rp_log('V5 sold inventory not yet confirmed attempt=%s' % attempt)
                except Exception as exc:
                    _rp_log('V5 inventory retry attempt=%s: %s' % (attempt, _rp_v5_reason(exc)))
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'sold_inventory_sync_unconfirmed'), 0)

'''

def once(src, a, b):
    if src.count(a) != 1:
        raise ValueError('Source anchor mismatch. No changes made.')
    return src.replace(a,b,1)

def prepare(root):
    p = root / 'Panel_backend_merged.py'
    src = p.read_text(encoding='utf-8')
    if '# WA_TROPICARIUM_RESERVATION_V4' not in src or MARKER in src:
        raise ValueError('Expected V4 without V5.')
    tree = ast.parse(src)
    # Check source interfaces without importing or starting kiosk.
    methods = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    required = {'_get_remote_backend_client','get_config','sync_items','verify','release',
                '_rp_e2_exchange','_rp_archive','_rp_confirm','_rp_claimed','_rp_stop','on_start'}
    if not required <= methods:
        raise ValueError('Missing source functions: ' + ', '.join(sorted(required-methods)))
    def get(name):
        nodes = [n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name == name]
        if len(nodes) != 1:
            raise ValueError('Expected one function: ' + name)
        return ast.get_source_segment(src,nodes[0])
    release = get('_rp_release')
    if 'V4 release confirmed' not in release:
        raise ValueError('Expected V4 release.')
    updated = once(src, release, RELEASE.strip())
    confirm = get('_rp_confirm')
    start = confirm.index('        def sync_worker():')
    end = confirm.index('        def synced(dt):',start)
    if 'self.backend_client.sync_items' not in confirm[start:end]:
        raise ValueError('Expected V4 inventory sync.')
    updated = once(updated, confirm, confirm[:start] + SYNC + confirm[end:])
    claimed = get('_rp_claimed')
    claimed2 = once(claimed, "        pos, iid = int(reservation['panel_position']), int(reservation['item_id'])",
                    "        pos, iid = int(reservation['panel_position']), int(reservation['item_id'])\n        _rp_update(record, claim_identity={'panel_position':pos,'id':iid})")
    updated = once(updated,claimed,claimed2)
    # Close legacy financial fail-open path if machine identity unexpectedly changes.
    updated = once(updated, "    if not _rp_target():\n        return _RP_OLD_COLLECT(self)",
                   "    if not _rp_target():\n        _rp_log('V5 target mismatch; reservation collection blocked')\n        return")
    updated = once(updated, "    if not _rp_target():\n        return _RP_OLD_CLAIMED(self, code, claim_token, reservation)",
                   "    if not _rp_target():\n        _rp_log('V5 target mismatch; claim callback blocked')\n        return")
    updated = once(updated,'# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1',
                   HELPERS + '\n# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1')
    compile(updated,str(p),'exec')
    return p,updated

def selftest():
    tree = ast.parse(HELPERS)
    names = {'_rp_v5_backend_row','_rp_v5_recovery_kind'}
    nodes = [n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    env = {}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'<selftest>','exec'),env)
    row = env['_rp_v5_backend_row']
    kind = env['_rp_v5_recovery_kind']
    cfg = {'items':[{'item_id':1,'panel_position':2,'enabled':False}]}
    assert row(cfg,2,1)['enabled'] is False
    try:
        row(cfg,0,1)
    except RuntimeError:
        pass
    else:
        raise AssertionError('wrong panel accepted')
    r = dict(phase='operator_review',review_reason='sold_inventory_sync_unconfirmed',
             delivery_ok=True,confirmed=True,payment='prepaid')
    assert kind(r)=='inventory'
    assert kind(dict(r,confirmed=False)) is None
    assert kind(dict(r,payment='paid',fiscal_status='failed')) is None
    assert kind(dict(r,payment='paid',fiscal_status='ok'))=='inventory'
    assert kind(dict(r,phase='delivery_attempted')) is None
    r = dict(phase='operator_review',review_reason='release_not_confirmed',
             payment='not_paid',terminal_outcome='authorization_failed',claim_token='test',
             claim_identity={'id':1,'panel_position':0})
    assert kind(r) is None
    assert kind(dict(r,terminal_outcome='rolled_back'))=='release'
    assert kind(dict(r,terminal_outcome='rolled_back',delivery_ok=True)) is None
    print('PASS: recovery eligibility and panel-specific inventory tests')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check',action='store_true')
    modes.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    selftest()
    root=Path(args.root)
    p,updated=prepare(root)
    if (root/'wa_reservation_pending.json').exists():
        print('NOTICE: pending transaction preserved; only eligible recovery after startup.')
    if args.check:
        print('PASS: deployed V4 anchors and V5 Python syntax. No files modified.')
        return
    backup=p.with_name(p.name+'.bak_reservation_v5_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p,backup)
    fd,tmp=tempfile.mkstemp(prefix='.reservation_v5_',dir=str(p.parent))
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
    print('SUCCESS: V5 installed. Backup:',backup)
    print('Installer did not modify inventory, journal, payment or doors.')

if __name__=='__main__':
    main()
