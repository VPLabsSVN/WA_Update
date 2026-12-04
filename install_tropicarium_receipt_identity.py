#!/usr/bin/env python3
"""Configure Tropicarium receipt identity without modifying fiscalization or driver."""
import argparse
import ast
from datetime import datetime
import os
from pathlib import Path
import shutil
import tempfile

TARGET = Path("/home/wa_stopshop_mb/WA/Main_program/Fis/Panel_backend_merged.py")
VALUES = {
    "RECEIPT_PRINTER_BUSINESS_NAME": "TROPICARIUM, proizvodnja in prodaja, Miha Leitinger s.p.",
    "RECEIPT_PRINTER_ADDRESS_LINE": "Srednja ulica 3, 2312 Orehova vas",
    "RECEIPT_PRINTER_TAX_NUMBER": "45966923",
}
ENABLE = "RECEIPT_PRINTER_ENABLED"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--enable", action="store_true",
                      help="Enable only after hardware and receipt configuration checks")
    args = parser.parse_args()
    target = TARGET
    source = target.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(target))
    lines = source.splitlines(keepends=True)
    assignments = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            key = node.target.id
        else:
            continue
        if key.startswith("RECEIPT_PRINTER_"):
            assignments.setdefault(key, []).append(node)

    def get(key):
        nodes = assignments.get(key, [])
        if len(nodes) != 1:
            raise SystemExit(f"ERROR: {key}: expected one top-level assignment, found {len(nodes)}")
        node = nodes[0]
        if node.value is None or node.lineno != node.end_lineno:
            raise SystemExit(f"ERROR: {key}: unexpected assignment format")
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            raise SystemExit(f"ERROR: {key}: nonliteral value; inspect manually")
        return node, value

    changes = dict(VALUES)
    _, tax = get("RECEIPT_PRINTER_TAX_NUMBER")
    if str(tax).strip() not in ("", "0", "45966923"):
        raise SystemExit("ERROR: unexpected existing tax number; refusing to overwrite another seller")
    _, enabled = get(ENABLE)
    if type(enabled) is not bool:
        raise SystemExit("ERROR: printer enabled setting is not a Boolean")
    if args.enable:
        device = Path("/dev/usb/lp0")
        if not device.exists() or not os.access(device, os.W_OK):
            raise SystemExit("ERROR: USB printer is not present and writable; no changes made")
        for key, expected in VALUES.items():
            if get(key)[1] != expected:
                raise SystemExit("ERROR: run --apply and verify receipt identity first")
        changes = {ENABLE: True}
    else:
        changes[ENABLE] = False

    for key, value in changes.items():
        node, old = get(key)
        # AST columns are UTF-8 byte offsets. Replace only the literal, preserving comments.
        row = lines[node.lineno - 1].encode("utf-8")
        start = node.value.col_offset
        end = node.value.end_col_offset
        lines[node.lineno - 1] = (row[:start] + repr(value).encode("utf-8") + row[end:]).decode("utf-8")
        print(f"{key}: {old!r} -> {value!r}")

    updated = "".join(lines)
    compile(updated, str(target), "exec")
    for key in ("RECEIPT_PRINTER_CONNECTION", "RECEIPT_PRINTER_DEVICE",
                "RECEIPT_PRINTER_CUT_PAPER", "RECEIPT_PRINTER_BUSINESS_PREMISE_ID",
                "RECEIPT_PRINTER_ELECTRONIC_DEVICE_ID", "RECEIPT_PRINTER_OPERATOR_NAME"):
        if key in assignments:
            print(f"UNCHANGED {key}: {get(key)[1]!r}")
    print("Python syntax: OK")
    if args.check:
        print("CHECK ONLY: no changes made")
        return
    if updated == source:
        print("Already configured; no changes made")
        return
    backup = target.with_name(target.name + ".bak_tropicarium_receipt_" +
                              datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    shutil.copy2(target, backup)
    fd, tempname = tempfile.mkstemp(prefix=".receipt_patch_", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(target, tempname)
        if target.read_text(encoding="utf-8") != source:
            raise RuntimeError("Source changed during installation")
        os.replace(tempname, target)
    finally:
        if os.path.exists(tempname):
            os.unlink(tempname)
    print(f"SUCCESS: receipt configuration updated. Backup: {backup}")
    print("No changes to Fiscalisation.py, bp_sent.txt or printer driver.")
    print("No kiosk restart performed.")

if __name__ == "__main__":
    main()
