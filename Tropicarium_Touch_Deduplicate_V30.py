#!/usr/bin/env python3
"""Tropicarium V30 — fix duplicate Goodix touchscreen events in Kivy.

V27 physical test: each tap generated both event1 (raw Goodix /dev/input)
and mouse (labwc touch->mouse emulation). Correct with labwc touch
mouseEmulation="no"; preserve direct Goodix MTD touch for Kivy.

This script modifies ONLY /home/pi/.config/labwc/rc.xml.
Does NOT change touch mapping, calibration matrices, rotation, POS, FURS,
network IP, Kivy, ESP32, inventory, kiosk service, ads, or real mouse input.

Safe run as pi over SSH, NOT sudo:
  python3 /home/pi/Tropicarium_Touch_Deduplicate_V30.py --check
  python3 /home/pi/Tropicarium_Touch_Deduplicate_V30.py --apply
  sudo reboot
  python3 /home/pi/Tropicarium_Touch_Deduplicate_V30.py --status

If touchscreen stops responding or duplicated presses remain:
  python3 /home/pi/Tropicarium_Touch_Deduplicate_V30.py --rollback
  sudo reboot

Re-run isolated V27 Kivy probe after reboot; expect one event1 DOWN and UP
for each physical tap. Do not test purchase/door operations with FURS off.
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
import stat
import tempfile
import xml.etree.ElementTree as ET

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
CONF=Path("/home/pi/.config/labwc/rc.xml")
MARK=Path("/home/pi/.config/tropicarium/touch-deduplicate-v30.json")
BACKUP_DIR=Path("/home/pi/.local/share/tropicarium-private/v30-touch-dedup")
GOODIX="Goodix Capacitive TouchScreen"
DEVICE="10-0014 Goodix Capacitive TouchScreen"

def stop(message):
    raise SystemExit("STOP: "+message)

def require(cond,message):
    if not cond:stop(message)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def const(code,key):
    nodes=[n.value for n in ast.parse(code).body
           if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==key]
    require(len(nodes)==1,"Expected one setting "+key)
    return ast.literal_eval(nodes[0])

def safety():
    require(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
            "Run as pi through SSH, without sudo")
    require(ROOT.is_dir() and not ROOT.is_symlink(),
            "Tropicarium app directory missing")
    for filename in ("Panel.py","Panel_backend_merged.py",
                     "bp_sent.txt","Fiscalisation.py"):
        f=ROOT/filename
        require(f.is_file() and not f.is_symlink(),
                "Missing/unexpected source: "+str(f))
    require((ROOT/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Tropicarium kiosk identity marker missing")
    p=(ROOT/"Panel.py").read_text(encoding="utf-8")
    b=(ROOT/"Panel_backend_merged.py").read_text(encoding="utf-8")
    require(const(p,"PANEL_TYPE")=="F","Main panel is not F 5+5")
    cfg=const(p,"PANEL_TYPE_CONFIGS")
    for module,want in (
        ("F",(10,5,5)),("E",(9,5,4)),("E2",(9,4,5))
    ):
        got=tuple(cfg[module][k] for k in (
            "visible_items","left_count","right_count"))
        require(got==want,module+" module layout changed")
    require(const(p,"PAYMENT_ENABLED") is True
            and str(const(p,"PAYMENT_POS_ID"))=="25687777",
            "Wrong Tropicarium POS configuration")
    require(const(b,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Backend identity not Tropicarium")
    state=set((ROOT/"bp_sent.txt").read_text().splitlines())
    require({"bp_sent=0","allowed=0"}<=state,
            "FURS premise state is not disabled")
    require("Tropicarium fiscalisation disabled" in
            (ROOT/"Fiscalisation.py").read_text(encoding="utf-8"),
            "FURS fail-closed guard missing")
    require(CONF.is_file() and not CONF.is_symlink()
            and CONF.resolve().is_relative_to(Path("/home/pi").resolve()),
            "Unexpected user labwc rc.xml")
    goodix=[]
    for ev in Path("/sys/class/input").glob("event*"):
        try:
            if (ev/"device/name").read_text().strip()==GOODIX:
                goodix.append(str((ev/"device").resolve()))
        except OSError:
            pass
    require(len(goodix)==1 and "/i2c-10/10-0014/" in goodix[0],
            "Unexpected physical Goodix touchscreen")
    return goodix[0]

def parse(raw):
    try:
        root=ET.fromstring(raw)
    except ET.ParseError as exc:
        stop("Invalid labwc rc.xml: "+str(exc))
    require(root.tag.rsplit("}",1)[-1]=="openbox_config",
            "Unexpected labwc XML root")
    return root

def validate(data,expected):
    root=parse(data)
    touches=[el for el in root.iter()
             if el.tag.rsplit("}",1)[-1]=="touch"]
    require(len(touches)==1,
            "Expected one Tropicarium labwc touch mapping; found "+
            str(len(touches)))
    a=touches[0].attrib
    require(a.get("mapToOutput")=="DSI-1",
            "Touch mapping not assigned to DSI-1")
    require(a.get("deviceName") in (None,DEVICE),
            "Touch mapping is for an unexpected input device")
    require(a.get("mouseEmulation")==expected,
            "Expected mouseEmulation="+expected+", found "+
            str(a.get("mouseEmulation")))
    require(set(a)<=set(("mapToOutput","deviceName","mouseEmulation")),
            "Unexpected touch attributes; refusing substitution")
    return a

def prepare():
    hardware=safety()
    require(not MARK.exists(),"V30 already applied. Use --status.")
    original=CONF.read_bytes()
    attrs=validate(original,"yes")
    source=original.decode("utf-8")
    # Match the actual XML touch start tag and its attribute directly.
    # Do not rewrite entire XML (which could alter other labwc settings).
    tags=list(re.finditer(r"<touch\b[^>]*\/\s*>",source))
    candidates=[]
    for match in tags:
        xml=match.group()
        try:
            element=ET.fromstring(xml)
        except ET.ParseError:
            continue
        if element.attrib==attrs:
            candidates.append(match)
    require(len(candidates)==1,
            "Could not uniquely identify existing touch element")
    candidate=candidates[0]
    segment=candidate.group()
    match=re.search(
        r'(?P<prefix>\bmouseEmulation\s*=\s*)(?P<quote>["\x27])yes(?P=quote)',
        segment)
    require(match is not None,"No expected mouseEmulation=yes attribute")
    replacement=segment[:match.start()]+(
        match.group("prefix")+match.group("quote")+"no"+match.group("quote")
    )+segment[match.end():]
    newtext=source[:candidate.start()]+replacement+source[candidate.end():]
    changed=newtext.encode("utf-8")
    require(changed!=original,"No proposed changes")
    newattrs=validate(changed,"no")
    require({k:v for k,v in attrs.items() if k!="mouseEmulation"}==
            {k:v for k,v in newattrs.items() if k!="mouseEmulation"},
            "Unintended labwc touch setting change")
    # Strict byte-for-byte proof: restore the sole new attribute and
    # compare original file. Guarantees matrix/rotation untouched.
    needrestore=newtext.replace(
        replacement,segment,1).encode("utf-8")
    require(needrestore==original,
            "Unintended modification outside touch element")
    print("=== TROPICARIUM V30 TOUCH DEDUPLICATION ===")
    print("PASS: verified physical Goodix:",hardware)
    print("PASS: labwc maps touch to DSI-1")
    print("PASS: mouseEmulation yes -> no")
    print("PASS: XML validates; all other config preserved byte-for-byte")
    print("PASS: real hardware mouse input is not disabled")
    print("PASS: F=5+5, E/E2 unchanged; POS enabled; FURS OFF")
    print("PASS: network, touch calibration, rotation, ads untouched")
    print("Reason: V27 saw one touch as event1 and mouse simultaneously")
    print("LIMITATION: kiosk touch must be verified after reboot.")
    return original,changed

def atomic(path,data):
    require(path.is_file() and not path.is_symlink(),
            "Unsafe write target")
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v30_",dir=path.parent)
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
    print("DRY RUN ONLY: nothing modified.")

def apply():
    before,after=prepare()
    folder=BACKUP_DIR/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    require(not folder.exists(),"Backup destination exists")
    folder.mkdir(parents=True,mode=0o700,exist_ok=False)
    backup=folder/"rc.xml"
    backup.write_bytes(before)
    backup.chmod(0o600)
    require(CONF.read_bytes()==before,
            "rc.xml changed during preparation")
    atomic(CONF,after)
    record={"version":30,"config":str(CONF),"backup":str(backup),
            "before_sha256":sha(before),"after_sha256":sha(after)}
    try:
        MARK.parent.mkdir(parents=True,exist_ok=True)
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(record,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if CONF.read_bytes()==after:atomic(CONF,before)
        if MARK.exists():MARK.unlink()
        raise
    print("APPLIED V30: touch mouse emulation disabled in labwc")
    print("Backup:",backup)
    print("NEXT: sudo reboot")
    print("Re-run isolated V27. Expect one event1 DOWN and UP per tap.")
    print("If touchscreen becomes unusable, V30 --rollback via SSH.")

def status():
    hardware=safety()
    raw=CONF.read_bytes()
    root=parse(raw)
    print("=== TROPICARIUM V30 STATUS (read-only) ===")
    print("Goodix:",hardware)
    for el in root.iter():
        if el.tag.rsplit("}",1)[-1]=="touch":
            print("Touch mapping:",el.attrib)
    print("V30 marker exists:",MARK.is_file())
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("rc.xml matches installed V30:",
              sha(raw)==record.get("after_sha256"))

def rollback():
    safety()
    require(MARK.is_file() and not MARK.is_symlink(),
            "V30 state marker missing")
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    require(record.get("config")==str(CONF)
            and backup.parent.parent==BACKUP_DIR
            and backup.is_file() and not backup.is_symlink(),
            "Unexpected backup path")
    original=backup.read_bytes()
    current=CONF.read_bytes()
    require(sha(original)==record["before_sha256"],
            "Backup checksum mismatch")
    require(sha(current)==record["after_sha256"],
            "rc.xml changed after V30; refusing overwrite")
    validate(original,"yes")
    validate(current,"no")
    atomic(CONF,original)
    MARK.unlink()
    print("ROLLED BACK V30; original labwc config restored.")
    print("Reboot to reactivate prior mouseEmulation=yes.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for operation in ("check","apply","status","rollback"):
        group.add_argument("--"+operation,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
