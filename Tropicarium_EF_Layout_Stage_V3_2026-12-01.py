#!/usr/bin/env python3
"""Stage-only Tropicarium E/F layout configuration (never touches live Orhideja).

Type E: 5 left + 4 right (9 logical item IDs)
Type F: 5 left + 5 right (10 logical item IDs)
Does NOT modify wiring, door-swap hooks, sold status, services, BP, POS, or FURS.
Use --check, then --apply only on the NEW Tropicarium Pi.
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import sys

STAGE = Path("/home/pi/tropicarium_stage")
FILE = STAGE / "snapshot/Main_program/Fis/Panel.py"
SENTINEL = STAGE / ".tropicarium-ef-layout-v3"
LAYOUT = {
    "E": {"visible_items": 9, "left_count": 5, "right_count": 4,
          "left_cols": 1, "right_cols": 1, "left_rows": 5, "right_rows": 4},
    "F": {"visible_items": 10, "left_count": 5, "right_count": 5,
          "left_cols": 1, "right_cols": 1, "left_rows": 5, "right_rows": 5},
}

def stop(msg):
    raise SystemExit("STOP: " + msg)

def assignment(tree, name):
    hits = [
        n for n in tree.body
        if isinstance(n, ast.Assign)
        and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name)
        and n.targets[0].id == name
    ]
    if len(hits) != 1:
        stop(f"expected exactly one simple top-level {name} assignment; got {len(hits)}")
    return hits[0]

def get_config(source):
    tree = ast.parse(source)
    t = assignment(tree, "PANEL_TYPE")
    c = assignment(tree, "PANEL_TYPE_CONFIGS")
    try:
        initial_type = ast.literal_eval(t.value)
        configs = ast.literal_eval(c.value)
    except (ValueError, SyntaxError):
        stop("panel type or config dictionary is dynamic, not patchable safely")
    if not isinstance(configs, dict) or not isinstance(initial_type, str):
        stop("unexpected PANEL_TYPE_CONFIGS or PANEL_TYPE value")
    return t, c, initial_type, configs

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.check == args.apply:
        stop("specify exactly one of --check or --apply")
    if os.geteuid() == 0:
        stop("run as pi, not sudo")
    if not STAGE.is_dir() or STAGE.is_symlink() or not FILE.is_file() or FILE.is_symlink():
        stop("expected separate Tropicarium staging tree is missing/unsafe")
    if not FILE.resolve().is_relative_to(STAGE.resolve()):
        stop("Panel.py escapes stage")
    if SENTINEL.exists():
        stop("patch already applied; inspect instead of applying twice")
    source = FILE.read_text(encoding="utf-8")
    node_type, node_cfg, initial_type, configs = get_config(source)
    if initial_type not in ("A", "F"):
        stop(f"unexpected main panel type {initial_type!r}")
    if not {"A", "B", "C", "D"}.issubset(configs):
        stop("expected A/B/C/D layout baseline missing")
    for name in ("E", "F"):
        if name in configs and configs[name] != LAYOUT[name]:
            stop(f"existing {name} layout differs from desired: manual review required")
    if any(name in configs for name in ("E", "F")) and not all(
        name in configs for name in ("E", "F")
    ):
        stop("one E/F layout already exists: manual review")
    lines = source.splitlines(keepends=True)
    closing = lines[node_cfg.end_lineno - 1]
    if closing.strip() != "}" or not isinstance(node_cfg.value, ast.Dict):
        stop("PANEL_TYPE_CONFIGS closing brace not on its own line")
    if lines[node_cfg.end_lineno - 2].rstrip()[-1:] != ",":
        stop("last existing module config entry requires a trailing comma")
    added = []
    for name in ("E", "F"):
        if name not in configs:
            data = LAYOUT[name]
            pairs = ", ".join(f'"{key}": {value}' for key, value in data.items())
            added.append(f'    "{name}": {{{pairs}}},\n')
    if added:
        lines[node_cfg.end_lineno-1:node_cfg.end_lineno-1] = added
    # Change main PANEL_TYPE via a safe exact line match; compensate for insertions
    # only if the assignment occurs after the dict (normally it precedes the dict).
    index = node_type.lineno - 1
    if node_type.lineno > node_cfg.end_lineno:
        index += len(added)
    line = lines[index]
    new_line, count = re.subn(
        r"^(\s*PANEL_TYPE\s*=\s*)(['\"])A\2",
        r"\g<1>'F'",
        line, count=1
    ) if initial_type == "A" else (line, 1)
    if count != 1:
        stop("cannot safely find PANEL_TYPE = 'A' line")
    lines[index] = new_line
    updated = "".join(lines)
    compile(updated, str(FILE), "exec")
    new_t, new_c, main_type, new_configs = get_config(updated)
    if main_type != "F":
        stop("post-patch main panel type is not F")
    for name in ("E", "F"):
        if new_configs.get(name) != LAYOUT[name]:
            stop(f"post-patch {name} grid differs")
    for name, old in configs.items():
        if new_configs.get(name) != old:
            stop(f"unrelated {name} layout changed")
    print("PASS: Tropicarium main panel type F")
    print("PASS: E = 5+4 (9 slots), F = 5+5 (10 slots)")
    print("PASS: original A/B/C/D and R1/R2/R3 layouts preserved")
    print("PASS: revised Python syntax compiles")
    print("NOTE: Orhideja 4/7 swap is still present and must be removed separately")
    if args.check:
        print("DRY RUN ONLY. No staged files modified. --apply to modify stage.")
        return
    backup = STAGE / ("Panel_before_Tropicarium_EF_V3_" +
                      datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ") + ".py")
    if backup.exists():
        stop("timestamped backup path already exists")
    shutil.copy2(FILE, backup)
    temp = FILE.with_name(FILE.name + ".tropicarium_ef_v3_tmp")
    try:
        with temp.open("x", encoding="utf-8") as f:
            f.write(updated)
        os.chmod(temp, FILE.stat().st_mode & 0o777)
        os.replace(temp, FILE)
        SENTINEL.write_text("E/F layout V3 staging-only\n", encoding="utf-8")
    finally:
        if temp.exists():
            temp.unlink()
    print("APPLIED: staged Panel.py only.")
    print("BACKUP:", backup)
    print("NO SERVICES INSTALLED/STARTED. No changes to Orhideja.")
    print("DO NOT START KIOSK until door-swap hooks are removed and sold status validated.")

if __name__ == "__main__":
    main()
