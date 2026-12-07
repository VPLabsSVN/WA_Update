#!/usr/bin/env python3
"""Restore only the original V1 live reservation callback after diagnostic V2."""
import argparse
import ast
import hashlib
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

V1 = '# WA_TROPICARIUM_RESERVATION_PAYMENT_V1'
V2 = '# WA_TROPICARIUM_RESERVATION_DIAGNOSTICS_V2'
V3 = '# WA_TROPICARIUM_RESERVATION_LIVE_V3'
EXPECTED = '357084b592290af5fb2d1b1618734ef71794660d39a12f52f0c74646368d2f0b'

def callback(src):
    nodes = [n for n in ast.parse(src).body
             if isinstance(n, ast.FunctionDef) and n.name == '_rp_claimed']
    if len(nodes) != 1:
        raise SystemExit('Expected exactly one reservation callback.')
    return nodes[0], ast.get_source_segment(src, nodes[0])

def prepare(root):
    p = root / 'Panel_backend_merged.py'
    src = p.read_text(encoding='utf-8')
    if (root / 'wa_reservation_pending.json').exists():
        raise SystemExit('Pending reservation exists. Reconcile before restoring.')
    if (root / 'wa_reservation_diagnostic_only').exists():
        raise SystemExit('Unexpected older diagnostic marker file. Inspect before restoring.')
    if V1 not in src or V3 in src:
        raise SystemExit('Expected V1 with V2 diagnostic callback; no changes made.')
    n, current = callback(src)
    if V2 not in current or 'DIAG PASS:' not in current:
        raise SystemExit('Expected diagnostic V2 callback; no changes made.')

    installer = root / 'install_tropicarium_reservation_payment.py'
    tree = ast.parse(installer.read_text(encoding='utf-8'))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == 'PATCH' for t in node.targets)]
    if len(values) != 1 or not isinstance(values[0], str):
        raise SystemExit('Cannot extract original V1 callback.')
    _, original = callback(values[0])
    if hashlib.sha256(original.encode('utf-8')).hexdigest() != EXPECTED:
        raise SystemExit('Original V1 callback hash mismatch. No changes made.')

    # Require the V2 installer's backup to contain that same original callback.
    verified_backup = None
    for backup in sorted(root.glob('Panel_backend_merged.py.bak_reservation_diag_v2_*'), reverse=True):
        try:
            _, candidate = callback(backup.read_text(encoding='utf-8'))
        except (Exception, SystemExit):
            continue
        if candidate == original:
            verified_backup = backup
            break
    if verified_backup is None:
        raise SystemExit('No matching V2 backup found. No changes made.')

    new = original
    old_log = "        _rp_log('Preflight refused: ' + type(exc).__name__)"
    new_log = """        reason = str(exc)
        known = (
            'customer left reservation screen', 'unsupported compartment',
            'compartment not stocked', 'invalid Tropicarium price or tax',
            'positive EUR-cent price required',
            'existing relay readiness check rejected', 'unexpected E2 endpoint',
            'claim too near expiry', 'insufficient claim time or POS not ready',
        )
        _rp_log('LIVE V3 preflight refused: ' + (reason if reason in known else type(exc).__name__))
        raw_diag = locals().get('raw')
        _rp_log('LIVE V3 metadata: ' + repr({
            'panel_position': reservation.get('panel_position'),
            'item_id': reservation.get('item_id'),
            'prepaid': _rp_prepaid(reservation),
            'inventory': {k: raw_diag.get(k) for k in ('enabled', 'status', 'price', 'tax_pct')} if isinstance(raw_diag, dict) else None,
            'relay_ready': locals().get('ready'),
            'claim_seconds_remaining': round(deadline - _rp_time.monotonic(), 1),
            'POS_ready': bool(self.payment_ready),
        }))"""
    anchor = "    self._verified_reservation = reservation\n    self._reservation_claim_token = claim_token"
    new_anchor = """    # WA_TROPICARIUM_RESERVATION_LIVE_V3
    _rp_log('LIVE V3 preflight passed panel=%s item=%s prepaid=%s' %
            (pos, iid, record['payment'] == 'prepaid'))
""" + anchor
    for a, b in ((old_log, new_log), (anchor, new_anchor)):
        if new.count(a) != 1:
            raise SystemExit('Original callback anchor mismatch.')
        new = new.replace(a, b, 1)
    if new.replace(new_log, old_log, 1).replace(new_anchor, anchor, 1) != original:
        raise SystemExit('Unexpected change to V1 callback.')
    lines = src.splitlines(keepends=True)
    lines[n.lineno-1:n.end_lineno] = [new + '\n']
    updated = ''.join(lines)
    compile(updated, str(p), 'exec')
    return p, updated, verified_backup

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    p, updated, verified = prepare(Path(args.root))
    print('Verified original V1 callback against installer hash and backup:', verified)
    if args.check:
        print('PASS: V2 callback replacement and syntax. No files modified.')
        return
    backup = p.with_name(p.name + '.bak_reservation_live_v3_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p, backup)
    fd, tmp = tempfile.mkstemp(prefix='.reservation_live_', dir=str(p.parent))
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
    print('SUCCESS: live V1 reservation callback restored with V3 logging.')
    print('Backup:', backup)
    print('No payment, fiscal request or unlock made by this installer.')
    print('Restart only when no transaction is active. Supervised testing required.')

if __name__ == '__main__':
    main()
