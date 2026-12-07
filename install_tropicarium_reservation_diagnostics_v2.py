#!/usr/bin/env python3
"""Diagnostic-only patch for the installed Tropicarium reservation payment V1."""
import argparse
import ast
import hashlib
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

MARKER = '# WA_TROPICARIUM_RESERVATION_DIAGNOSTICS_V2'
ORIGINAL_SHA = '357084b592290af5fb2d1b1618734ef71794660d39a12f52f0c74646368d2f0b'

def prepare(root):
    p = root / 'Panel_backend_merged.py'
    src = p.read_text(encoding='utf-8')
    if MARKER in src:
        raise SystemExit('Diagnostic V2 already installed; no changes made.')
    if '# WA_TROPICARIUM_RESERVATION_PAYMENT_V1' not in src:
        raise SystemExit('Reservation payment V1 not found.')
    if (root / 'wa_reservation_pending.json').exists():
        raise SystemExit('Pending reservation exists. Reconcile before installing.')
    tree = ast.parse(src)
    matches = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_rp_claimed']
    if len(matches) != 1:
        raise SystemExit('Expected exactly one _rp_claimed function.')
    n = matches[0]
    old = ast.get_source_segment(src, n)
    if hashlib.sha256(old.encode('utf-8')).hexdigest() != ORIGINAL_SHA:
        raise SystemExit('Deployed function differs from original V1. No changes made.')
    new = old

    def replace_once(a, b):
        nonlocal new
        if new.count(a) != 1:
            raise SystemExit('Diagnostic anchor mismatch. No changes made.')
        new = new.replace(a, b, 1)

    replace_once("    try:\n        if self.root.current != 'reservation':",
                 "    stage = 'screen'\n    try:\n        if self.root.current != 'reservation':")
    for anchor, stage in (
        ("        for raw_exp in ", "expiry"),
        ("        pos, iid = ", "compartment_identity"),
        ("        raw = self._get_panel_item", "stock"),
        ("        price = _rp_Decimal", "price_tax"),
        ("        ready, error = _RP_OLD_READY", "relay_readiness"),
        ("        if pos == 2:\n            panel = ", "E2_endpoint"),
        ("        _rp_update(record, item=item)", "snapshot"),
        ("        if record['payment'] == 'prepaid':", "claim_time_POS"),
    ):
        # Match the entire first line, anchored by indentation.
        matches = [line for line in new.splitlines() if line.startswith(anchor.split('\n')[0])]
        if len(matches) != 1:
            raise SystemExit('Stage anchor mismatch: ' + stage)
        needle = anchor if '\n' in anchor else matches[0]
        replace_once(needle, "        stage = " + repr(stage) + "\n" + needle)

    replace_once(
        "            _rp_update(record, invoice=str(base.next_invoice_number()),\n"
        "                       issued=_rp_datetime.now().strftime('%Y-%m-%dT%H:%M:%S'))",
        "            pass  # diagnostic only: never allocate an invoice"
    )
    replace_once(
        "        _rp_log('Preflight refused: ' + type(exc).__name__)",
        """        reason = str(exc)
        known = (
            'customer left reservation screen', 'unsupported compartment',
            'compartment not stocked', 'invalid Tropicarium price or tax',
            'positive EUR-cent price required',
            'existing relay readiness check rejected', 'unexpected E2 endpoint',
            'claim too near expiry', 'insufficient claim time or POS not ready',
        )
        _rp_log('DIAG rejected stage=' + stage + ' reason=' +
                (reason if reason in known else type(exc).__name__))
        raw_diag = locals().get('raw')
        remote_diag = locals().get('panel')
        reserved_for = str(reservation.get('reserved_for') or '').strip().upper()
        _rp_log('DIAG metadata: ' + repr({
            'panel_position': reservation.get('panel_position'),
            'item_id': reservation.get('item_id'),
            'reserved_for_class': reserved_for if reserved_for in ('PLA', 'WOLT') else ('OTHER' if reserved_for else 'EMPTY'),
            'inventory': {k: raw_diag.get(k) for k in ('enabled', 'status', 'price', 'tax_pct')} if isinstance(raw_diag, dict) else None,
            'enabled_type': type(raw_diag.get('enabled')).__name__ if isinstance(raw_diag, dict) else None,
            'relay_ready': locals().get('ready'),
            'relay_error': str(locals().get('error') or '')[:180],
            'remote_type': remote_diag.get('panel_type') if isinstance(remote_diag, dict) else None,
            'callback_ip': remote_diag.get('callback_ip') if isinstance(remote_diag, dict) else None,
            'claim_seconds_remaining': round(deadline - _rp_time.monotonic(), 1),
            'POS_ready': bool(self.payment_ready),
        }))"""
    )
    replace_once(
        "    self._verified_reservation = reservation\n    self._reservation_claim_token = claim_token",
        """    # WA_TROPICARIUM_RESERVATION_DIAGNOSTICS_V2
    _rp_log('DIAG PASS: panel=%s item=%s prepaid=%s claim_remaining=%.1fs; no payment or unlock' %
            (pos, iid, record['payment'] == 'prepaid', deadline - _rp_time.monotonic()))
    _rp_release(self, record, 'diagnostic_only', _rp_message(self, 'preflight'))
    return
    self._verified_reservation = reservation
    self._reservation_claim_token = claim_token"""
    )
    # Safety: do not fall through to legacy direct collection if target identity is wrong.
    replace_once(
        "        return _RP_OLD_CLAIMED(self, code, claim_token, reservation)",
        "        _rp_log('DIAG target identity mismatch; collection blocked')\n"
        "        return"
    )
    # Strip unreachable original live branch, leaving diagnostic-only behavior.
    new = new.split("\n    self._verified_reservation = reservation\n", 1)[0]
    lines = src.splitlines(keepends=True)
    lines[n.lineno-1:n.end_lineno] = [new + '\n']
    updated = ''.join(lines)
    compile(updated, str(p), 'exec')
    return p, updated

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    p, updated = prepare(Path(args.root))
    if args.check:
        print('PASS: original V1 function hash, anchors and Python syntax. No changes made.')
        return
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup = p.with_name(p.name + '.bak_reservation_diag_v2_' + stamp)
    shutil.copy2(p, backup)
    fd, tmp = tempfile.mkstemp(prefix='.reservation_diag_', dir=str(p.parent))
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
    print('SUCCESS: diagnostic-only reservation collection installed.')
    print('Backup:', backup)
    print('Reservations cannot initiate a payment or unlock in diagnostic mode.')
    print('Restart kiosk only when no transaction is active.')
    print('Restore the live reservation function with a subsequent reviewed patch.')

if __name__ == '__main__':
    main()
