#!/usr/bin/env python3
"""Tropicarium V24: correct Goodix touchscreen device-to-DSI-1 mapping.

V23 audit confirmed:
  actual /sys device: 10-0014 Goodix Capacitive TouchScreen
  configured in ~/.config/labwc/rc.xml: 6-0014 Goodix Capacitive TouchScreen
  display: DSI-1 1280x800 at (0,0)

This applies ONE precise device-name substitution. It does NOT rotate the
screen or alter Kivy, input calibration matrices, buttons, POS, FURS, ads,
display modes, system-wide labwc defaults, or the user's autostart.

Run as pi through SSH (not sudo):
  python3 Tropicarium_Touch_DSI_Mapping_V24.py --check
  python3 Tropicarium_Touch_DSI_Mapping_V24.py --apply
  sudo reboot
  python3 Tropicarium_Touch_DSI_Mapping_V24.py --status
  python3 Tropicarium_Touch_DSI_Mapping_V24.py --rollback
  sudo reboot

During first test, use harmless navigation/buttons, not a purchase or door.
"""
import argparse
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

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
CONF=Path("/home/pi/.config/labwc/rc.xml")
MARK=Path("/home/pi/.config/tropicarium/touch-dsi-v24.json")
BACKUPS=Path("/home/pi/.local/share/tropicarium-private/v24-touch")
OLD="6-0014 Goodix Capacitive TouchScreen"
NEW="10-0014 Goodix Capacitive TouchScreen"
OUTPUT="DSI-1"
KIND="Goodix Capacitive TouchScreen"

def fail(message):
    raise SystemExit("STOP: "+message)

def require(condition,message):
    if not condition:fail(message)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def validate_pi():
    require(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
            "Run as pi over SSH, not sudo")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium app directory missing")
    for item in ("Panel.py","Panel_backend_merged.py",
                 "Fiscalisation.py","bp_sent.txt"):
        p=APP/item
        require(p.is_file() and not p.is_symlink(),
                "Missing/unexpected symlink: "+str(p))
    backend=(APP/"Panel_backend_merged.py").read_text(
        encoding="utf-8",errors="replace")
    require("Tropicarium" in backend,"Not a Tropicarium installation")
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Expected Tropicarium working-grid marker missing")
    require(CONF.is_file() and not CONF.is_symlink(),
            "User labwc rc.xml missing or symlinked")
    require(CONF.resolve().is_relative_to(Path("/home/pi").resolve()),
            "Unexpected labwc config outside pi home")
    dsi=list(Path("/sys/class/drm").glob("card*-DSI-1/status"))
    require(dsi and any(p.read_text().strip()=="connected" for p in dsi),
            "DSI-1 is not connected")

def actual_goodix():
    found=[]
    for ev in sorted(Path("/sys/class/input").glob("event*")):
        name=ev/"device/name"
        try:
            if name.read_text().strip()!=KIND:continue
            resolved=str((ev/"device").resolve())
        except OSError:
            continue
        found.append((ev.name,resolved))
    require(len(found)==1,
            "Expected exactly one Goodix touchscreen; found "+str(len(found)))
    event,path=found[0]
    require("/i2c-10/10-0014/" in path,
            "Physical Goodix I2C bus/address differs from V23: "+path)
    return event,path

def touchscreen_rules(raw):
    try:
        root=ET.fromstring(raw)
    except ET.ParseError as exc:
        fail("rc.xml is not valid XML: "+str(exc))
    # labwc config root should be openbox_config.
    require(root.tag.rsplit("}",1)[-1]=="openbox_config",
            "Unexpected rc.xml XML root")
    rules=[el for el in root.iter()
           if el.tag.rsplit("}",1)[-1]=="touch"]
    return rules

def verify(raw,expected):
    rules=touchscreen_rules(raw)
    own=[el for el in rules if el.attrib.get("deviceName")==expected]
    require(len(own)==1,
            "Expected exactly one touch mapping for "+expected)
    target=own[0]
    require(target.attrib.get("mapToOutput")==OUTPUT,
            "Goodix mapping does not target DSI-1")
    require(target.attrib.get("mouseEmulation")=="yes",
            "Expected existing mouseEmulation=yes")
    other=NEW if expected==OLD else OLD
    require(all(el.attrib.get("deviceName")!=other for el in rules),
            "Both old and new Goodix touch mappings present")
    return len(rules)

def proposed(raw):
    verify(raw,OLD)
    text=raw.decode("utf-8")
    pattern=r'(?P<key>deviceName\s*=\s*)(?P<quote>["\x27])'+re.escape(OLD)+r'(?P=quote)'
    matches=list(re.finditer(pattern,text))
    require(len(matches)==1,
            "Expected exactly one deviceName attribute containing "+OLD)
    m=matches[0]
    # Replace ONLY the value inside the matching XML attribute.
    start,end=m.span()
    replacement=m.group("key")+m.group("quote")+NEW+m.group("quote")
    newtext=text[:start]+replacement+text[end:]
    changed=newtext.encode("utf-8")
    require(changed!=raw,"No changes proposed")
    verify(changed,NEW)
    return changed

def write_atomic(path,data):
    require(path.is_file() and not path.is_symlink(),
            "Unsafe write target: "+str(path))
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v24_",dir=path.parent)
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
    validate_pi()
    event,path=actual_goodix()
    raw=CONF.read_bytes()
    require(not MARK.exists(),"V24 already installed; use --status")
    new=proposed(raw)
    print("=== TROPICARIUM V24 GOODIX DSI-1 MAPPING FIX ===")
    print("PASS: physical device: "+event+" "+KIND)
    print("PASS: physical sysfs includes /i2c-10/10-0014/")
    print("PASS: existing rc.xml touch rule: "+OLD+" -> DSI-1")
    print("PASS: new rc.xml touch rule: "+NEW+" -> DSI-1")
    print("PASS: mouseEmulation=yes, all other rc.xml content identical")
    print("PASS: touch transformation, Kivy rotation, HDMI layout unchanged")
    print("CHECK ONLY. No changes.")
    return raw,new

def apply():
    raw,new=check()
    folder=BACKUPS/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    require(not folder.exists(),"Backup destination already exists")
    folder.mkdir(parents=True,mode=0o700,exist_ok=False)
    backup=folder/"rc.xml"
    backup.write_bytes(raw)
    backup.chmod(0o600)
    require(CONF.read_bytes()==raw,
            "rc.xml changed during preparation, no edits")
    write_atomic(CONF,new)
    record={
        "version":24,
        "config":str(CONF),
        "backup":str(backup),
        "before_sha256":sha(raw),
        "after_sha256":sha(new),
        "old_deviceName":OLD,
        "new_deviceName":NEW,
    }
    try:
        MARK.parent.mkdir(parents=True,exist_ok=True)
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(record,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if CONF.read_bytes()==new:
            write_atomic(CONF,raw)
        raise
    print("APPLIED: mapped the actual Goodix touchscreen to DSI-1.")
    print("Changed only:",CONF)
    print("Backup:",backup)
    print("NEXT: sudo reboot")
    print("Kivy and ads will still start via their existing services.")
    print("If touch remains offset, do NOT apply extra matrices yet.")

def status():
    validate_pi()
    event,path=actual_goodix()
    raw=CONF.read_bytes()
    rules=touchscreen_rules(raw)
    print("=== TROPICARIUM V24 TOUCH STATUS ===")
    print("Physical touchscreen:",event, path)
    for el in rules:
        if KIND in el.attrib.get("deviceName",""):
            print("Configured device:",el.attrib)
    print("V24 state marker present:",MARK.is_file())
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("rc.xml matches installed V24:",
              sha(raw)==record.get("after_sha256"))
    print("Status is read only.")

def rollback():
    validate_pi()
    require(MARK.is_file() and not MARK.is_symlink(),
            "V24 state marker missing")
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    require(record.get("config")==str(CONF),
            "Unexpected config path in state")
    require(backup.parent.parent==BACKUPS and
            backup.is_file() and not backup.is_symlink(),
            "Unexpected V24 backup path")
    original=backup.read_bytes()
    current=CONF.read_bytes()
    require(sha(original)==record["before_sha256"],
            "Backup checksum mismatch")
    require(sha(current)==record["after_sha256"],
            "rc.xml edited after V24, do not overwrite newer changes")
    verify(original,OLD)
    verify(current,NEW)
    write_atomic(CONF,original)
    MARK.unlink()
    print("RESTORED original labwc rc.xml (old touch rule).")
    print("Run sudo reboot to activate rollback.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for name in ("check","apply","status","rollback"):
        group.add_argument("--"+name,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
