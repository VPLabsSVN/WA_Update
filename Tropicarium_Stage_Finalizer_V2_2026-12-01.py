#!/usr/bin/env python3
"""Guarded Tropicarium staging corrections ONLY. No running machine modifications.

Usage:
 python3 Tropicarium_Stage_Finalizer_V2.py --check
 python3 Tropicarium_Stage_Finalizer_V2.py --apply

The script never enables services, connects to ESP/POS/FURS, or registers any BP.
"""
import argparse
import ast
import datetime
import os
from pathlib import Path
import re
import shutil
import sys

STAGE = Path("/home/pi/tropicarium_stage")
ROOT = STAGE / "snapshot"
APP = ROOT / "Main_program" / "Fis"
FISC = APP / "Fiscalisation.py"
PANEL = APP / "Panel.py"
BACK = APP / "Panel_backend_merged.py"
STATE = APP / "bp_sent.txt"
ENV_DROPIN = ROOT / "systemd_user" / "inverter-udp-bridge.service.d" / "95-orhideja-env.conf"
TELEMETRY = APP / "inverter_backend_latest.json"
SENTINEL = STAGE / ".tropicarium-finalizer-v2-applied"

def stop(message):
    sys.exit("STOP: " + message)

def require(condition, message):
    if not condition:
        stop(message)

def read_guarded(path):
    require(path.is_file() and not path.is_symlink(), f"missing or unsafe staged file: {path}")
    require(path.resolve().is_relative_to(STAGE.resolve()), f"path escapes stage: {path}")
    return path.read_text(encoding="utf-8")

def lit_value(src, key):
    matches = []
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == key for t in targets):
            matches.append((node, value))
    require(len(matches) == 1, f"exactly one top-level assignment required: {key}")
    node, value = matches[0]
    try:
        old = ast.literal_eval(value)
    except (ValueError, SyntaxError, TypeError):
        stop(f"dynamic setting, refusing replacement: {key}")
    return node, old

def replace_top(src, key, new, optional=False):
    if optional:
        try:
            lit_value(src, key)
        except SystemExit as exc:
            if "exactly one top-level assignment required" in str(exc):
                return src
            raise
    node, old = lit_value(src, key)
    require(not (isinstance(old, bool) != isinstance(new, bool)), f"type mismatch: {key}")
    if isinstance(new, str):
        require(isinstance(old, str), f"old setting is not a string: {key}")
    if isinstance(new, dict):
        require(isinstance(old, dict), f"old setting is not a dict: {key}")
    lines = src.splitlines(keepends=True)
    require(node.col_offset == 0, f"unexpected indentation for {key}")
    require(isinstance(node, ast.Assign) and len(node.targets) == 1, f"unexpected assignment for {key}")
    lines[node.lineno-1:node.end_lineno] = [f"{key} = {new!r}\n"]
    return "".join(lines)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(args.check != args.apply, "specify exactly one of --check or --apply")
    require(os.geteuid() != 0, "run as pi, not sudo")
    require(STAGE.is_dir() and not STAGE.is_symlink(), "stage not present")
    require(not SENTINEL.exists(), "already applied; do not silently repeat")
    for item in (FISC, PANEL, BACK, STATE, ENV_DROPIN):
        read_guarded(item)
    fiscal, panel, backend = read_guarded(FISC), read_guarded(PANEL), read_guarded(BACK)
    state, env = read_guarded(STATE), read_guarded(ENV_DROPIN)
    require("if allowed == 0:" in fiscal and "if allowed == 0:" in backend,
            "verified FURS gating differs")
    require("bp_sent=0" in state and "allowed=0" in state, "BP/FURS state not disabled")
    require(lit_value(panel, "PAYMENT_ENABLED")[1] is False, "POS unexpectedly enabled")
    require(lit_value(backend, "BACKEND_PANEL_ID_OVERRIDE")[1] == "Tropicarium",
            "backend panel ID differs")
    require(lit_value(backend, "BACKEND_PANEL_NAME_OVERRIDE")[1] == "Tropicarium",
            "backend display name differs")
    require("ConditionPathExists=/etc/wa-tropicarium-ready" in
            "\n".join(read_guarded(p) for p in ROOT.rglob("*")
                      if p.is_file() and p.suffix in (".service", ".conf")
                      and p.resolve().is_relative_to(STAGE.resolve())),
            "Tropicarium startup marker not present")

    # Retain hardware-specific door-swap imports. Rename nothing under live Orhideja.
    f = replace_top(fiscal, "JWS_HEADER", {})
    # Addresses belong to old BP; invalidate them until registered properly.
    for field in ("Street", "Community", "City"):
        pattern = rf'("{field}"\s*:\s*)(["\x27])Videm pri Ptuju\2'
        f, count = re.subn(pattern, rf'\1"UNCOMMISSIONED"', f)
        require(count <= 1, f"unexpected repeated fiscal address field: {field}")
    for key in ("BUSINESS_PREMISE_ID", "ELECTRONIC_DEVICE_ID", "TAX_NUMBER", "OPERATOR_TAX_NUMBER"):
        _, value = lit_value(f, key)
        require(value in ("", "UNREGISTERED", "UNSET", 0, "0", None),
                f"{key} is NOT an uncommissioned placeholder")
    b = replace_top(backend, "RECEIPT_PRINTER_ENABLED", False)
    updates = {
        "RECEIPT_PRINTER_TAX_NUMBER": "",
        "RECEIPT_PRINTER_BUSINESS_NAME": "Tropicarium - UNCOMMISSIONED",
        "RECEIPT_PRINTER_OPERATOR_NAME": "",
        "RECEIPT_PRINTER_ADDRESS_LINE": "",
        "RECEIPT_PRINTER_PREMISE_NAME": "Tropicarium - UNCOMMISSIONED",
        "RECEIPT_PRINTER_BUSINESS_PREMISE_ID": "",
    }
    for key, value in updates.items():
        b = replace_top(b, key, value, optional=(key in ("RECEIPT_PRINTER_PREMISE_NAME", "RECEIPT_PRINTER_BUSINESS_PREMISE_ID")))
    terms = {
        "TERMS_BODY_SI": "Tropicarium - priprava sistema. Nakupi trenutno niso omogočeni. Pogoji poslovanja bodo objavljeni pred zagonom.",
        "TERMS_BODY_EN": "Tropicarium - commissioning mode. Purchases are unavailable. Terms will be provided before launch.",
        "TERMS_BODY_DE": "Tropicarium - Inbetriebnahme. Käufe sind nicht möglich. Bedingungen folgen vor der Freigabe.",
        "TERMS_BODY_HR": "Tropicarium - priprema sustava. Kupnja nije omogućena. Uvjeti će biti objavljeni prije početka rada.",
    }
    p = panel
    for key, value in terms.items():
        p = replace_top(p, key, value)

    old_env = "/home/pi/.config/orhideja/inverter-udp-bridge.env"
    new_env = "/home/pi/.config/tropicarium/inverter-udp-bridge.env"
    require(env.count(old_env) == 1, "unexpected inverter drop-in path")
    e = env.replace(old_env, new_env)
    proposed = {FISC: f, PANEL: p, BACK: b, ENV_DROPIN: e}
    for path, text in proposed.items():
        if path.suffix == ".py":
            compile(text, str(path), "exec")
    # Explicit old identity is forbidden in active legal/receipt literals.
    for key in updates:
        if key in ("RECEIPT_PRINTER_PREMISE_NAME", "RECEIPT_PRINTER_BUSINESS_PREMISE_ID") and key not in backend:
            continue
        value = lit_value(b, key)[1]
        require("Orhideja" not in str(value) and "65704096" not in str(value)
                and "WAF260004" not in str(value), "legacy receipt identity retained")
    require("CVETLICARNA ORHIDEJA" not in f.upper() and "65704096" not in f,
            "legacy tax identity remains in fiscal code; manual review required")
    print("PASS: staged main ID Tropicarium; POS False; BP=0; FURS allowed=0")
    print("PASS: fiscal JWS header neutralized; legacy addresses invalidated")
    print("PASS: printing disabled and receipt/operator/terms identity neutralized")
    print("PASS: inverter service now references Tropicarium env path")
    print("PRESERVED: orhideja_door_swap module and implementation")
    print("HISTORICAL TELEMETRY:", "will be moved to backup" if TELEMETRY.exists() else "not found")
    if args.check:
        print("DRY RUN ONLY. NO FILES CHANGED. --apply to modify stage.")
        return
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    backup = STAGE / ("pre_finalizer_v2_" + stamp)
    require(not backup.exists(), "backup directory exists")
    backup.mkdir(mode=0o700)
    try:
        for path, new_text in proposed.items():
            dest = backup / path.relative_to(STAGE)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
        if TELEMETRY.exists():
            require(TELEMETRY.is_file() and not TELEMETRY.is_symlink(), "unsafe telemetry file")
            dest = backup / TELEMETRY.relative_to(STAGE)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(TELEMETRY, dest)
        for path, new_text in proposed.items():
            tmp = path.with_name(path.name + ".tropicarium-v2-tmp")
            with tmp.open("x", encoding="utf-8") as out:
                out.write(new_text)
            os.chmod(tmp, path.stat().st_mode & 0o777)
            os.replace(tmp, path)
        if TELEMETRY.exists():
            TELEMETRY.unlink()
        SENTINEL.write_text("Tropicarium staging finalizer V2 applied\n", encoding="utf-8")
    except BaseException:
        for path in proposed:
            dest = backup / path.relative_to(STAGE)
            if dest.exists():
                shutil.copy2(dest, path)
        if not TELEMETRY.exists():
            dest = backup / TELEMETRY.relative_to(STAGE)
            if dest.exists():
                shutil.copy2(dest, TELEMETRY)
        raise
    print("APPLIED TO STAGING ONLY:", STAGE)
    print("BACKUP:", backup)
    print("No services started. Orhideja unchanged.")
    print("WARNING: Not proof that all alternative fiscal/payment paths are disabled.")
    print("WARNING: Legal operator details and hardware need new-machine commissioning.")

if __name__ == "__main__":
    main()
