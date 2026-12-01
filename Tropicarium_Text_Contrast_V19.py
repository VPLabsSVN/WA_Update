#!/usr/bin/env python3
"""Tropicarium V19: darker Domov/Home text and higher-contrast input fields.

Run as pi (not sudo):
  python3 Tropicarium_Text_Contrast_V19.py --check
  python3 Tropicarium_Text_Contrast_V19.py --apply
  systemctl --user restart tropicarium-kiosk.service
  python3 Tropicarium_Text_Contrast_V19.py --status
  python3 Tropicarium_Text_Contrast_V19.py --rollback  # then restart kiosk

Only Panel.py and tropicarium_theme.py are changed. All new color roles
live in the central theme file. Passwords, background photos, ads service,
ESP32, POS, fiscalisation, layouts and other navigation labels are untouched.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import tempfile

ROOT = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL = ROOT / "Panel.py"
BACKEND = ROOT / "Panel_backend_merged.py"
THEME = ROOT / "tropicarium_theme.py"
FISCAL = ROOT / "Fiscalisation.py"
STATE = ROOT / "bp_sent.txt"
MARK = ROOT / ".tropicarium_v19_text_contrast.json"
PRIVATE = Path("/home/pi/.local/share/tropicarium-private/v19-theme-backups")
NEW_COLORS = {
    # Home/Domov label sits on a pale navigation button.
    "home_text": (0.105, 0.250, 0.105),
    # Dark, nearly opaque input fill gives white characters clear contrast.
    "input_fill": (0.018, 0.112, 0.042),
    "input_border": (0.485, 0.730, 0.320),
    "input_text": (0.975, 1.000, 0.955),
    "input_hint": (0.820, 0.920, 0.785),
}

def stop(why):
    raise SystemExit("STOP: " + why)

def require(condition, why):
    if not condition: stop(why)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def const(source, name):
    hits = [
        n.value for n in ast.parse(source).body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name) and t.id == name
    ]
    require(len(hits) == 1, "Expected exactly one top-level " + name)
    return ast.literal_eval(hits[0])

def safety():
    require(os.geteuid() != 0 and os.getuid() == pwd.getpwnam("pi").pw_uid,
            "Run as pi, without sudo")
    require(ROOT.is_dir() and not ROOT.is_symlink(),
            "Tropicarium app directory missing")
    for path in (PANEL, BACKEND, THEME, FISCAL, STATE):
        require(path.is_file() and not path.is_symlink(),
                "Missing/unexpected symlink: " + str(path))
    require((ROOT / ".tropicarium_v9_customer_grid_recursion").is_file(),
            "Verified Tropicarium V9 marker missing")
    require((ROOT / ".tropicarium_v18_theme_state.json").is_file(),
            "Centralized theme V18 not installed")
    p = PANEL.read_text(encoding="utf-8")
    b = BACKEND.read_text(encoding="utf-8")
    palette = THEME.read_text(encoding="utf-8")
    require("from tropicarium_theme import" in p,
            "Panel.py not importing the centralized theme")
    require("def tc_rgba(self," in p,
            "PanelApp palette helper missing")
    cfg = const(p, "PANEL_TYPE_CONFIGS")
    require(const(p, "PANEL_TYPE") == "F", "Main panel is not F")
    for module, expected in (("F", (10, 5, 5)), ("E", (9, 5, 4))):
        require(tuple(cfg[module][key] for key in
                      ("visible_items", "left_count", "right_count")) == expected,
                "Unexpected " + module + " layout")
    require(const(p, "PAYMENT_ENABLED") is False,
            "POS must remain disabled")
    require(const(b, "BACKEND_PANEL_ID_OVERRIDE") == "Tropicarium",
            "Wrong backend identity")
    require(const(b, "RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer enabled")
    require({"bp_sent=0", "allowed=0"} <=
            set(STATE.read_text(encoding="utf-8").splitlines()),
            "FURS registration enabled")
    require("Tropicarium fiscalisation disabled" in
            FISCAL.read_text(encoding="utf-8"),
            "FURS hard stop missing")
    return p, palette

def palette_change(source):
    tree = ast.parse(source)
    found = [
        n.value for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name) and t.id == "COLORS"
    ]
    require(len(found) == 1 and isinstance(found[0], ast.Dict),
            "Expected one COLORS dictionary in tropicarium_theme.py")
    d = found[0]
    existing = ast.literal_eval(d)
    require(isinstance(existing, dict), "COLORS is not a literal dictionary")
    require(not any(k in existing for k in NEW_COLORS),
            "A V19 color role already exists; inspect before modifying")
    lines = source.splitlines(keepends=True)
    closing = d.end_lineno - 1
    require(lines[closing].strip().startswith("}"),
            "Unexpected COLORS dictionary closing line")
    additions = (
        "    # V19 — nav text and high-contrast editable fields\n" +
        "".join("    " + repr(key) + ": " + repr(rgb) + ",\n"
                for key, rgb in NEW_COLORS.items())
    )
    lines.insert(closing, additions)
    result = "".join(lines)
    compile(result, str(THEME), "exec")
    changed = const(result, "COLORS")
    require(all(changed[k] == v for k, v in NEW_COLORS.items()),
            "Theme additions failed validation")
    return result

def class_section(source, name):
    tree = ast.parse(source)
    hits = [n for n in tree.body
            if isinstance(n, ast.ClassDef) and n.name == name]
    require(len(hits) == 1, "Expected one " + name + " class")
    return hits[0]

def update_input_class(source):
    cls = class_section(source, "RoundedTextInput")
    lines = source.splitlines(keepends=True)
    methods = [n for n in cls.body
               if isinstance(n, ast.FunctionDef) and
               n.name == "_refresh_visual_style"]
    require(len(methods) == 1,
            "RoundedTextInput._refresh_visual_style not found")
    meth = methods[0]
    # Replace ONLY the class-level input fill/border definitions.
    for property_name, color, alpha in (
        ("fill_rgba", "input_fill", "0.96"),
        ("border_rgba", "input_border", "0.97"),
    ):
        matches = [
            i for i in range(cls.lineno, meth.lineno - 1)
            if re.match(r"^\s+" + re.escape(property_name) +
                        r"\s*=\s*ListProperty\(", lines[i])
        ]
        require(len(matches) == 1,
                "Expected one RoundedTextInput." + property_name)
        i = matches[0]
        indent = re.match(r"^\s*", lines[i]).group()
        require(lines[i].rstrip().endswith(")"),
                "Unexpected multi-line " + property_name)
        lines[i] = (indent + property_name + " = ListProperty(list(tc_rgba('" +
                    color + "', " + alpha + ")))\n")

    # The app's own refresh routine previously forced WHITE text after
    # every focus/text change. Use explicit named colors there too.
    assignments = (
        ("white", "white = tc_rgba('input_text', 1.0)\n"),
        ("hint_white", "hint_white = tc_rgba('input_hint', 0.92)\n"),
    )
    for name, new_assignment in assignments:
        matches = [
            i for i in range(meth.lineno, meth.end_lineno)
            if re.match(r"^\s+" + re.escape(name) + r"\s*=", lines[i])
        ]
        require(len(matches) == 1,
                "_refresh_visual_style expected one " + name + " assignment")
        i = matches[0]
        old = lines[i].split("=", 1)[1].strip()
        require("tc_rgba" not in old,
                name + " was already themed; refuse duplicate V19")
        try:
            rgba = ast.literal_eval(old)
        except (ValueError, SyntaxError):
            stop("Unexpected " + name + " value; no changes made")
        require(isinstance(rgba, tuple) and len(rgba) == 4 and
                all(float(v) >= 0.7 for v in rgba[:3]),
                "Unexpected " + name + " color")
        indent = re.match(r"^\s*", lines[i]).group()
        lines[i] = indent + new_assignment
    return "".join(lines)

def replace_kv_rule(source, rule, processor):
    # Refuse to alter similarly named rules outside their own Kivy section.
    prefix = "\n<" + rule + ">:"
    require(source.count(prefix) == 1,
            "Expected one KV rule <" + rule + ">")
    start = source.index(prefix) + 1
    end = source.find("\n<", start + len(prefix))
    require(end > start,
            "Could not locate end of KV rule " + rule)
    original = source[start:end]
    revised = processor(original)
    require(original != revised,
            "No effective edits in KV rule " + rule)
    return source[:start] + revised + source[end:]

def update_home_label(section):
    # Only the NavIconButton's visible Label with text: root.text.
    # Preserve the Back and other labels' existing conditional colors.
    pat = re.compile(
        r"(?m)^(?P<i>[ \t]*)text:[ \t]*root\.text[ \t]*\r?\n"
        r"(?P<j>[ \t]*)color:[ \t]*(?P<value>[^\r\n]+)"
    )
    hits = list(pat.finditer(section))
    require(len(hits) == 1, "Expected one NavIconButton root.text Label")
    m = hits[0]
    expression = m.group("value")
    require("root.icon" in expression and "app.ICON_HOME" in expression
            and " else " in expression,
            "Expected Home-conditional navigation text color")
    require("home_text" not in expression, "Home label already customized")
    # Render only Home in dark forest-green. For other icons, use
    # exactly the previous expression, enclosed in parentheses.
    proposed = ("app.tc_rgba('home_text', 1.0)"
                " if root.icon == app.ICON_HOME else (" + expression + ")")
    return section[:m.start("value")] + proposed + section[m.end("value"):]

def update_input_kv(section):
    # Color changes restricted to <RoundedTextInput>; do not recolor
    # status labels or the built-in admin keypad.
    lines = section.splitlines(keepends=True)
    attrs = {
        "foreground_color": ("input_text", "1.0"),
        "disabled_foreground_color": ("input_text", "0.93"),
        "cursor_color": ("input_text", "1.0"),
        "hint_text_color": ("input_hint", "0.92"),
        "selection_color": ("input_border", "0.28"),
    }
    for key, (color, opacity) in attrs.items():
        found = [i for i, line in enumerate(lines)
                 if re.match(r"^    " + key + r"\s*:", line)]
        require(len(found) == 1,
                "Expected one KV <RoundedTextInput> " + key)
        i = found[0]
        lines[i] = ("    " + key + ": app.tc_rgba('" +
                    color + "', " + opacity + ")\n")
    return "".join(lines)

def panel_change(source):
    source = update_input_class(source)
    source = replace_kv_rule(source, "NavIconButton", update_home_label)
    source = replace_kv_rule(source, "RoundedTextInput", update_input_kv)
    compile(source, str(PANEL), "exec")
    require("app.tc_rgba('home_text'" in source, "Home label modification lost")
    require("tc_rgba('input_fill'" in source, "Input fill modification lost")
    return source

def atomic(path, data):
    require(path.is_file() and not path.is_symlink(),
            "Unsafe write target: " + str(path))
    st = path.stat()
    fd, temp = tempfile.mkstemp(prefix=".tropicarium_v19_", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp, stat.S_IMODE(st.st_mode))
        os.chown(temp, st.st_uid, st.st_gid)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def check():
    panel, theme = safety()
    require(not MARK.exists(), "V19 already applied; use --status")
    new_panel = panel_change(panel)
    new_theme = palette_change(theme)
    print("PASS: Tropicarium V19 source validates and compiles.")
    print("PASS: Home/Domov label now uses separate home_text palette role.")
    print("PASS: RoundedTextInput text/hints/cursor/fill/border have dedicated colors.")
    print("PASS: Dark input fill improves contrast behind white text.")
    print("PASS: F=5+5, E=5+4, POS off, FURS off, original ads untouched.")
    print("CHECK COMPLETE: no files changed.")
    return [(PANEL, panel.encode(), new_panel.encode()),
            (THEME, theme.encode(), new_theme.encode())]

def apply():
    work = check()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    directory = PRIVATE / stamp
    require(not directory.exists(), "Backup directory already exists")
    directory.mkdir(parents=True, mode=0o700)
    entries = {}
    written = []
    try:
        for path, old, updated in work:
            require(path.read_bytes() == old,
                    "File changed during validation: " + path.name)
            backup = directory / path.name
            backup.write_bytes(old)
            backup.chmod(0o600)
            entries[path.name] = {
                "backup": str(backup),
                "before_sha256": sha(old),
                "after_sha256": sha(updated),
            }
        for path, old, updated in work:
            atomic(path, updated)
            written.append((path, old))
        with MARK.open("x", encoding="utf-8") as file:
            json.dump(entries, file, indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        for path, old in reversed(written):
            atomic(path, old)
        if MARK.exists(): MARK.unlink()
        raise
    print("APPLIED: Tropicarium text contrast V19.")
    print("Edit named colors in:", THEME)
    print("Private backups:", directory)
    print("Restart kiosk: systemctl --user restart tropicarium-kiosk.service")
    print("Ads service and background images remain untouched.")

def status():
    safety()
    print("V19 installed:", MARK.is_file())
    if MARK.is_file():
        entries = json.loads(MARK.read_text(encoding="utf-8"))
        for name, info in entries.items():
            current = (ROOT / name).read_bytes()
            print(name, "matches installed V19:",
                  sha(current) == info["after_sha256"])
    print("Kiosk/ads services were not changed.")

def rollback():
    safety()
    require(MARK.is_file() and not MARK.is_symlink(), "V19 marker missing")
    entries = json.loads(MARK.read_text(encoding="utf-8"))
    for name in ("Panel.py", "tropicarium_theme.py"):
        require(name in entries, "Missing V19 backup record for " + name)
        meta = entries[name]
        path = ROOT / name
        backup = Path(meta["backup"])
        require(backup.parent.parent == PRIVATE and backup.is_file()
                and not backup.is_symlink(),
                "Unsafe backup path: " + str(backup))
        require(sha(path.read_bytes()) == meta["after_sha256"],
                name + " edited since V19; automatic rollback would erase edits")
        require(sha(backup.read_bytes()) == meta["before_sha256"],
                "Backup checksum mismatch")
    for name, meta in entries.items():
        atomic(ROOT / name, Path(meta["backup"]).read_bytes())
    MARK.unlink()
    print("ROLLED BACK only V19 text contrast changes.")
    print("Restart kiosk to apply rollback.")

def main():
    parser = argparse.ArgumentParser()
    opts = parser.add_mutually_exclusive_group(required=True)
    for flag in ("check", "apply", "status", "rollback"):
        opts.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if args.check: check()
    elif args.apply: apply()
    elif args.status: status()
    else: rollback()

if __name__ == "__main__":
    main()
