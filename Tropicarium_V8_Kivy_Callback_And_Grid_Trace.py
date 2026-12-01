#!/usr/bin/env python3
"""Tropicarium V8: repair missing Kivy callback alias and trace selection recursion.

Patch installed Tropicarium Panel_backend_merged.py ONLY. Does not launch app,
operate door, change backend credentials, enable POS/fiscal, or enable services.
--check performs all validations without writes; --apply creates backup.
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
BACK = APP / "Panel_backend_merged.py"
PANEL = APP / "Panel.py"
FISC = APP / "Fiscalisation.py"
STATE = APP / "bp_sent.txt"
MARK = APP / ".tropicarium_v8_callback_and_grid_trace"
ALIAS_MARK = "# TROPICARIUM_V8_CALLBACK_ALIAS"
TRACE_MARK = "# TROPICARIUM_V8_GRID_TRACE"

def fail(message):
    raise SystemExit("STOP: " + message)

def check(cond, message):
    if not cond:
        fail(message)

def constant(src, name):
    hits = [n for n in ast.parse(src).body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and t.id == name]
    check(len(hits) == 1, "Expected exactly one top-level " + name)
    return ast.literal_eval(hits[0].value)

def main_node(tree):
    matches = []
    for n in tree.body:
        if not (isinstance(n, ast.If) and isinstance(n.test, ast.Compare)):
            continue
        test = n.test
        if not (isinstance(test.left, ast.Name) and test.left.id == "__name__"
                and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                and len(test.comparators) == 1):
            continue
        try:
            if ast.literal_eval(test.comparators[0]) == "__main__":
                matches.append(n)
        except (ValueError, TypeError, SyntaxError):
            pass
    check(len(matches) == 1, "Expected one final __main__ entrypoint")
    return matches[0]

def find_grid_exception(tree, text):
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name == "_run_selection_refresh_safe"]
    check(len(funcs) == 1, "Expected one _run_selection_refresh_safe function")
    func = funcs[0]
    matches = []
    for handler in ast.walk(func):
        if not isinstance(handler, ast.ExceptHandler):
            continue
        for statement in handler.body:
            segment = ast.get_source_segment(text, statement) or ""
            if "[GRID SAFETY] selection refresh failed:" in segment:
                matches.append((handler,statement))
    check(len(matches) == 1, "Expected one GRID SAFETY exception print")
    return matches[0]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    check(args.check != args.apply, "Specify exactly one of --check or --apply")
    check(os.geteuid() != 0, "Run as pi, not sudo")
    check(APP.is_dir() and not APP.is_symlink(), "Tropicarium application directory missing")
    for p in (BACK,PANEL,FISC,STATE):
        check(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(APP.resolve()),
              "Missing or unsafe source file: " + str(p))
    check((APP/".tropicarium_v6_source_patched").is_file(), "V6 marker missing")
    check((APP/".tropicarium_kivy_label_padding_v7_4").is_file(), "V7.4 marker missing")
    check(not MARK.exists(), "V8 already installed")
    for unit in ("bouquetmat.service","bouquetmat-ads.service","inverter-udp-bridge.service"):
        result = subprocess.run(["systemctl","--user","is-active",unit],
                                text=True,capture_output=True, timeout=10)
        check(result.stdout.strip() not in ("active","activating","reloading"),
              "Service still running: " + unit)
    procs = subprocess.run(["ps","-eo","args="],text=True,capture_output=True,check=True,timeout=10)
    check(not any("bouquetmat_launcher.py" in line or "Panel_backend_merged.py" in line
                  for line in procs.stdout.splitlines()), "Kivy kiosk still running")

    back = BACK.read_text(encoding="utf-8")
    panel = PANEL.read_text(encoding="utf-8")
    fiscal = FISC.read_text(encoding="utf-8")
    state = set(STATE.read_text(encoding="utf-8").splitlines())
    check(ALIAS_MARK not in back and TRACE_MARK not in back, "V8 source change already present")
    check(constant(panel,"PANEL_TYPE") == "F", "Main module not F")
    layouts = constant(panel,"PANEL_TYPE_CONFIGS")
    check((layouts["E"]["visible_items"],layouts["E"]["left_count"],layouts["E"]["right_count"])==(9,5,4),"E layout mismatch")
    check((layouts["F"]["visible_items"],layouts["F"]["left_count"],layouts["F"]["right_count"])==(10,5,5),"F layout mismatch")
    check(constant(panel,"PAYMENT_ENABLED") is False,"POS enabled")
    check(constant(back,"RECEIPT_PRINTER_ENABLED") is False, "Printer enabled")
    check(constant(back,"BACKEND_PANEL_ID_OVERRIDE") == "Tropicarium", "Backend ID differs")
    check({"bp_sent=0","allowed=0"} <= state, "FURS flags enabled")
    check("Tropicarium fiscalisation disabled" in fiscal, "Fiscal guard missing")

    tree = ast.parse(back)
    entry = main_node(tree)
    check(entry.end_lineno == len(back.splitlines()) or
          not any(line.strip() for line in back.splitlines()[entry.end_lineno:]),
          "Entrypoint not last; inspect V6 launch ordering")
    definitions = [n for n in tree.body if isinstance(n,ast.FunctionDef)
                   and n.name == "_refresh_header_right_info_tulipan"]
    check(len(definitions)==1, "Expected one inherited brand callback")
    check(definitions[0].lineno < entry.lineno, "Callback defined after Kivy run")
    check("_refresh_header_right_info_tulipan" in back, "Callback missing")

    handler, printer = find_grid_exception(tree,back)
    check(handler.name == "exc", "GRID SAFETY exception name changed")
    print("PASS: found swallowed GRID SAFETY exception at line",printer.lineno)
    print("PASS: found Kivy callback function at line",definitions[0].lineno)
    lines = back.splitlines(keepends=True)
    trace = [
        "        "+TRACE_MARK+"\n",
        "        if getattr(self, '_tropicarium_v8_grid_trace_count', 0) < 2:\n",
        "            self._tropicarium_v8_grid_trace_count = getattr(self, '_tropicarium_v8_grid_trace_count', 0) + 1\n",
        "            print('[TROPICARIUM V8 GRID TRACE]\\\\n' + __import__('traceback').format_exc(limit=45), flush=True)\n",
    ]
    alias = [
        "\n"+ALIAS_MARK+"\n",
        "# Kivy Clock.WeakMethod resolves a callback via the original function name.\n",
        "# The inherited name was changed by a late method assignment.\n",
        "base.PanelApp._refresh_header_right_info_tulipan = _refresh_header_right_info_tulipan\n",
        "PanelBackendReservationApp._refresh_header_right_info_tulipan = _refresh_header_right_info_tulipan\n",
        "\n",
    ]
    # Insert from bottom up to preserve source-line offsets.
    check(printer.end_lineno < entry.lineno, "Grid safety handler unexpectedly after app start")
    lines[entry.lineno-1:entry.lineno-1] = alias
    lines[printer.end_lineno:printer.end_lineno] = trace
    revised="".join(lines)
    compile(revised,str(BACK),"exec")
    newtree=ast.parse(revised)
    check(main_node(newtree).end_lineno==len(revised.splitlines()),"Final app entrypoint shifted unexpectedly")
    check(revised.count(ALIAS_MARK)==1 and revised.count(TRACE_MARK)==1, "Marker collision")
    print("PASS: header callback alias registered before app startup")
    print("PASS: first two swallowed recursion failures will include traceback")
    print("PASS: E/F, backend, relay, POS, fiscal and other UI functions untouched")
    print("PASS: Python source compiles")
    if args.check:
        print("DRY RUN ONLY: no files modified, no kiosk launched")
        return
    backup=APP/("Panel_backend_before_Tropicarium_V8_"+datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")+".py")
    check(not backup.exists(), "Backup name collision")
    shutil.copy2(BACK,backup)
    temp=BACK.with_name(BACK.name+".tropicarium_v8_tmp")
    try:
        with temp.open("x", encoding="utf-8") as fh: fh.write(revised)
        os.chmod(temp,BACK.stat().st_mode & 0o777)
        os.replace(temp,BACK)
        MARK.write_text("Callback alias and grid traceback added; no other runtime changes\n",encoding="utf-8")
    finally:
        if temp.exists(): temp.unlink()
    print("APPLIED: Tropicarium Panel_backend_merged.py only")
    print("BACKUP:",backup)
    print("No services started. Orhideja unchanged.")

if __name__=="__main__":
    main()
