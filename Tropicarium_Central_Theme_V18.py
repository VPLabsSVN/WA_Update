#!/usr/bin/env python3
"""Tropicarium V18: centralize purple/pink branding into ONE editable palette.

Run as 'pi' on the Tropicarium Raspberry Pi:
  python3 /home/pi/Tropicarium_Central_Theme_V18.py --check
  python3 /home/pi/Tropicarium_Central_Theme_V18.py --apply
  systemctl --user restart tropicarium-kiosk.service
  python3 /home/pi/Tropicarium_Central_Theme_V18.py --status
  python3 /home/pi/Tropicarium_Central_Theme_V18.py --rollback  # if needed

EDIT AFTER INSTALL:
  /home/wa_stopshop_mb/WA/Main_program/Fis/tropicarium_theme.py

Only the app's two Python source files and new theme module are changed.
Background files, MPV ads, ESP32 control, V15 display placement, F/E layouts,
POS/FURS guards and login credentials are preserved.

Fail-closed on unrecognized source or non-parseable transformed Python.
This is a careful *brand-purple/pink* migration, not recoloring of warning
lights, availability/error states, or unrelated white/red/gray UI elements.
"""
import argparse
import ast
import colorsys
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

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL=ROOT/"Panel.py"
BACK=ROOT/"Panel_backend_merged.py"
THEME=ROOT/"tropicarium_theme.py"
MARK=ROOT/".tropicarium_v18_theme_state.json"
MODULE_IMPORT="from tropicarium_theme import COLORS as TC_COLORS, rgba as tc_rgba"
APP_METHOD="""    # Tropicarium V18: KV color helper, values editable in tropicarium_theme.py.
    def tc_rgba(self, key, alpha=1.0):
        return tc_rgba(key, alpha)

"""
PALETTE_CODE='''"""Tropicarium central UI theme. Edit RGB values HERE, then restart kiosk.

Each entry is an RGB triplet normalized 0.0..1.0. Opacity remains controlled
by the individual Kivy widget so status and overlays keep existing behavior.
The photos back.png/back2.png are independent and are NOT changed here.
"""
COLORS = {
    # Dark forest over the brighter green floral background
    "screen_overlay": (0.015, 0.105, 0.045),
    "header_band":    (0.035, 0.210, 0.080),
    "footer_band":    (0.040, 0.240, 0.085),

    # Buttons: normal / hover / pressed / disabled
    "button_normal":  (0.075, 0.285, 0.120),
    "button_hover":   (0.115, 0.395, 0.160),
    "button_pressed": (0.045, 0.205, 0.090),
    "button_disabled":(0.255, 0.350, 0.265),

    # Highlights work on dark-green buttons and bright green imagery
    "accent_border":  (0.740, 0.910, 0.245),
    "accent_text":    (0.905, 0.980, 0.665),
    "accent_fill":    (0.215, 0.480, 0.175),
    "accent_generic": (0.500, 0.780, 0.235),
}

def rgba(key, alpha=1.0):
    """Return a Kivy-ready 4-channel tuple for a named color."""
    color = COLORS[key]
    return (color[0], color[1], color[2], float(alpha))
'''

NUM=r"(?:\d+(?:\.\d*)?|\.\d+)"
QUAD=re.compile(
    r"(?P<open>[\[(])\s*(?P<r>"+NUM+r")\s*,\s*"
    r"(?P<g>"+NUM+r")\s*,\s*(?P<b>"+NUM+r")\s*,\s*"
    r"(?P<a>"+NUM+r")\s*(?P<close>[\])])"
)
KV_SIMPLE=re.compile(
    r"^(?P<indent>\s*)(?P<name>rgba|color|disabled_color|"
    r"background_color|base_normal|base_hover|base_down|"
    r"disabled_rgba|border_rgba|number_color_rgba|bg_rgba)\s*:\s*"
    r"(?P<r>"+NUM+r")\s*,\s*(?P<g>"+NUM+r")\s*,\s*"
    r"(?P<b>"+NUM+r")\s*,\s*(?P<a>.+?)(?P<newline>\r?\n?)$"
)

def stop(msg):
    raise SystemExit("STOP: "+msg)

def ensure(ok,msg):
    if not ok:stop(msg)

def text(path):
    return path.read_text(encoding="utf-8")

def top_constant(source,name):
    nodes=[n.value for n in ast.parse(source).body
           if isinstance(n,ast.Assign) for target in n.targets
           if isinstance(target,ast.Name) and target.id==name]
    ensure(len(nodes)==1,"Expected one top-level constant "+name)
    return ast.literal_eval(nodes[0])

def purple(rgb):
    r,g,b=rgb
    if not all(0<=x<=1 for x in rgb):return False
    h,s,v=colorsys.rgb_to_hsv(r,g,b)
    # Exclude red alarm tones (h~0); include violet, lavender and rosy pink.
    return .705<=h<=.975 and s>=.105 and b>=g and v>=.12

def role(line):
    s=line.lower()
    if "top_band_alpha" in s:return "header_band"
    if "bottom_band_alpha" in s:return "footer_band"
    if "bg_alpha" in s:return "screen_overlay"
    if "border" in s:return "accent_border"
    if "number_color" in s or "text_color" in s or "font_color" in s:return "accent_text"
    if "base_hover" in s or "hover" in s:return "button_hover"
    if "base_down" in s or "pressed" in s:return "button_pressed"
    if "disabled" in s:return "button_disabled"
    if "base_normal" in s or "bg_rgba" in s or "background_color" in s:return "button_normal"
    if "rgba:" in s and "header" in s:return "header_band"
    if "color" in s:return "accent_text"
    return "accent_generic"

def color_context(line):
    s=line.lower()
    return bool(re.search(
        r"(?:\bcolor\b|rgba|rgb\b|border|base_normal|base_hover|"
        r"base_down|bg_rgba|disabled_rgba|pink_|purple_|lavender_|"
        r"violet_|header_band|top_band|bottom_band|"
        r"background|fill_rgba|number_color)",s
    ))

def import_at_safe_location(source):
    ensure(MODULE_IMPORT not in source,"Existing Tropicarium theme import detected")
    tree=ast.parse(source)
    lines=source.splitlines(keepends=True)
    pos=0
    body=tree.body
    if body and isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and isinstance(body[0].value.value,str):
        pos=body[0].end_lineno
    for node in body:
        if isinstance(node,ast.ImportFrom) and node.module=="__future__":
            pos=max(pos,node.end_lineno)
    # after all initial import statements for neatness, before executable config
    for node in body:
        if isinstance(node,(ast.Import,ast.ImportFrom)) and node.lineno<=max(pos+25,35):
            pos=max(pos,node.end_lineno)
    lines.insert(pos,MODULE_IMPORT+"\n")
    result="".join(lines)
    compile(result,"<theme import>", "exec")
    return result

def add_app_method(source):
    needle="class PanelApp(App):\n"
    ensure(source.count(needle)==1,"Expected one PanelApp(App) class")
    ensure("def tc_rgba(self," not in source,"Theme app helper already exists")
    return source.replace(needle,needle+APP_METHOD,1)

def scan_non_kv_python(source):
    # AST offsets refer to BYTES, but source numeric color expressions are ASCII.
    tree=ast.parse(source)
    lines=source.splitlines(keepends=True)
    changed=[]
    for node in ast.walk(tree):
        if not isinstance(node,(ast.List,ast.Tuple)) or len(node.elts)!=4:
            continue
        if not all(isinstance(e,ast.Constant) and type(e.value) in (float,int)
                   for e in node.elts):
            continue
        rgba=[float(e.value) for e in node.elts]
        if not purple(rgba[:3]):continue
        if node.lineno!=node.end_lineno:continue
        orig_line=lines[node.lineno-1]
        if not color_context(orig_line):continue
        start,end=node.col_offset,node.end_col_offset
        original=orig_line[start:end]
        try:
            candidate=ast.literal_eval(original)
        except (ValueError,SyntaxError):continue
        if len(candidate)!=4:continue
        kind="list" if isinstance(node,ast.List) else "tuple"
        new=kind+'(tc_rgba("'+role(orig_line)+'", '+repr(rgba[3])+'))'
        changed.append((node.lineno-1,start,end,new,role(orig_line),rgba))
    # Nested color tuples and parent tuples can overlap; refusing overlap
    by_line={}
    for i,start,end,rep,key,old in changed:
        by_line.setdefault(i,[]).append((start,end,rep,key,old))
    for i,ranges in by_line.items():
        prev=None
        for start,end,rep,key,old in sorted(ranges):
            if prev is not None:ensure(start>=prev,"Overlapping color replacements")
            prev=end
        current=lines[i]
        for start,end,rep,key,old in sorted(ranges,reverse=True):
            current=current[:start]+rep+current[end:]
        lines[i]=current
    return "".join(lines),changed

def scan_kv_literals(source):
    # Kivy KV is stored as a multi-line Python string; AST won't visit its colors.
    # This restricts modifications to *literal* KV color declarations.
    lines=source.splitlines(keepends=True)
    changes=[]
    for idx,line in enumerate(lines):
        match=KV_SIMPLE.match(line)
        if match:
            rgb=tuple(float(match.group(k)) for k in ("r","g","b"))
            if not purple(rgb):continue
            alpha=match.group("a").strip()
            # Only wrap a scalar alpha (possibly conditional on root).
            # Do NOT swallow a second RGBA expression after an 'else'.
            # In particular, brackets, commas and quoted strings here
            # indicate a compound color expression, not an opacity.
            if not alpha or not re.fullmatch(r"[A-Za-z0-9_.\\s<>!=+*/()-]+",alpha):
                continue
            try:
                ast.parse(alpha,mode="eval")
            except SyntaxError:continue
            key=role(line)
            replacement=(match.group("indent")+match.group("name")+": "
                         +'app.tc_rgba("'+key+'", '+alpha+')'+match.group("newline"))
            lines[idx]=replacement
            changes.append((idx+1,key,"KV color declaration"))
        else:
            # KV entries may contain multiple nested tuple/list RGBA literals.
            # Only convert when the line is KV-style 'color: <expression>'.
            colon=re.match(r"^\s*(?:rgba|color|base_normal|base_hover|base_down|"
                           r"disabled_rgba|border_rgba|number_color_rgba|bg_rgba)"
                           r"\s*:\s*(.+)",line)
            if not colon:continue
            matches=[]
            for m in QUAD.finditer(line):
                rgb=tuple(float(m.group(k)) for k in ("r","g","b"))
                if purple(rgb):
                    alpha=float(m.group("a"))
                    key=role(line)
                    matches.append((m.start(),m.end(),
                                    'app.tc_rgba("'+key+'", '+repr(alpha)+')',key))
            if matches:
                output=line
                for a,b,sub,key in sorted(matches,reverse=True):
                    output=output[:a]+sub+output[b:]
                lines[idx]=output
                changes.extend((idx+1,m[3],"KV RGBA literal") for m in matches)
    return "".join(lines),changes

def transform(source,is_panel):
    # KV replacements first; Python ast will see the KV as an ordinary string.
    kv_output,kv_changes=scan_kv_literals(source)
    py_output,py_changes=scan_non_kv_python(kv_output)
    changes=kv_changes+[(pos+1,key,"Python RGBA literal") for pos,_,_,_,key,_ in py_changes]
    if not changes:
        return source,[]
    result=import_at_safe_location(py_output)
    if is_panel:
        result=add_app_method(result)
    compile(result,"<Tropicarium updated source>","exec")
    return result,changes

def safety():
    ensure(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
           "Run as pi, not sudo")
    for p in (PANEL,BACK,ROOT/"Fiscalisation.py",ROOT/"bp_sent.txt"):
        ensure(p.is_file() and not p.is_symlink(),
               "Missing/unexpected symlink: "+str(p))
    ensure((ROOT/".tropicarium_v9_customer_grid_recursion").is_file(),
           "Verified V9 grid marker missing")
    panel=text(PANEL)
    back=text(BACK)
    cfg=top_constant(panel,"PANEL_TYPE_CONFIGS")
    ensure(top_constant(panel,"PANEL_TYPE")=="F","Main is not module F")
    for name,want in (("F",(10,5,5)),("E",(9,5,4))):
        ensure(tuple(cfg[name][k] for k in ("visible_items","left_count","right_count"))==want,
               "Unexpected "+name+" module layout")
    ensure(top_constant(panel,"PAYMENT_ENABLED") is False,"POS enabled; refuse")
    ensure(top_constant(back,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
           "Backend identity isn't Tropicarium")
    ensure(top_constant(back,"RECEIPT_PRINTER_ENABLED") is False,
           "Receipt printer enabled")
    ensure({"bp_sent=0","allowed=0"}<=set(text(ROOT/"bp_sent.txt").splitlines()),
           "FURS/BP state enabled")
    ensure("Tropicarium fiscalisation disabled" in text(ROOT/"Fiscalisation.py"),
           "FURS fail-closed safety guard absent")
    return panel,back

def sha(data):
    return hashlib.sha256(data).hexdigest()

def write_atomic(path,data):
    ensure(path.is_file() and not path.is_symlink(),"Unsafe target: "+str(path))
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_theme_",dir=path.parent)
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
    panel,back=safety()
    ensure(not THEME.exists() and not MARK.exists(),
           "Theme file/marker already exists. Use --status or --rollback")
    panel_new,first=transform(panel,True)
    back_new,second=transform(back,False)
    ensure(first or second,"No migratable purple/pink color values detected")
    # If only the backend contains purple KV declarations, the Kivy app
    # still needs the palette method. Guarantee a bound app helper.
    if not first and second:
        panel_new=add_app_method(import_at_safe_location(panel))
        compile(panel_new,"<Tropicarium palette app integration>","exec")
    print("=== TROPICARIUM V18 CENTRAL THEME PREVIEW ===")
    print("Purple/pink appearances to move into theme:")
    for name,changes in (("Panel.py",first),("Panel_backend_merged.py",second)):
        print("  "+name+":",len(changes))
        counts={}
        for _,key,_ in changes:counts[key]=counts.get(key,0)+1
        for key,n in sorted(counts.items()):
            print("    "+key+":",n)
    print("PASS: transformed files compile as Python.")
    print("PASS: F 5+5, E 5+4, POS off, FURS off, backend Tropicarium.")
    print("No changes to MPV service, display placement or background images.")
    print("Only named colors migrate. Technical status/error colors remain.")
    return [(PANEL,panel,panel_new),(BACK,back,back_new)],first,second

def apply():
    files,_,_=check()
    stamp=datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    backups={}
    for path,old,new in files:
        if old!=new:
            backup=ROOT/(path.name+".before_v18_"+stamp+".bak")
            ensure(not backup.exists(),"Backup collision "+str(backup))
            backups[path.name]=backup
    ensure(not THEME.exists() and not MARK.exists(),"Already installed")
    created=[]
    try:
        for path,old,new in files:
            if old==new:continue
            backup=backups[path.name]
            shutil.copy2(path,backup)
            backup.chmod(0o600)
            created.append(("backup",backup))
        with THEME.open("x",encoding="utf-8") as file:
            file.write(PALETTE_CODE)
        THEME.chmod(0o644)
        created.append(("theme",THEME))
        for path,old,new in files:
            if old!=new:
                ensure(path.read_text(encoding="utf-8")==old,
                       "Source changed since check: "+path.name)
                write_atomic(path,new.encode("utf-8"))
                created.append(("patched",path))
        state={
            "theme":str(THEME),
            "theme_sha256":sha(THEME.read_bytes()),
            "files":{path.name:{
                "before_sha256":sha(old.encode("utf-8")),
                "after_sha256":sha(new.encode("utf-8")),
                "backup":str(backups[path.name]) if path.name in backups else None}
                for path,old,new in files}
        }
        with MARK.open("x",encoding="utf-8") as f:
            json.dump(state,f,indent=2)
            f.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        for path,old,new in files:
            if path.name in backups and backups[path.name].exists():
                if path.is_file() and not path.is_symlink():
                    write_atomic(path,old.encode("utf-8"))
        if THEME.exists():THEME.unlink()
        if MARK.exists():MARK.unlink()
        raise
    print("\nINSTALLED TROPICARIUM CENTRAL THEME.")
    print("EDIT COLORS HERE:",THEME)
    print("DO NOT EDIT app code to change brand colors.")
    print("NEXT: systemctl --user restart tropicarium-kiosk.service")
    print("If visual layout fails, run --rollback and restart.")

def status():
    safety()
    print("Theme file present:",THEME.is_file())
    print("Install marker present:",MARK.is_file())
    if MARK.is_file():
        state=json.loads(text(MARK))
        for name,info in state.get("files",{}).items():
            print(name,"unchanged after V18:",
                  sha((ROOT/name).read_bytes())==info.get("after_sha256"))
        print("Palette changed since install:",
              THEME.is_file() and sha(THEME.read_bytes())!=state.get("theme_sha256"))
    print("Kiosk/ads services are not changed by V18.")

def rollback():
    ensure(MARK.is_file() and not MARK.is_symlink(),"V18 marker missing")
    state=json.loads(text(MARK))
    ensure(THEME.is_file() and not THEME.is_symlink(),
           "Theme file missing")
    ensure(sha(THEME.read_bytes())==state["theme_sha256"],
           "Theme was edited since installation; do not remove without saving changes")
    for name,info in state["files"].items():
        target=ROOT/name
        ensure(sha(target.read_bytes())==info["after_sha256"],
               name+" changed since install; rollback would overwrite newer edits")
        if info["backup"]:
            backup=Path(info["backup"])
            ensure(backup.parent==ROOT and backup.is_file() and not backup.is_symlink(),
                   "Unexpected backup "+str(backup))
            ensure(sha(backup.read_bytes())==info["before_sha256"],
                   "Backup checksum mismatch")
    for name,info in state["files"].items():
        if info["backup"]:
            write_atomic(ROOT/name,Path(info["backup"]).read_bytes())
    THEME.unlink()
    MARK.unlink()
    print("ROLLED BACK only V18 color migration. Restart kiosk to activate.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for name in ("check","apply","status","rollback"):
        group.add_argument("--"+name,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:
        safety()
        rollback()

if __name__=="__main__":
    main()
