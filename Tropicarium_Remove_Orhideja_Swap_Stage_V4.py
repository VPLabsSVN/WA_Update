#!/usr/bin/env python3
"""Stage-only removal of Orhideja's Pi door-swap hooks; no live-machine changes.

Run --check first, then --apply on NEW Tropicarium Pi.
Does not connect to ESP, POS, FURS, or start any systemd service.
"""
from pathlib import Path
import argparse
import ast
from datetime import datetime, timezone
import os
import shutil
import sys

STAGE = Path('/home/pi/tropicarium_stage')
APP = STAGE / 'snapshot/Main_program/Fis'
PANEL = APP / 'Panel.py'
BACKEND = APP / 'Panel_backend_merged.py'
SWAP = APP / 'orhideja_door_swap.py'
MARKER = STAGE / '.tropicarium_orhideja_swap_removed_v4'

RELAY = (
    '# ORHIDEJA_PI_PHYSICAL_4_7_SWAP: relay physical-only override.\n'
    'from orhideja_door_swap import relay_action as _orh_swap_action\n'
    'from orhideja_door_swap import purchased_status_async as _orh_sold_status_async\n'
    '_ORH_ORIGINAL_RELAY_ACTION = relay_action\n\n'
    'def relay_action(channel, action, cfg, ms=None):\n'
    '    return _orh_swap_action(channel, action, cfg, ms=ms,\n'
    '                            original=_ORH_ORIGINAL_RELAY_ACTION)\n'
)
STATUS = (
    '                # ORHIDEJA_PI_PHYSICAL_4_7_SWAP: original logical ID sold.\n'
    '                for _orh_paid_item in group_items:\n'
    '                    _orh_sold_status_async(int(_orh_paid_item["id"]))\n'
)
ADMIN = (
    '        # ORHIDEJA_PI_PHYSICAL_4_7_SWAP: physical-only UDP, logical results.\n'
    '        if any(_orh_i in (4, 7) for _orh_i in ids):\n'
    '            try:\n'
    '                from orhideja_door_swap import admin_open as _orh_open\n'
    '                return _orh_open(ids)\n'
    '            except Exception as _orh_exc:\n'
    '                print("[ORHIDEJA 4/7] Admin Open failed:", _orh_exc)\n'
    '                return [{"id": _orh_i, "ok": False,\n'
    '                         "error": str(_orh_exc)} for _orh_i in ids]\n\n'
)

def stop(message):
    raise SystemExit('STOP: ' + message)

def check_file(path):
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(STAGE.resolve()):
        stop('missing or unsafe staged file: ' + str(path))
    return path.read_text(encoding='utf-8')

def once(source, old, new, description):
    count = source.count(old)
    if count != 1:
        stop(f'{description}: exact expected text occurred {count} times (must be 1)')
    return source.replace(old, new, 1)

def literal(source, name):
    hits = [
        node for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
    ]
    if len(hits) != 1:
        stop(name + ': expected one literal assignment')
    try:
        return ast.literal_eval(hits[0].value)
    except (ValueError, SyntaxError, TypeError):
        stop(name + ': not a static literal')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.check == args.apply:
        stop('specify exactly one of --check or --apply')
    if os.geteuid() == 0:
        stop('run as pi without sudo')
    if not STAGE.is_dir() or STAGE.is_symlink():
        stop('Tropicarium staging tree missing or unsafe')
    if MARKER.exists():
        stop('V4 already applied; do not repeat')

    original = {x: check_file(x) for x in (PANEL, BACKEND, SWAP)}
    panel = original[PANEL]
    back = original[BACKEND]
    if literal(panel, 'PANEL_TYPE') != 'F':
        stop('main module must be F')
    layouts = literal(panel, 'PANEL_TYPE_CONFIGS')
    if not isinstance(layouts, dict) or layouts.get('E', {}).get('visible_items') != 9 or layouts.get('F', {}).get('visible_items') != 10:
        stop('E/F layouts missing')
    if literal(panel, 'PAYMENT_ENABLED') is not False:
        stop('POS must be disabled')
    if literal(back, 'BACKEND_PANEL_ID_OVERRIDE') != 'Tropicarium':
        stop('backend panel ID differs')
    if literal(back, 'RECEIPT_PRINTER_ENABLED') is not False:
        stop('receipt printing not disabled')
    state = check_file(APP / 'bp_sent.txt').splitlines()
    if state.count('bp_sent=0') != 1 or state.count('allowed=0') != 1:
        stop('BP/FURS gates are not disabled')

    new_panel = once(
        panel, RELAY,
        '# TROPICARIUM: use relay_action from relay.py without physical swapping.\n',
        'local relay override')
    new_panel = once(
        new_panel, STATUS,
        '                # TROPICARIUM: purchase inventory was saved above.\n'
        '                # No Orhideja 4/7-only purchased-status injection.\n',
        'old special purchased-status hook')
    new_back = once(
        back, ADMIN,
        '        # TROPICARIUM: admin opens use the standard logical-ID UDP path.\n\n',
        'old admin-open override')

    if 'from relay import RelayConfig, relay_action' not in new_panel:
        stop('normal relay import missing')
    if 'save_items_state(self.items)' not in new_panel:
        stop('local purchased-item persistence missing')
    if '"type": "admin_open"' not in new_back:
        stop('normal admin_open path missing')
    if 'orhideja_door_swap' in new_panel or 'orhideja_door_swap' in new_back:
        stop('swap imports remain after patch')
    for candidate in (STAGE / 'snapshot/Main_program').rglob('*.py'):
        if candidate in (PANEL, BACKEND, SWAP):
            continue
        try:
            content = check_file(candidate)
        except (OSError, UnicodeError) as exc:
            stop(f'cannot inspect additional Python module: {candidate} ({exc})')
        if 'orhideja_door_swap' in content:
            stop(f'another active Python module still imports the swap: {candidate}')
    compile(new_panel, str(PANEL), 'exec')
    compile(new_back, str(BACKEND), 'exec')

    print('PASS: E/F layouts preserved, main module F')
    print('PASS: normal customer relay_action with logical IDs')
    print('PASS: standard admin_open path for all local IDs')
    print('PASS: old 4/7-only sold-status injection removed')
    print('PASS: saved item inventory remains; Python compiles')
    print('PASS: POS off, BP=0, FURS allowed=0, receipts off')
    print('IMPORTANT: ESP sold-status sync must be tested separately before purchases.')
    if args.check:
        print('DRY RUN ONLY: no file changed.')
        return

    backup = STAGE / ('pre_door_swap_removal_v4_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ'))
    if backup.exists():
        stop('backup path collision')
    backup.mkdir(mode=0o700)
    try:
        for path in (PANEL, BACKEND, SWAP):
            dest = backup / path.relative_to(STAGE)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
        for path, new_text in ((PANEL, new_panel), (BACKEND, new_back)):
            temp = path.with_name(path.name + '.tropicarium_v4_tmp')
            try:
                with temp.open('x', encoding='utf-8') as fp:
                    fp.write(new_text)
                os.chmod(temp, path.stat().st_mode & 0o777)
                os.replace(temp, path)
            finally:
                if temp.exists():
                    temp.unlink()
        SWAP.unlink()
        MARKER.write_text('Orhideja physical swap removed in Tropicarium stage only\n', encoding='utf-8')
    except BaseException:
        for path in (PANEL, BACKEND, SWAP):
            backup_file = backup / path.relative_to(STAGE)
            if backup_file.is_file():
                shutil.copy2(backup_file, path)
        raise
    print('APPLIED to Tropicarium staged source only. Orhideja remains unchanged.')
    print('BACKUP:', backup)
    print('NO SERVICES STARTED. Do not accept purchases until ESP mapping and sold-state handling verified.')

if __name__ == '__main__':
    main()
