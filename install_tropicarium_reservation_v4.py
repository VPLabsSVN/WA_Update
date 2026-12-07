#!/usr/bin/env python3
"""Tropicarium V3 -> V4: sold inventory, release verification, door tracing."""
import argparse
import ast
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

MARKER = '# WA_TROPICARIUM_RESERVATION_V4'

RELEASE = '''
def _rp_release(self, record, reason, message):
    # This function is called only before delivery and after known no-commit.
    def worker():
        released = False
        failure = 'unknown'
        try:
            result = self.reservation_client.release(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, released_by='panel', release_reason=reason)
            released = isinstance(result, dict) and result.get('released') is True
            if not released:
                failure = str(result.get('reason') or 'not_confirmed') if isinstance(result, dict) else 'invalid_response'
        except Exception as exc:
            failure = type(exc).__name__
        if not released:
            # Release may already have succeeded despite a lost response.
            # Never acquire a new claim, change inventory or retry payment here.
            allowed = ('not_started', 'not_paid', 'prepaid')
            if (record.get('payment') in allowed and not record.get('delivery_ok')
                    and not record.get('confirmed') and not record.get('fiscal_started')
                    and record.get('phase') in ('claimed', 'payment_result')):
                try:
                    v = self.reservation_client.verify(code=record['code'], panel_id=BACKEND_PANEL_ID)
                    row = v.get('reservation') or {}
                    item = record.get('item') or {}
                    released = (v.get('ok') is True and v.get('valid') is True
                                and row.get('status') == 'active'
                                and str(row.get('code')) == record['code']
                                and int(row.get('panel_position')) == item.get('panel_position')
                                and int(row.get('item_id')) == item.get('id'))
                except Exception:
                    released = False
        if not released:
            # Only log known machine reasons, not server bodies or credentials.
            known = ('claim_token_invalid','status_not_claimed','code_not_found',
                     'expired','claim_expired','not_confirmed','invalid_response')
            _rp_log('V4 release not confirmed: ' + (failure if failure in known else 'request_error'))
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_not_confirmed'), 0)
            return
        try:
            _rp_archive(record, 'released_no_payment')
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_archive_failed'), 0)
            return
        _rp_log('V4 release confirmed; no payment or unlock')
        def done(dt):
            try:
                self._set_local_reservation_status(record['code'], 'active')
            finally:
                _rp_ui_done(self, message)
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-release').start()
'''

CONFIRM = '''
def _rp_confirm(self, record):
    def worker():
        try:
            result = self.reservation_client.confirm(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, redeemed_by='panel')
            if not isinstance(result, dict) or result.get('confirmed') is not True:
                raise RuntimeError('backend did not confirm collection')
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'collection_confirmation_failed'), 0)
            return
        Clock.schedule_once(done, 0)

    def done(dt):
        try:
            _rp_update(record, confirmed=True)
            self._set_local_reservation_status(record['code'], 'redeemed')
            item = record['item']
            pos, iid = item['panel_position'], item['id']
            current = self._get_panel_item(pos, iid)
            if current is None:
                raise RuntimeError('sold item missing')
            current['enabled'] = False
            current['status'] = 'unavailable'
            if pos == 0:
                base.save_items_state(self.items)
            else:
                base.save_remote_panels_state(self.remote_panels)
            # Snapshot only the collected item; never replace the whole catalogue.
            snapshot = dict(current, panel_position=pos)
            self.refresh_selection_grid()
            self.refresh_check_price_grid()
            self.refresh_admin_grid()
            self.refresh_cart_screen()
        except Exception:
            _rp_stop(self, record, 'sold_inventory_persist_failed')
            return

        def sync_worker():
            try:
                result = self.backend_client.sync_items([snapshot], replace_missing=False)
                if not isinstance(result, dict) or result.get('ok') is not True:
                    raise RuntimeError('inventory sync refused')
                cfg = self.backend_client.get_config()
                rows = [r for r in cfg.get('items', []) if
                        int(r.get('panel_position', 0)) == pos and int(r.get('item_id')) == iid]
                if len(rows) != 1 or rows[0].get('enabled') is not False:
                    raise RuntimeError('sold inventory readback failed')
            except Exception:
                Clock.schedule_once(lambda dt: _rp_stop(self, record, 'sold_inventory_sync_unconfirmed'), 0)
                return
            Clock.schedule_once(synced, 0)

        def synced(dt):
            try:
                current = self._get_panel_item(pos, iid)
                if current is None:
                    raise RuntimeError('sold item missing after sync')
                current['enabled'] = False
                current['status'] = 'unavailable'
                if pos == 0:
                    base.save_items_state(self.items)
                else:
                    base.save_remote_panels_state(self.remote_panels)
                _rp_update(record, inventory_sync_confirmed=True)
                self.refresh_selection_grid()
                self.refresh_check_price_grid()
                self.refresh_admin_grid()
                self.refresh_cart_screen()
                _rp_log('V4 sold inventory confirmed panel=%s item=%s' % (pos, iid))
                _rp_finish_if_ready(self, record)
            except Exception:
                _rp_stop(self, record, 'sold_inventory_finalize_failed')
        _rp_threading.Thread(target=sync_worker, daemon=True, name='reservation-stock-sync').start()

    _rp_threading.Thread(target=worker, daemon=True, name='reservation-confirm').start()
'''

TRACE = '''
# WA_TROPICARIUM_RESERVATION_V4
import traceback as _rp_v4_traceback
_RP_V4_OPEN = _RP_CLASS.open_doors_sequential

def _rp_v4_open(self, *args, **kwargs):
    if _rp_target():
        chain = _rp_v4_traceback.extract_stack(limit=8)[:-1]
        _rp_log('V4 door caller: ' + ' > '.join(
            '%s:%s:%s' % (_rp_Path(f.filename).name, f.lineno, f.name) for f in chain))
    return _RP_V4_OPEN(self, *args, **kwargs)

_RP_CLASS.open_doors_sequential = _rp_v4_open
_rp_log('V4 sold-status and release-verification patch installed')
'''

def prepare(root):
    p = root / 'Panel_backend_merged.py'
    src = p.read_text(encoding='utf-8')
    if '# WA_TROPICARIUM_RESERVATION_LIVE_V3' not in src or MARKER in src:
        raise SystemExit('Expected live V3 without V4. No changes made.')
    tree = ast.parse(src)
    nodes = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    changes = {}
    def get(name):
        matches = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
        if len(matches) != 1:
            raise SystemExit('Expected one function: ' + name)
        return ast.get_source_segment(src, matches[0])
    def once(s, old, new):
        if s.count(old) != 1:
            raise SystemExit('Source anchor mismatch. No changes made.')
        return s.replace(old, new, 1)
    original_release = get('_rp_release')
    original_confirm = get('_rp_confirm')
    if ("raise RuntimeError('claim release not confirmed')" not in original_release
            or 'self.backend_sync_items_async()' not in original_confirm):
        raise SystemExit('Unexpected release/confirm implementation.')
    changes['_rp_release'] = RELEASE.strip()
    changes['_rp_confirm'] = CONFIRM.strip()
    delivery = get('_rp_deliver')
    delivery = once(delivery, """                if pos != 0:
                    current['status'] = 'unavailable'""",
                    """                current['status'] = 'unavailable'""")
    delivery = once(delivery, """            current['enabled'] = False
            base.save_items_state(self.items)""",
                    """            current['enabled'] = False
            current['status'] = 'unavailable'
            base.save_items_state(self.items)""")
    changes['_rp_deliver'] = delivery
    finish = get('_rp_finish_if_ready')
    changes['_rp_finish_if_ready'] = once(finish, """    if not record.get('confirmed'):
        return""", """    if not record.get('confirmed') or record.get('inventory_sync_confirmed') is not True:
        return""")
    lines = src.splitlines(keepends=True)
    for name in sorted(changes, key=lambda x:nodes[x].lineno, reverse=True):
        n = nodes[name]
        lines[n.lineno-1:n.end_lineno] = [changes[name] + '\n']
    updated = ''.join(lines)
    anchor = '# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1'
    updated = once(updated, anchor, TRACE + '\n' + anchor)
    compile(updated, str(p), 'exec')
    return p, updated

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(args.root)
    p, updated = prepare(root)
    if (root / 'wa_reservation_pending.json').exists():
        print('NOTICE: pending transaction retained unchanged. V4 does not unblock it.')
    if args.check:
        print('PASS: V3 source anchors and compiled V4 candidate. No files modified.')
        return
    backup = p.with_name(p.name + '.bak_reservation_v4_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p, backup)
    fd, tmp = tempfile.mkstemp(prefix='.reservation_v4_', dir=str(p.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fp:
            fp.write(updated)
            fp.flush()
            os.fsync(fp.fileno())
        shutil.copymode(p, tmp)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print('SUCCESS: V4 installed. Backup:', backup)
    print('No pending journal, payment, stock or door operation performed by installer.')
    print('Restart only when no live transaction is active.')

if __name__ == '__main__':
    main()
