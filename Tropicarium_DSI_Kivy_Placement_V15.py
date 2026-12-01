#!/usr/bin/env python3
"""Tropicarium V15: Pin Kivy's borderless window to DSI-1 at 0,0 1280x800.

Instructions (run as pi, not sudo):
  python3 Tropicarium_DSI_Kivy_Placement_V15.py --check
  python3 Tropicarium_DSI_Kivy_Placement_V15.py --apply
  systemctl --user restart tropicarium-kiosk.service
  python3 Tropicarium_DSI_Kivy_Placement_V15.py --status
  python3 Tropicarium_DSI_Kivy_Placement_V15.py --rollback  # only if needed

Only installed Tropicarium Panel.py is modified, after safety verification.
Preserves 270-degree Kivy rotation, background assets, POS/FURS disabled,
E/F 5+4/5+5, panel credentials, ESP32 communication, Orhideja.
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
import subprocess
import tempfile

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL=ROOT/"Panel.py"
BACKEND=ROOT/"Panel_backend_merged.py"
FISCAL=ROOT/"Fiscalisation.py"
STATE=ROOT/"bp_sent.txt"
MARK=ROOT/".tropicarium_v15_dsi_window"
SERVICE="tropicarium-kiosk.service"
REPLACEMENTS={
    "Config.set('graphics', 'fullscreen', 'auto')":
    "Config.set('graphics', 'fullscreen', '0')",
    "Config.set('graphics', 'position', 'auto')":
    """# TROPICARIUM V15 DSI PLACEMENT START
Config.set('graphics', 'position', 'custom')
Config.set('graphics', 'left', '0')
Config.set('graphics', 'top', '0')
Config.set('graphics', 'width', '1280')
Config.set('graphics', 'height', '800')
Config.set('graphics', 'borderless', '1')
Config.set('graphics', 'resizable', '0')
# TROPICARIUM V15 DSI PLACEMENT END"""
}

def stop(msg):
    raise SystemExit("STOP: "+msg)

def need(x,msg):
    if not x: stop(msg)

def top_constant(source,name):
    nodes=[
        n.value for n in ast.parse(source).body
        if isinstance(n,ast.Assign)
        for t in n.targets
        if isinstance(t,ast.Name) and t.id==name
    ]
    need(len(nodes)==1,"Expected single top-level "+name)
    return ast.literal_eval(nodes[0])

def command(args,timeout=10):
    try:
        p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        return p.returncode,p.stdout.strip(),p.stderr.strip()
    except (OSError,subprocess.TimeoutExpired):
        return 99,"","command unavailable or timed out"

def sha(blob):
    return hashlib.sha256(blob).hexdigest()

def safety():
    need(os.geteuid()!=0,"Run as pi (not sudo)")
    account=pwd.getpwnam("pi")
    need(os.getuid()==account.pw_uid,
         "Must run as pi")
    need(ROOT.is_dir() and not ROOT.is_symlink(),
         "Tropicarium app directory missing or symlinked")
    for p in (PANEL,BACKEND,FISCAL,STATE):
        need(p.is_file() and not p.is_symlink(),
             "Missing or unexpected symlink: "+str(p))
    need((ROOT/".tropicarium_v9_customer_grid_recursion").is_file(),
         "Verified Tropicarium customer grid V9 marker missing")
    ps=PANEL.read_text(encoding="utf-8")
    backend=BACKEND.read_text(encoding="utf-8")
    fiscal=FISCAL.read_text(encoding="utf-8")
    need(top_constant(ps,"PANEL_TYPE")=="F","Main module not F")
    conf=top_constant(ps,"PANEL_TYPE_CONFIGS")
    need(tuple(conf["F"][k] for k in ("visible_items","left_count","right_count"))==(10,5,5),
         "Main F layout changed")
    need(tuple(conf["E"][k] for k in ("visible_items","left_count","right_count"))==(9,5,4),
         "Side E layout changed")
    need(top_constant(ps,"PAYMENT_ENABLED") is False,"POS enabled")
    need(top_constant(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
         "Wrong backend identity; do not touch Orhideja")
    need(top_constant(backend,"RECEIPT_PRINTER_ENABLED") is False,
         "Receipt enabled")
    need({"bp_sent=0","allowed=0"} <=
         set(STATE.read_text(encoding="utf-8").splitlines()),
         "FURS/BP state not disabled")
    need("Tropicarium fiscalisation disabled" in fiscal,
         "FURS hard stop missing")
    r,active,_=command(["systemctl","--user","show",SERVICE,
                         "--property=LoadState,UnitFileState"])
    need(r==0 and "LoadState=loaded" in active,
         "Expected V13 Tropicarium user service not loaded")
    return ps

def graphics_calls(source):
    tree=ast.parse(source)
    result=[]
    for node in ast.walk(tree):
        if not isinstance(node,ast.Call): continue
        if (isinstance(node.func,ast.Attribute)
            and node.func.attr=="set"
            and isinstance(node.func.value,ast.Name)
            and node.func.value.id=="Config"
            and len(node.args)>=3):
            try:
                category=ast.literal_eval(node.args[0])
                key=ast.literal_eval(node.args[1])
                value=ast.literal_eval(node.args[2])
            except (ValueError,TypeError,SyntaxError):
                continue
            if category=="graphics" and key in (
                "fullscreen","position","left","top","width","height",
                "borderless","rotation","resizable"):
                result.append((key,str(value),node.lineno))
    return result

def analyze(source):
    lines=source.splitlines()
    for old in REPLACEMENTS:
        need(sum(line.strip()==old for line in lines)==1,
             "Unexpected/missing exact Kivy graphics setting: "+old)
    vals={}
    for key,value,line in graphics_calls(source):
        vals.setdefault(key,[]).append(value)
    need(vals.get("fullscreen")==["auto"] and vals.get("position")==["auto"],
         "Expected initial fullscreen=auto, position=auto")
    need(vals.get("rotation")==["270"] and vals.get("borderless")==["1"],
         "Rotation/borderless setting differs; preserve orientation")
    # Reject unexpected graphics position/geometry writes.
    for key in ("left","top","width","height"):
        need(not vals.get(key),"Additional "+key+" graphics override found")
    output=source
    for old,new in REPLACEMENTS.items():
        output=output.replace(old,new,1)
    compile(output,str(PANEL),"exec")
    new={}
    for key,val,lineno in graphics_calls(output):
        new.setdefault(key,[]).append(val)
    expected={
        "fullscreen":["0"],"position":["custom"],
        "left":["0"],"top":["0"],
        "width":["1280"],"height":["800"],
        "rotation":["270"],"borderless":["1","1"],
        "resizable":["0"]
    }
    for k,v in expected.items():
        need(new.get(k)==v,"Unexpected resulting graphics setting "+k+": "+str(new.get(k)))
    need(output.count("TROPICARIUM V15 DSI PLACEMENT START")==1,
         "Patch marker verification failed")
    return output

def xrandr_check():
    env=os.environ.copy()
    env.update({"DISPLAY":":0","XAUTHORITY":"/home/pi/.Xauthority",
                "XDG_RUNTIME_DIR":"/run/user/"+str(os.getuid())})
    try:
        result=subprocess.run(["xrandr","--listmonitors"],
                              capture_output=True,text=True,timeout=7,env=env)
    except (OSError,subprocess.TimeoutExpired):
        print("INFO: Could not query XRandR; expected DSI x=0 y=0 per V14")
        return
    print("Current XWayland monitors:")
    for line in result.stdout.splitlines():
        print(" ",line)
    need(result.returncode==0,"Xrandr XWayland layout unavailable")
    monitors=result.stdout
    need(re.search(r"\b1280/\d+x800/\d+\+0\+0\b",monitors),
         "No 1280x800 XWayland monitor at 0,0")
    print("PASS: DSI-position monitor is 1280x800 at 0,0")

def write_atomic(path,data,mode):
    fd,tmp=tempfile.mkstemp(prefix=".tropicarium_v15_",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(tmp,mode)
        os.chown(tmp,path.stat().st_uid,path.stat().st_gid)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def status():
    source=safety()
    vals=graphics_calls(source)
    print("Tropicarium Kivy graphics settings:")
    for row in vals:print(" ",row)
    print("V15 marker installed:",MARK.exists())
    rc,out,_=command(["systemctl","--user","is-active",SERVICE])
    print("Kiosk service active:",rc==0 and out=="active")
    xrandr_check()

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for name in ("check","apply","status","rollback"):
        group.add_argument("--"+name,action="store_true")
    args=parser.parse_args()
    if args.status:
        status()
        return
    if args.rollback:
        safety()
        need(MARK.is_file() and not MARK.is_symlink(),"V15 marker missing")
        data=json.loads(MARK.read_text(encoding="utf-8"))
        backup=Path(data["backup"])
        need(backup.parent==ROOT and backup.is_file() and not backup.is_symlink(),
             "Unexpected backup")
        current=PANEL.read_bytes()
        need(sha(current)==data["after_sha256"],
             "Panel.py changed since V15; automatic rollback unsafe")
        saved=backup.read_bytes()
        need(sha(saved)==data["before_sha256"],"Backup checksum mismatch")
        compile(saved.decode("utf-8"),str(PANEL),"exec")
        write_atomic(PANEL,saved,PANEL.stat().st_mode & 0o777)
        MARK.unlink()
        print("ROLLED BACK only Tropicarium Panel.py")
        print("Restart to activate: systemctl --user restart "+SERVICE)
        return
    source=safety()
    need(not MARK.exists(),"V15 already installed; use --status")
    changed=analyze(source)
    print("PASS: Original Panel.py fullscreen=auto, position=auto, rotation=270")
    print("PASS: New window 1280x800 borderless at x=0,y=0, rotation=270")
    print("PASS: App config F/E intact; POS/FURS OFF; backend Tropicarium")
    xrandr_check()
    if args.check:
        print("CHECK ONLY. No changes.")
        return
    timestamp=datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    backup=ROOT/("Panel_before_Tropicarium_DSI_V15_"+timestamp+".bak")
    need(not backup.exists(),"Backup filename collision")
    old=PANEL.read_bytes()
    need(old.decode("utf-8")==source,"Panel.py changed during check")
    shutil.copy2(PANEL,backup)
    backup.chmod(0o600)
    write_atomic(PANEL,changed.encode("utf-8"),PANEL.stat().st_mode & 0o777)
    marker_data={
        "backup":str(backup),
        "before_sha256":sha(old),
        "after_sha256":sha(changed.encode("utf-8")),
    }
    fd,tmp=tempfile.mkstemp(prefix=".tropicarium_v15_marker_",dir=ROOT)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as file:
            json.dump(marker_data,file,indent=2)
            file.write("\n")
        os.chmod(tmp,0o600)
        os.replace(tmp,MARK)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    print("APPLIED: Tropicarium Panel.py only. Backup:",backup)
    print("Changes take effect only after user-service restart.")
    print("NEXT: systemctl --user restart "+SERVICE)
    print("If DSI placement fails, --rollback then restart.")

if __name__=="__main__":
    main()
