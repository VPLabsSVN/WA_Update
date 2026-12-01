#!/usr/bin/env python3
"""Tropicarium V11: rotate ONLY the hardcoded waservis login PBKDF2 hash.

Run on the NEW Tropicarium Raspberry Pi:
    python3 Tropicarium_Hardcoded_Login_Rotation_V11.py --check
    python3 Tropicarium_Hardcoded_Login_Rotation_V11.py --apply

The current and new passwords are entered privately using getpass. No actual
password, salt, hash, admin_accounts.txt, or machine secret is stored here.
DO NOT run on Orhideja. This script never starts services or opens doors.
"""
import argparse
import ast
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL = APP / "Panel.py"
BACK = APP / "Panel_backend_merged.py"
STATE = APP / "bp_sent.txt"

def stop(msg):
    raise SystemExit("STOP: " + msg)

def require(condition, msg):
    if not condition:
        stop(msg)

def inspect_login(source):
    tree = ast.parse(source)
    matches = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.If)
        and isinstance(n.test, ast.Compare)
        and isinstance(n.test.left, ast.Name)
        and n.test.left.id == "entered_user"
        and len(n.test.ops) == 1
        and isinstance(n.test.ops[0], ast.Eq)
        and len(n.test.comparators) == 1
        and isinstance(n.test.comparators[0], ast.Constant)
        and n.test.comparators[0].value == "waservis"
    ]
    require(len(matches) == 1, "Expected exactly one hardcoded waservis login branch")
    branch = matches[0]

    def assign(name):
        found = [n.value for n in branch.body
                 if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)]
        require(len(found) == 1, "Expected exactly one " + name + " assignment")
        return found[0]

    def hex_literal(name):
        expr = assign(name)
        require(isinstance(expr, ast.Call)
                and isinstance(expr.func, ast.Attribute)
                and isinstance(expr.func.value, ast.Name)
                and expr.func.value.id == "bytes"
                and expr.func.attr == "fromhex"
                and len(expr.args) == 1 and not expr.keywords
                and isinstance(expr.args[0], ast.Constant)
                and isinstance(expr.args[0].value, str),
                name + " is not a bytes.fromhex literal")
        literal = expr.args[0]
        return bytes.fromhex(literal.value), literal

    salt, salt_node = hex_literal("salt")
    expected, expected_node = hex_literal("expected")
    require(12 <= len(salt) <= 128 and 16 <= len(expected) <= 128,
            "Unexpected hash/salt length")

    actual = assign("actual")
    require(isinstance(actual, ast.Call)
            and isinstance(actual.func, ast.Attribute)
            and isinstance(actual.func.value, ast.Name)
            and actual.func.value.id == "hashlib"
            and actual.func.attr == "pbkdf2_hmac"
            and len(actual.args) == 4 and not actual.keywords,
            "Unexpected password hashing format")
    algorithm = ast.literal_eval(actual.args[0])
    iterations = ast.literal_eval(actual.args[3])
    require(algorithm in ("sha256", "sha512")
            and isinstance(iterations, int) and 1000 <= iterations <= 10000000,
            "Unexpected PBKDF2 parameters")
    passarg = actual.args[1]
    require(isinstance(passarg, ast.Call)
            and isinstance(passarg.func, ast.Attribute)
            and passarg.func.attr == "encode"
            and isinstance(passarg.func.value, ast.Name)
            and passarg.func.value.id == "entered_password"
            and len(passarg.args) <= 1 and not passarg.keywords,
            "Unexpected password encoding")
    if passarg.args:
        require(ast.literal_eval(passarg.args[0]).lower().replace("-", "") == "utf8",
                "Unexpected password text encoding")
    require(isinstance(actual.args[2], ast.Name) and actual.args[2].id == "salt",
            "Unexpected salt reference")
    require(any(isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "hmac"
                and n.func.attr == "compare_digest"
                for n in ast.walk(branch)),
            "Constant-time hash comparison not found")
    return salt, expected, salt_node, expected_node, algorithm, iterations

def replace_hash(source, replacement):
    lines = source.splitlines(keepends=True)
    for node, new_hex in replacement:
        require(node.lineno == node.end_lineno, "Unexpected multiline hex value")
        i = node.lineno - 1
        current = lines[i]
        start, end = node.col_offset, node.end_col_offset
        require(ast.literal_eval(current[start:end]) == node.value,
                "Source position mismatch")
        lines[i] = current[:start] + repr(new_hex) + current[end:]
    updated = "".join(lines)
    require(updated != source, "No changes proposed")
    compile(updated, str(PANEL), "exec")
    return updated

def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--apply", action="store_true")
    opts = parser.parse_args()
    require(os.geteuid() != 0, "Run as pi (not sudo)")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium standard installation not present")
    for path in (PANEL, BACK, STATE):
        require(path.is_file() and not path.is_symlink()
                and path.resolve().is_relative_to(APP.resolve()),
                "Missing or unsafe installation file: " + str(path))
    require((APP / ".tropicarium_v9_customer_grid_recursion").is_file(),
            "Tropicarium V9 marker missing")
    source = PANEL.read_text(encoding="utf-8")
    backend = BACK.read_text(encoding="utf-8")
    require("PAYMENT_ENABLED = False" in source,
            "Payment disabled gate missing")
    require("BACKEND_PANEL_ID_OVERRIDE = 'Tropicarium'" in backend,
            "Backend identity not Tropicarium")
    require({"bp_sent=0", "allowed=0"} <= set(STATE.read_text().splitlines()),
            "Fiscalization state not disabled")
    salt, expected, salt_node, expected_node, algorithm, iterations = inspect_login(source)
    print("PASS: Tropicarium hardcoded service account found")
    print("PASS: PBKDF2 with constant-time verification")
    print("PASS: Payments disabled and backend identity Tropicarium")
    print("PASS: Will NOT modify admin_accounts.txt or other machines")
    if opts.check:
        print("DRY RUN ONLY: no file changed")
        return

    for unit in ("bouquetmat.service", "bouquetmat-ads.service"):
        result = subprocess.run(["systemctl", "--user", "is-active", unit],
                                capture_output=True, text=True, timeout=10)
        require(result.stdout.strip() not in ("active", "activating", "reloading"),
                unit + " is running; stop the kiosk first")
    result = subprocess.run(["ps", "-eo", "args="], capture_output=True,
                            text=True, check=True, timeout=10)
    require(not any("bouquetmat_launcher.py" in line or "Panel_backend_merged.py" in line
                    for line in result.stdout.splitlines()),
            "Kiosk process still running; stop it with Ctrl+C")

    old = getpass.getpass("Current hardcoded waservis password: ")
    computed = hashlib.pbkdf2_hmac(algorithm, old.encode("utf-8"),
                                   salt, iterations, dklen=len(expected))
    require(hmac.compare_digest(computed, expected),
            "Current hardcoded password incorrect; nothing changed")

    new = getpass.getpass("New hardcoded waservis password: ")
    repeat = getpass.getpass("Repeat new password: ")
    require(new == repeat and new != old and len(new) >= 4
            and new.strip() == new,
            "New password must match, differ, contain at least 4 characters and have no surrounding whitespace")
    if len(new) < 12:
        print("WARNING: short PIN is unsafe for production. Rotate to a long password later.")

    new_salt = secrets.token_bytes(max(16, len(salt)))
    new_hash = hashlib.pbkdf2_hmac(algorithm, new.encode("utf-8"),
                                  new_salt, iterations, dklen=len(expected))
    updated = replace_hash(source, (
        (salt_node, new_salt.hex()),
        (expected_node, new_hash.hex()),
    ))
    again = inspect_login(updated)
    require(hmac.compare_digest(hashlib.pbkdf2_hmac(
                again[4], new.encode("utf-8"), again[0], again[5], dklen=len(again[1])),
            again[1]), "New hash verification failed")
    require(not hmac.compare_digest(hashlib.pbkdf2_hmac(
                again[4], old.encode("utf-8"), again[0], again[5], dklen=len(again[1])),
            again[1]), "Old password would still work; aborting")

    backup = APP / ("Panel_before_hardcoded_password_rotation_"
                    + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ") + ".bak")
    require(not backup.exists(), "Backup name already exists")
    shutil.copy2(PANEL, backup)
    backup.chmod(0o600)
    fd, tmp = tempfile.mkstemp(prefix=".Panel_v11_", dir=APP)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(updated)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(tmp, PANEL.stat().st_mode & 0o777)
        os.chown(tmp, PANEL.stat().st_uid, PANEL.stat().st_gid)
        os.replace(tmp, PANEL)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print("PASS: Hardcoded waservis password rotated; previous password rejected")
    print("Private local backup:", backup)
    print("admin_accounts.txt, customer layout, POS/FURS and ESP32 unchanged")
    print("Restart the kiosk to load the new password")

if __name__ == "__main__":
    main()
