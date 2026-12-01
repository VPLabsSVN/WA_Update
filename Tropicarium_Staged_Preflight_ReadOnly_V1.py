#!/usr/bin/env python3
"""Read-only Tropicarium staged-configuration preflight. Does not launch anything."""
import ast
import re
import sys
from pathlib import Path

STAGE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/home/pi/.tropicarium-stage-gqj7l2co")
errors = []
warnings = []

def record(ok, message):
    print(("PASS" if ok else "FAIL") + ": " + message)
    if not ok:
        errors.append(message)

def locate(name):
    files = [p for p in STAGE.rglob(name) if p.is_file() and not p.is_symlink() and p.parent.name == "Fis"]
    record(len(files) == 1, f"exactly one active Fis/{name} ({len(files)} found)")
    return files[0] if len(files) == 1 else None

def vals(path):
    if path is None:
        return {}, ""
    source = path.read_text(encoding="utf-8")
    compile(source, str(path), "exec")  # syntax check, not execution
    values = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
            expr = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            expr = node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                try:
                    value = ast.literal_eval(expr)
                except (ValueError, TypeError, SyntaxError):
                    value = "<dynamic>"
                values.setdefault(target.id, []).append(value)
    return values, source

def single(values, key):
    x = values.get(key, [])
    return x[0] if len(x) == 1 else "<absent or multiple>"

print("=== TROPICARIUM READ-ONLY STAGING CHECK ===")
print("Stage:", STAGE)
if not STAGE.is_dir() or STAGE.is_symlink():
    sys.exit("STOP: stage does not exist or is a symlink")
try:
    panel = locate("Panel.py")
    backend = locate("Panel_backend_merged.py")
    fiscal = locate("Fiscalisation.py")
    state = locate("bp_sent.txt")
    launcher = locate("bouquetmat_launcher.py")
    for p in (launcher,):
        if p:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
            record(True, "launcher Python syntax")
    p, psrc = vals(panel)
    b, bsrc = vals(backend)
    f, fsrc = vals(fiscal)
except (SyntaxError, UnicodeError, OSError) as exc:
    sys.exit(f"STOP: cannot analyze staged files: {type(exc).__name__}: {exc}")

if panel and backend:
    record(single(b, "BACKEND_PANEL_ID_OVERRIDE") == "Tropicarium", "main WAC panel ID is Tropicarium")
    record(single(b, "BACKEND_PANEL_NAME_OVERRIDE") == "Tropicarium", "WAC panel display name is Tropicarium")
    if "BACKEND_PANEL_ID_OVERRIDE" in p:
        record(single(p, "BACKEND_PANEL_ID_OVERRIDE") == "Tropicarium", "optional main panel ID matches")
    record(single(p, "PAYMENT_ENABLED") is False, "POS is disabled")
    record(single(p, "PAYMENT_POS_ID") in ("", None), "POS terminal ID is empty")
    record(single(p, "PAYMENT_TERMINAL_IP") in ("127.0.0.1", "", None), "POS IP is isolated")
    record(single(p, "PANEL_TYPE") == "A", "main hardware panel remains type A")

if state:
    lines = state.read_text(encoding="utf-8").splitlines()
    kv = dict(line.split("=", 1) for line in lines if line.count("=") == 1)
    record(kv.get("bp_sent") == "0", "BP registration is unset")
    record(kv.get("allowed") == "0", "FURS transaction gate is disabled")

if fiscal:
    record(bool(re.search(r"if\s+allowed\s*==\s*0\s*:", fsrc)),
           "fiscalization implementation checks disabled gate")
    for key in ("BUSINESS_PREMISE_ID", "ELECTRONIC_DEVICE_ID", "TAX_NUMBER", "OPERATOR_TAX_NUMBER"):
        if key in f:
            v = single(f, key)
            record(v in ("", None, "UNCOMMISSIONED", "DISABLED", "TBD"),
                   f"fiscal identifier {key} is uncommissioned (value never printed)")
if backend:
    record(bool(re.search(r"if\s+allowed\s*==\s*0\s*:", bsrc)),
           "backend code checks disabled fiscalization gate")

print("\n=== OLD ORHIDEJA IDENTIFIERS (paths and line numbers only) ===")
needles = ("Orhideja", "orhideja", "wa-third", "Videm pri Ptuju",
           "WAF260004", "25687620", "65704096")
scan = []
for pth in STAGE.rglob("*"):
    if pth.is_file() and not pth.is_symlink() and pth.suffix in (".py", ".env", ".service", ".conf", ".sh", ".json"):
        if "venv" not in pth.parts:
            scan.append(pth)
hits = 0
for path in scan:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        warnings.append("Unreadable staged source: " + str(path.relative_to(STAGE)))
        continue
    for i, line in enumerate(lines, 1):
        terms = [t for t in needles if t in line]
        if terms:
            hits += 1
            if hits <= 80:
                print(f"REVIEW {path.relative_to(STAGE)}:{i} — {','.join(terms)}")
            if path in (panel, backend, fiscal):
                errors.append(f"Old ID/identity in active {path.name}:{i} (could be a comment)")
            else:
                warnings.append(f"Legacy reference in {path.relative_to(STAGE)}:{i}")
if hits > 80:
    warnings.append(f"{hits} total old-identity matches; output capped at 80")
if not hits:
    print("No legacy names or known Orhideja payment/fiscal IDs found.")

print("\n=== STAGED SERVICE GUARD ===")
service_parts = [path for path in STAGE.rglob("*") if path.is_file() and not path.is_symlink() and (path.name.endswith(".service") or path.name.endswith(".conf"))]
if service_parts:
    config = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in service_parts)
    record("/etc/wa-tropicarium-ready" in config, "Tropicarium commissioning guard configured")
    record("/etc/wa-third-production-ready" not in config, "Orhideja commissioning marker not reused")
else:
    warnings.append("No staged systemd units found; service guard must be reviewed before enabling")
for unit in ("bouquetmat.service", "inverter-udp-bridge.service", "bouquetmat-ads.service"):
    if not any(path.name == unit for path in service_parts):
        warnings.append(f"Missing staged unit {unit}; review before startup")

print("\n=== SUMMARY ===")
print("FAILURES:", len(errors), "| WARNINGS:", len(warnings))
for msg in errors[:40]:
    print("FAIL:", msg)
for msg in warnings[:40]:
    print("WARN:", msg)
print("READ ONLY. NO SERVICE STARTED. NO CONFIGURATION CHANGED.")
print("Even with zero failures, physical hardware/backend and all operational paths still need commissioning.")
sys.exit(1 if errors else 0)
