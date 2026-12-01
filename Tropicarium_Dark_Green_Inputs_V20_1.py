#!/usr/bin/env python3
"""Tropicarium V20.1 — dark forest-green text input backgrounds and borders.

One-time, reversible local Pi update. ALL files are downloaded from GitHub.
Run as pi (not sudo):
  python3 /home/pi/Tropicarium_Dark_Green_Inputs_V20_1.py --check
  python3 /home/pi/Tropicarium_Dark_Green_Inputs_V20_1.py --apply
  systemctl --user restart tropicarium-kiosk.service
  python3 /home/pi/Tropicarium_Dark_Green_Inputs_V20_1.py --status
  python3 /home/pi/Tropicarium_Dark_Green_Inputs_V20_1.py --rollback

This fixes BOTH the palette and the explicit username/password field overrides
(including the post-login refresh) left by earlier implementations.
No service or firmware touched; POS/FURS remain disabled; preserves login
passwords/hashes, screen layout, admin keypad and ads.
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

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL = APP/"Panel.py"
BACKEND = APP/"Panel_backend_merged.py"
THEME = APP/"tropicarium_theme.py"
FISCAL = APP/"Fiscalisation.py"
STATE = APP/"bp_sent.txt"
MARK = APP/".tropicarium_v20_1_dark_green_inputs.json"
PRIVATE = Path("/home/pi/.local/share/tropicarium-private/v20_1-input-backups")

# Normalized RGB. Edit after installing directly in tropicarium_theme.py.
# #072510 — forest-green background, #296334 — muted green outline.
INPUT_FILL = (0.025, 0.145, 0.060)
INPUT_BORDER = (0.160, 0.390, 0.205)
ORIGINAL_FILL = (0.20, 0.33, 0.23, 0.84)
ORIGINAL_BORDER = (0.80, 0.76, 0.71, 0.95)

def stop(why):
    raise SystemExit("STOP: "+why)

def require(condition,why):
    if not condition:stop(why)

def digest(data):
    return hashlib.sha256(data).hexdigest()

def const(code,key):
    nodes=[node.value for node in ast.parse(code).body
           if isinstance(node,ast.Assign)
           for target in node.targets
           if isinstance(target,ast.Name) and target.id==key]
    require(len(nodes)==1,"Expected one top-level constant "+key)
    return ast.literal_eval(nodes[0])

def safety():
    require(os.geteuid()!=0 and os.getuid()==pwd.getpwnam("pi").pw_uid,
            "Run as user pi (without sudo)")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium application directory not found")
    for p in (PANEL,BACKEND,THEME,FISCAL,STATE):
        require(p.is_file() and not p.is_symlink(),
                "Missing/unsafe source file: "+str(p))
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Known working Tropicarium V9 grid marker missing")
    require((APP/".tropicarium_v18_theme_state.json").is_file(),
            "V18 centralized color theme missing")
    require((APP/".tropicarium_v19_text_contrast.json").is_file(),
            "V19 input-text contrast patch missing. Apply V19 before V20.")
    p=PANEL.read_text(encoding="utf-8")
    b=BACKEND.read_text(encoding="utf-8")
    theme=THEME.read_text(encoding="utf-8")
    cfg=const(p,"PANEL_TYPE_CONFIGS")
    require(const(p,"PANEL_TYPE")=="F", "Main module no longer F")
    for module,expected in (("F",(10,5,5)),("E",(9,5,4))):
        require(tuple(cfg[module][k] for k in ("visible_items","left_count","right_count"))==expected,
                "Unexpected "+module+" module layout")
    require(const(p,"PAYMENT_ENABLED") is False,
            "Payment enabled; abort")
    require(const(b,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Wrong backend identity; this must not touch Orhideja")
    require(const(b,"RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer enabled; abort")
    require({"bp_sent=0","allowed=0"} <=
            set(STATE.read_text(encoding="utf-8").splitlines()),
            "FURS/BP state not disabled")
    require("Tropicarium fiscalisation disabled" in
            FISCAL.read_text(encoding="utf-8"),
            "FURS fail-closed guard missing")
    require("from tropicarium_theme import" in p and
            "tc_rgba('input_fill'" in p and "tc_rgba('input_border'" in p,
            "Panel.py does not have V19 color integration")
    require("app.tc_rgba('home_text'" in p,
            "V19 Home label theme missing")
    for k in ("input_fill","input_border","input_text","input_hint","home_text"):
        require(k in const(theme,"COLORS"),
                "V19 palette missing role: "+k)
    return p,theme

def palette_change(source):
    colors=const(source,"COLORS")
    result=source.splitlines(keepends=True)
    for name,value in (("input_fill",INPUT_FILL),("input_border",INPUT_BORDER)):
        expected=colors[name]
        require(isinstance(expected,(list,tuple)) and len(expected)==3,
                "Expected RGB triplet for "+name)
        found=[]
        pat=re.compile(r'^([ \t]*)(["\'])'+re.escape(name)+
                       r'\2:[ \t]*(\([^)]*\))[ \t]*,?[ \t]*\r?\n?$')
        for idx,line in enumerate(result):
            m=pat.match(line)
            if m:
                require(tuple(ast.literal_eval(m.group(3)))==tuple(expected),
                        "Palette text mismatch for "+name)
                found.append((idx,m))
        require(len(found)==1,"Expected exactly one theme entry "+name)
        idx,m=found[0]
        result[idx]=(m.group(1)+m.group(2)+name+m.group(2)+": "
                     +repr(value)+",\n")
    output="".join(result)
    compile(output,str(THEME),"exec")
    new=const(output,"COLORS")
    require(tuple(new["input_fill"])==INPUT_FILL and
            tuple(new["input_border"])==INPUT_BORDER,
            "Palette update did not persist")
    for key in ("input_text","input_hint","home_text","accent_border"):
        require(new[key]==colors[key],
                "Unintended palette modification: "+key)
    return output

def rgb4_literal(expr):
    try:
        value=ast.literal_eval(expr.strip())
    except (ValueError,SyntaxError):
        return None
    if isinstance(value,(tuple,list)) and len(value)==4:
        return tuple(float(x) for x in value)
    return None

def panel_change(source):
    # V20.1: input widget styling may have been modified by V18/V19.
    # Do NOT expect exactly two old-color fields. Inspect whichever input
    # overrides are actually present, without touching unrelated controls.
    lines=source.splitlines(keepends=True)
    counts={"input KV fill/border overrides":0,
            "input runtime fill/border resets":0}

    # Locate Kivy instance declarations by indentation rather than guessing
    # the number of username/password fields or their old RGB values.
    marker=re.compile(r"^(?P<i>[ \t]+)RoundedTextInput:[ \t]*\r?\n?$")
    prop=re.compile(r"^(?P<i>[ \t]+)(?P<prop>fill_rgba|border_rgba)"
                    r":[ \t]*(?P<expr>[^\r\n]+)")
    for i,line in enumerate(lines):
        match=marker.match(line)
        if not match:continue
        depth=len(match.group("i"))
        j=i+1
        while j<len(lines):
            row=lines[j]
            if row.strip() and not row.lstrip().startswith("#"):
                row_depth=len(row)-len(row.lstrip(" \t"))
                if row_depth<=depth:break
            j+=1
        for n in range(i+1,j):
            m=prop.match(lines[n])
            if not m:continue
            if len(m.group("i"))!=depth+4:continue
            key=m.group("prop")
            old=m.group("expr").strip()
            new=("app.tc_rgba('input_fill', 0.98)" if key=="fill_rgba"
                 else "app.tc_rgba('input_border', 0.96)")
            if old==new:continue
            # Only replace literal colors or previous central-theme calls.
            try:
                value=ast.literal_eval(old)
            except (ValueError,SyntaxError):
                value=None
            literal=isinstance(value,(tuple,list)) and len(value)==4
            central=re.fullmatch(
                r"app\.tc_rgba\(['\"][a-z_]+['\"],\s*[0-9.]+\)",old)
            require(literal or bool(central),
                    "Unexpected input color at line "+str(n+1)+
                    "; refusing broad replacement")
            lines[n]=m.group("i")+key+": "+new+"\n"
            counts["input KV fill/border overrides"]+=1

    # Runtime method used to reassert old colors when login fields refresh.
    # It may be absent in newer source versions; class palette then suffices.
    tree=ast.parse(source)
    apps=[n for n in tree.body if isinstance(n,ast.ClassDef)
          and n.name=="PanelApp"]
    require(len(apps)==1,"Expected PanelApp class")
    methods=[n for n in apps[0].body if isinstance(n,ast.FunctionDef)
             and n.name=="_force_light_input_text"]
    require(len(methods)<=1,"Unexpected duplicate refresh methods")
    if methods:
        meth=methods[0]
        for propname,col,alpha in (
            ("fill_rgba","input_fill","0.98"),
            ("border_rgba","input_border","0.96"),
        ):
            matched=[]
            for n in ast.walk(meth):
                if isinstance(n,ast.Assign) and any(
                    isinstance(t,ast.Attribute) and
                    isinstance(t.value,ast.Name) and t.value.id=="ti"
                    and t.attr==propname for t in n.targets):
                    matched.append(n)
            require(len(matched)<=1,
                    "Unexpected multiple runtime ti."+propname+" assignments")
            if not matched:continue
            node=matched[0]
            require(node.lineno==node.end_lineno,
                    "Unexpected multiline runtime input assignment")
            i=node.lineno-1
            m=re.match(r"^(?P<i>[ \t]+)ti\."+propname+
                       r"\s*=\s*(?P<expr>[^\r\n]+)",lines[i])
            require(m is not None,
                    "Unexpected runtime input assignment formatting")
            old=m.group("expr").strip()
            new="list(tc_rgba('"+col+"', "+alpha+"))"
            if old==new:continue
            try:
                value=ast.literal_eval(old)
            except (ValueError,SyntaxError):
                value=None
            literal=isinstance(value,(tuple,list)) and len(value)==4
            previous=("tc_rgba(" in old and
                      re.fullmatch(r"[a-z_]*\(?tc_rgba\(.+\)\)?",old))
            require(literal or bool(previous),
                    "Unexpected runtime input color expression; refuse patch")
            lines[i]=m.group("i")+"ti."+propname+" = "+new+"\n"
            counts["input runtime fill/border resets"]+=1
    updated="".join(lines)
    compile(updated,str(PANEL),"exec")
    require("app.tc_rgba('home_text'" in updated,
            "The existing Home styling was lost")
    require("tc_rgba('input_fill'" in updated,
            "The theme-driven input class default was lost")
    return updated,counts

def prepare():
    source,theme=safety()
    require(not MARK.exists(),"V20 already installed; use --status")
    new_panel,counts=panel_change(source)
    new_theme=palette_change(theme)
    print("=== TROPICARIUM V20 — DARK GREEN INPUTS ===")
    for label,count in counts.items():
        print("PASS:",label,"updated =",count)
    print("PASS: input_fill ->",INPUT_FILL,"(forest green)")
    print("PASS: input_border ->",INPUT_BORDER,"(subtle green)")
    print("PASS: white input text and dark Home text preserved")
    print("PASS: both edited Python files compile")
    print("PASS: F=5+5, E=5+4, POS off, FURS off; ads untouched")
    return [(PANEL,source.encode(),new_panel.encode()),
            (THEME,theme.encode(),new_theme.encode())]

def atomic(path,data):
    require(path.is_file() and not path.is_symlink(),
            "Unsafe target: "+str(path))
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v20_",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp,stat.S_IMODE(st.st_mode))
        os.chown(temp,st.st_uid,st.st_gid)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)

def check():
    prepare()
    print("DRY RUN ONLY: no changes made")

def apply():
    files=prepare()
    directory=PRIVATE/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    require(not directory.exists(),"Backup folder already exists")
    directory.mkdir(parents=True,mode=0o700,exist_ok=False)
    saved={}
    changed=[]
    try:
        for path,old,new in files:
            require(path.read_bytes()==old,
                    "File changed during validation: "+path.name)
            backup=directory/path.name
            backup.write_bytes(old)
            backup.chmod(0o600)
            saved[path.name]={"backup":str(backup),
                              "before_sha256":digest(old),
                              "after_sha256":digest(new)}
        for path,old,new in files:
            atomic(path,new)
            changed.append((path,old))
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(saved,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        for path,old in reversed(changed):
            atomic(path,old)
        if MARK.exists():MARK.unlink()
        raise
    print("APPLIED. Private backup:",directory)
    print("Restart only Kivy: systemctl --user restart tropicarium-kiosk.service")
    print("ADS still running; POS/FURS still disabled.")

def status():
    safety()
    print("Tropicarium V20.1 installed:",MARK.is_file())
    colors=const(THEME.read_text(encoding="utf-8"),"COLORS")
    print("Input fill RGB:",colors["input_fill"])
    print("Input border RGB:",colors["input_border"])
    if MARK.is_file():
        saved=json.loads(MARK.read_text(encoding="utf-8"))
        for name,info in saved.items():
            print(name+" unchanged since V20:",
                  digest((APP/name).read_bytes())==info["after_sha256"])

def rollback():
    safety()
    require(MARK.is_file() and not MARK.is_symlink(),"V20 marker missing")
    saved=json.loads(MARK.read_text(encoding="utf-8"))
    for name in ("Panel.py","tropicarium_theme.py"):
        require(name in saved,"Missing V20 backup: "+name)
        info=saved[name]
        path=APP/name
        backup=Path(info["backup"])
        require(backup.parent.parent==PRIVATE
                and backup.is_file() and not backup.is_symlink(),
                "Unexpected private backup path")
        require(digest(path.read_bytes())==info["after_sha256"],
                name+" changed since V20; refuse to overwrite later edits")
        require(digest(backup.read_bytes())==info["before_sha256"],
                "Backup checksum mismatch")
    for name,info in saved.items():
        atomic(APP/name,Path(info["backup"]).read_bytes())
    MARK.unlink()
    print("ROLLED BACK only V20 input color change; restart kiosk to apply")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for opt in ("check","apply","status","rollback"):
        group.add_argument("--"+opt,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
