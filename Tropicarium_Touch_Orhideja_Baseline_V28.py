#!/usr/bin/env python3
"""Tropicarium V28: match wa-third (Orhideja) touchscreen mapping.

Observed on Orhideja:
  <touch mapToOutput="DSI-1" mouseEmulation="yes"/>
  No explicit libinput touchscreen calibration matrix.
  Goodix 10-0014; DSI-1 1280x800 normal; Kivy rotation 270.

This script modifies ONLY /home/pi/.config/labwc/rc.xml on Tropicarium.
It removes the V25 Goodix 180-degree matrix and changes the V24
device-specific touch mapping to the same fallback mapping as Orhideja.
It does NOT modify kernel overlays, Kivy, output rotations, POS, fiscal
safety, inventory, door hardware, passwords, MPV, or active services.
Because V25's own rollback records the pre-V28 SHA, the V25 marker is
ARCHIVED in the private V28 backup; V28 --rollback restores it.

Use on Tropicarium as pi (not sudo):
  python3 /home/pi/Tropicarium_Touch_Orhideja_Baseline_V28.py --check
  python3 /home/pi/Tropicarium_Touch_Orhideja_Baseline_V28.py --apply
  sudo reboot
  python3 /home/pi/Tropicarium_Touch_Orhideja_Baseline_V28.py --status

To undo (through SSH):
  python3 /home/pi/Tropicarium_Touch_Orhideja_Baseline_V28.py --rollback
  sudo reboot

Warning: matching settings is not proof of correct physical alignment.
No real sales/door operations while fiscalization is disabled.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import stat
import tempfile
import xml.etree.ElementTree as ET

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
CONF=Path("/home/pi/.config/labwc/rc.xml")
V25_MARK=Path("/home/pi/.config/tropicarium/touch-calibration-v25.json")
MARK=Path("/home/pi/.config/tropicarium/touch-orhideja-v28.json")
PRIVATE=Path("/home/pi/.local/share/tropicarium-private/v28-orhideja-touch")

OLD_TOUCH='<touch deviceName="10-0014 Goodix Capacitive TouchScreen" mapToOutput="DSI-1" mouseEmulation="yes"/>'
NEW_TOUCH='<touch mapToOutput="DSI-1" mouseEmulation="yes"/>'
V25_BLOCK=(
    '  <libinput>\n'
    '    <!-- Tropicarium V25: Goodix 180-degree touch correction -->\n'
    '    <device category="Goodix Capacitive TouchScreen">\n'
    '      <calibrationMatrix>-1 0 1 0 -1 1</calibrationMatrix>\n'
    '    </device>\n'
    '  </libinput>\n'
)

def stop(reason):
    raise SystemExit("STOP: "+reason)

def require(condition,reason):
    if not condition:stop(reason)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def const(code,key):
    nodes=[n.value for n in ast.parse(code).body
           if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==key]
    require(len(nodes)==1,"Expected one top-level "+key)
    return ast.literal_eval(nodes[0])

def ensure_file(p):
    require(p.is_file() and not p.is_symlink(),
            "Missing or unexpected symlink: "+str(p))

def safety():
    require(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
            "Run as pi through SSH, without sudo")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium installed app directory is missing")
    for f in ("Panel.py","Panel_backend_merged.py",
              "bp_sent.txt","Fiscalisation.py"):
        ensure_file(APP/f)
    ensure_file(CONF)
    require(CONF.resolve().is_relative_to(Path("/home/pi").resolve()),
            "Unexpected labwc rc.xml path")
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Verified Tropicarium kiosk marker missing")
    panel=(APP/"Panel.py").read_text(encoding="utf-8")
    backend=(APP/"Panel_backend_merged.py").read_text(encoding="utf-8")
    fiscal=(APP/"Fiscalisation.py").read_text(encoding="utf-8")
    cfg=const(panel,"PANEL_TYPE_CONFIGS")
    require(const(panel,"PANEL_TYPE")=="F" and
            tuple(cfg["F"][k] for k in
                ("visible_items","left_count","right_count"))==(10,5,5),
            "Main module is not expected F 5+5")
    require(tuple(cfg["E"][k] for k in
                ("visible_items","left_count","right_count"))==(9,5,4),
            "Module E differs")
    require(tuple(cfg["E2"][k] for k in
                ("visible_items","left_count","right_count"))==(9,4,5),
            "Module E2 differs")
    require(const(panel,"PAYMENT_ENABLED") is True
            and str(const(panel,"PAYMENT_POS_ID"))=="25687777",
            "Wrong Tropicarium POS setting")
    require(const(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Wrong backend identity: not Tropicarium")
    require(const(backend,"RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer unexpectedly enabled")
    state=set((APP/"bp_sent.txt").read_text(encoding="utf-8").splitlines())
    require({"bp_sent=0","allowed=0"}<=state,
            "FURS premise state is not disabled")
    require("Tropicarium fiscalisation disabled" in fiscal,
            "Tropicarium fiscalisation guard missing")
    try:
        actual=[p for p in Path("/sys/class/input").glob("event*")
                if (p/"device/name").read_text().strip()=="Goodix Capacitive TouchScreen"]
    except OSError:
        actual=[]
    require(len(actual)==1,
            "Expected one Goodix touchscreen on this Pi")
    physical=str((actual[0]/"device").resolve())
    require("/i2c-10/10-0014/" in physical,
            "Expected Goodix on i2c-10/10-0014 (not same hardware)")
    return physical

def parse(raw):
    try:
        root=ET.fromstring(raw)
    except ET.ParseError as exc:
        stop("Invalid labwc XML: "+str(exc))
    require(root.tag.rsplit("}",1)[-1]=="openbox_config",
            "Unexpected labwc root tag")
    return root

def validate_old(raw):
    text=raw.decode("utf-8")
    require(text.count(OLD_TOUCH)==1,
            "Expected one V24 10-0014 named Goodix mapping")
    require(text.count(V25_BLOCK)==1,
            "V25 matrix block differs from the verified original; no edits")
    root=parse(raw)
    touch=[e for e in root.iter()
           if e.tag.rsplit("}",1)[-1]=="touch"]
    require(len(touch)==1 and
            touch[0].attrib=={
                "deviceName":"10-0014 Goodix Capacitive TouchScreen",
                "mapToOutput":"DSI-1","mouseEmulation":"yes"},
            "Unexpected extra or modified touch mapping")
    matrices=[e for e in root.iter()
              if e.tag.rsplit("}",1)[-1]=="calibrationMatrix"]
    require(len(matrices)==1 and
            (matrices[0].text or "").strip()=="-1 0 1 0 -1 1",
            "Unexpected calibration matrix")
    return text

def validate_new(raw):
    text=raw.decode("utf-8")
    require(text.count(NEW_TOUCH)==1 and OLD_TOUCH not in text,
            "Target Orhideja-style touch mapping missing")
    require("calibrationMatrix" not in text and
            "Tropicarium V25: Goodix 180-degree touch correction" not in text,
            "Old calibration remains")
    root=parse(raw)
    touch=[e for e in root.iter()
           if e.tag.rsplit("}",1)[-1]=="touch"]
    require(len(touch)==1 and
            touch[0].attrib=={
                "mapToOutput":"DSI-1","mouseEmulation":"yes"},
            "Target touch mapping differs from Orhideja")
    return text

def prepare():
    physical=safety()
    require(not MARK.exists(),"V28 already installed. Use --status.")
    ensure_file(V25_MARK)
    raw=CONF.read_bytes()
    markerbytes=V25_MARK.read_bytes()
    try:
        record=json.loads(markerbytes)
    except (ValueError,TypeError):
        stop("V25 state JSON invalid")
    require(record.get("device")=="Goodix Capacitive TouchScreen"
            and record.get("matrix")=="-1 0 1 0 -1 1",
            "V25 state is not the expected touchscreen profile")
    require(sha(raw)==record.get("after"),
            "rc.xml differs from saved V25 profile; no edits")
    text=validate_old(raw)
    changed=text.replace(OLD_TOUCH,NEW_TOUCH,1).replace(V25_BLOCK,"",1).encode("utf-8")
    require(changed!=raw,"No changes generated")
    validate_new(changed)
    print("=== TROPICARIUM V28 / ORHIDEJA TOUCH BASELINE ===")
    print("PASS: verified hardware:",physical)
    print("PASS: V25 config unchanged since install (checksum verified)")
    print("PASS: delete only the V25 180-degree matrix block")
    print("PASS: map the single Goodix touch device to DSI-1 using generic fallback")
    print("PASS: matches Orhideja labwc touch profile")
    print("PASS: preserves normal DSI rotation, Kivy rotation 270")
    print("PASS: F=5+5, E/E2 saved, POS ID 25687777, FURS OFF")
    print("PASS: no change to touch emulation, duplicate-event settings or ads")
    print("NOTE: No physical touch calibration is proven by this comparison.")
    return raw,changed,markerbytes

def atomic(path,data):
    ensure_file(path)
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v28_",dir=path.parent)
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
    print("DRY RUN ONLY: no file changed.")

def apply():
    before,after,oldmarker=prepare()
    folder=PRIVATE/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    require(not folder.exists(),"Backup destination exists")
    folder.mkdir(parents=True,mode=0o700,exist_ok=False)
    backup=folder/"rc.xml"
    archived=folder/"v25_state.json"
    backup.write_bytes(before)
    backup.chmod(0o600)
    require(sha(CONF.read_bytes())==sha(before),
            "rc.xml changed during preparation")
    require(V25_MARK.read_bytes()==oldmarker,
            "V25 state marker changed during preparation")
    changed_rc=False
    moved_state=False
    try:
        atomic(CONF,after)
        changed_rc=True
        os.replace(V25_MARK,archived)
        moved_state=True
        state={
            "version":28,
            "config":str(CONF),
            "backup":str(backup),
            "archived_v25_state":str(archived),
            "before_sha256":sha(before),
            "after_sha256":sha(after),
            "v25_state_sha256":sha(oldmarker),
        }
        MARK.parent.mkdir(parents=True,exist_ok=True)
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(state,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if MARK.exists():MARK.unlink()
        if moved_state and not V25_MARK.exists():os.replace(archived,V25_MARK)
        if changed_rc and CONF.read_bytes()==after:atomic(CONF,before)
        raise
    print("APPLIED V28: Orhideja-style Goodix touch profile.")
    print("Backup stored privately:",folder)
    print("V25 marker archived (V28 supersedes V25); no old scripts were overwritten.")
    print("Reboot when convenient to load the configuration: sudo reboot")
    print("If still wrong, use V28 --rollback over SSH.")

def status():
    safety()
    print("=== TROPICARIUM V28 STATUS ===")
    print("V28 marker exists:",MARK.is_file())
    cfg=CONF.read_bytes()
    root=parse(cfg)
    for el in root.iter():
        tag=el.tag.rsplit("}",1)[-1]
        if tag=="touch":print("Touch mapping:",el.attrib)
        elif tag=="calibrationMatrix":
            print("Calibration matrix:",(el.text or "").strip())
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("rc.xml matches V28:",sha(cfg)==record.get("after_sha256"))
        print("V25 previous state archived:",
              Path(record["archived_v25_state"]).is_file())

def rollback():
    safety()
    ensure_file(MARK)
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    archived=Path(record["archived_v25_state"])
    require(backup.parent.parent==PRIVATE
            and archived.parent==backup.parent
            and backup.is_file() and not backup.is_symlink()
            and archived.is_file() and not archived.is_symlink(),
            "Unexpected private backup path")
    require(not V25_MARK.exists(),
            "V25 state unexpectedly exists; refuse overwrite")
    saved=backup.read_bytes()
    oldmarker=archived.read_bytes()
    current=CONF.read_bytes()
    require(sha(saved)==record["before_sha256"],
            "Backup checksum mismatch")
    require(sha(oldmarker)==record["v25_state_sha256"],
            "Archived V25 marker checksum mismatch")
    require(sha(current)==record["after_sha256"],
            "rc.xml edited after V28; won't erase later changes")
    validate_old(saved)
    validate_new(current)
    atomic(CONF,saved)
    os.replace(archived,V25_MARK)
    MARK.unlink()
    print("ROLLED BACK to V25 touch mapping/matrix.")
    print("V25 original state marker restored.")
    print("Use sudo reboot to activate the restored mapping.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for arg in ("check","apply","status","rollback"):
        group.add_argument("--"+arg,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
