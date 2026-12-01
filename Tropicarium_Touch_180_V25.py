#!/usr/bin/env python3
"""Tropicarium V25: Correct 180-degree mirrored Goodix touch coordinates.

The DSI-1 touch device mapping is already corrected by V24.
This adds a *device-specific* libinput calibration matrix to the user's
labwc rc.xml. It does NOT rotate either screen or modify Kivy.

    python3 /home/pi/Tropicarium_Touch_180_V25.py --check
    python3 /home/pi/Tropicarium_Touch_180_V25.py --apply
    sudo reboot
    python3 /home/pi/Tropicarium_Touch_180_V25.py --status

    # To undo:
    python3 /home/pi/Tropicarium_Touch_180_V25.py --rollback
    sudo reboot

Run as pi through SSH, NOT sudo (except for reboot).
Only labwc ~/.config/labwc/rc.xml is modified. No service changes, Kivy
edits, transactions, motor commands, accounts or adverts.

180-degree normalized touch matrix:
 -1  0  1
  0 -1  1
This is appropriate ONLY if the touchscreen is mirrored across BOTH the
horizontal and vertical axes (top-left activates bottom-right).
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
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
CONF=Path("/home/pi/.config/labwc/rc.xml")
SYSTEM_CONF=Path("/etc/xdg/labwc/rc.xml")
MARK=Path("/home/pi/.config/tropicarium/touch-calibration-v25.json")
BACKUP_DIR=Path("/home/pi/.local/share/tropicarium-private/v25-touch-180")
INPUT_DEVICE="Goodix Capacitive TouchScreen"
LABWC_NAME="10-0014 Goodix Capacitive TouchScreen"
OLD_NAME="6-0014 Goodix Capacitive TouchScreen"
MATRIX="-1 0 1 0 -1 1"
ROOT_TAGS={"openbox_config","labwc_config"}

def stop(why):
    raise SystemExit("STOP: "+why)

def need(x,why):
    if not x:stop(why)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def const(src,key):
    nodes=[n.value for n in ast.parse(src).body
           if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==key]
    need(len(nodes)==1,"Expected one top-level constant "+key)
    return ast.literal_eval(nodes[0])

def verify_installation():
    need(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
         "Use SSH as user pi, without sudo")
    need(ROOT.is_dir() and not ROOT.is_symlink(),
         "Tropicarium application not found")
    for filename in ("Panel.py","Panel_backend_merged.py",
                     "Fiscalisation.py","bp_sent.txt"):
        p=ROOT/filename
        need(p.is_file() and not p.is_symlink(),
             "Missing/unsafe source: "+str(p))
    need((ROOT/".tropicarium_v9_customer_grid_recursion").is_file(),
         "Working customer grid marker missing")
    panel=(ROOT/"Panel.py").read_text(encoding="utf-8")
    backend=(ROOT/"Panel_backend_merged.py").read_text(encoding="utf-8")
    fiscal=(ROOT/"Fiscalisation.py").read_text(encoding="utf-8")
    need(const(panel,"PANEL_TYPE")=="F",
         "Main module not F; stop to avoid targeting another machine")
    cfg=const(panel,"PANEL_TYPE_CONFIGS")
    for name,want in (("E",(9,5,4)),("E2",(9,4,5)),("F",(10,5,5))):
        need(tuple(cfg[name][k] for k in
                   ("visible_items","left_count","right_count"))==want,
             "Unexpected "+name+" item layout")
    need(const(panel,"PAYMENT_ENABLED") is True
         and str(const(panel,"PAYMENT_POS_ID"))=="25687777",
         "POS settings do not match Tropicarium V21")
    need(const(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
         "Backend identity not Tropicarium")
    need(const(backend,"RECEIPT_PRINTER_ENABLED") is False,
         "Unexpected active receipt printer")
    need({"bp_sent=0","allowed=0"}<=set(
        (ROOT/"bp_sent.txt").read_text(encoding="utf-8").splitlines()),
         "FURS premise state is not disabled")
    need("Tropicarium fiscalisation disabled" in fiscal,
         "FURS fail-closed guard missing")
    need(CONF.is_file() and not CONF.is_symlink(),
         "Pi user's labwc rc.xml missing or is a symlink")
    need(CONF.resolve().is_relative_to(Path("/home/pi").resolve()),
         "Unexpected labwc config path")
    dsi=list(Path("/sys/class/drm").glob("card*-DSI-1/status"))
    need(dsi and any(p.read_text(encoding="utf-8").strip()=="connected"
                     for p in dsi),
         "DSI-1 is not connected")

def actual_goodix():
    found=[]
    for ev in sorted(Path("/sys/class/input").glob("event*")):
        try:
            if (ev/"device/name").read_text().strip()==INPUT_DEVICE:
                found.append((ev.name,str((ev/"device").resolve())))
        except OSError:
            pass
    need(len(found)==1,
         "Expected exactly one Goodix touchscreen; found "+str(len(found)))
    event,path=found[0]
    need("/i2c-10/10-0014/" in path,
         "Goodix bus/address changed since V23: "+path)
    return event

def parse_xml(data):
    try:
        root=ET.fromstring(data)
    except ET.ParseError as exc:
        stop("Invalid labwc rc.xml: "+str(exc))
    need(root.tag.split("}")[-1] in ROOT_TAGS,
         "Unexpected root in labwc config: "+root.tag)
    return root

def childtag(el):
    return el.tag.split("}")[-1]

def touch_map(root):
    touches=[el for el in root.iter() if childtag(el)=="touch"]
    intended=[el for el in touches
              if el.attrib.get("deviceName")==LABWC_NAME]
    need(len(intended)==1,
         "Expected one Goodix 10-0014 touch mapping; found "+
         str(len(intended))+". Apply/verify V24 first.")
    item=intended[0]
    need(item.attrib.get("mapToOutput")=="DSI-1" and
         item.attrib.get("mouseEmulation")=="yes",
         "Goodix touch mapping differs from V24")
    need(all(el.attrib.get("deviceName")!=OLD_NAME for el in touches),
         "Old 6-0014 Goodix mapping still present")
    return item

def existing_calibration(root):
    profiles=[]
    for section in root.iter():
        if childtag(section)!="libinput":continue
        for device in section:
            if childtag(device)!="device":continue
            category=device.attrib.get("category","default")
            for c in device:
                if childtag(c)=="calibrationMatrix":
                    profiles.append((category,(c.text or "").strip()))
    return profiles

def check_udev(event):
    # A udev-installed calibration may combine unexpectedly with a labwc
    # matrix. Don't override or stack it; require manual review instead.
    cmd=["udevadm","info","--query=property","--name=/dev/input/"+event]
    try:
        result=subprocess.run(cmd,capture_output=True,text=True,
                              timeout=6,check=False)
    except (OSError,subprocess.TimeoutExpired):
        stop("Cannot check Goodix udev calibration")
    need(result.returncode==0,
         "Cannot read Goodix udev calibration")
    matches=[line for line in result.stdout.splitlines()
             if line.startswith("LIBINPUT_CALIBRATION_MATRIX=")]
    need(not matches,
         "Existing udev LIBINPUT_CALIBRATION_MATRIX detected; refuse stacking matrices")

def guard_calibration(root):
    entries=existing_calibration(root)
    for category,matrix in entries:
        if category in ("default","touch",INPUT_DEVICE,LABWC_NAME):
            stop("Existing labwc input calibration for "+category+
                 "; refusing to stack transformations")
    if SYSTEM_CONF.is_file():
        try:
            system_root=parse_xml(SYSTEM_CONF.read_bytes())
        except OSError:
            stop("Unable to read system labwc configuration")
        for category,matrix in existing_calibration(system_root):
            if category in ("default","touch",INPUT_DEVICE,LABWC_NAME):
                stop("System libinput calibration exists for "+category+
                     "; manual review needed before adding another")

def prepare():
    verify_installation()
    event=actual_goodix()
    raw=CONF.read_bytes()
    root=parse_xml(raw)
    touch_map(root)
    guard_calibration(root)
    check_udev(event)
    need(not MARK.exists(),"V25 already installed; use --status or --rollback")
    source=raw.decode("utf-8")
    # Keep every existing byte, adding one device-specific block only.
    # Place the profile at the end so specific settings take precedence.
    libinput=[el for el in root if childtag(el)=="libinput"]
    need(len(libinput)<=1,"Multiple libinput sections in user's rc.xml")
    block=(
        "\n    <!-- Tropicarium V25: Goodix 180-degree touch correction -->\n"
        '    <device category="'+INPUT_DEVICE+'">\n'
        "      <calibrationMatrix>"+MATRIX+"</calibrationMatrix>\n"
        "    </device>\n"
    )
    if libinput:
        # Only match a real closing XML tag, not a commented example.
        closing=list(re.finditer(r"</libinput\s*>",source))
        need(len(closing)==1,"Could not uniquely locate </libinput>")
        pos=closing[0].start()
        proposed=source[:pos]+block+source[pos:]
    else:
        # ElementTree expands the default Openbox namespace into
        # {http://openbox.org/3.4/rc}openbox_config. That expanded name
        # never appears verbatim in rc.xml. Match the literal local tag.
        endtag=root.tag.rsplit("}",1)[-1]
        closing=list(re.finditer(
            r"</\\s*(?:[A-Za-z_][\\w.-]*:)?"+re.escape(endtag)+r"\\s*>",
            source))
        need(len(closing)==1,
             "Could not uniquely locate closing labwc root tag "+endtag)
        pos=closing[0].start()
        block=(
            "\n  <libinput>\n"
            '    <!-- Tropicarium V25: Goodix 180-degree touch correction -->\n'
            '    <device category="'+INPUT_DEVICE+'">\n'
            "      <calibrationMatrix>"+MATRIX+"</calibrationMatrix>\n"
            "    </device>\n"
            "  </libinput>\n"
        )
        proposed=source[:pos]+block+source[pos:]
    changed=proposed.encode("utf-8")
    new_root=parse_xml(changed)
    touch_map(new_root)
    new_calibrations=existing_calibration(new_root)
    need(new_calibrations.count((INPUT_DEVICE,MATRIX))==1,
         "Post-patch Goodix matrix was not added exactly once")
    need(len(new_calibrations)==len(existing_calibration(root))+1,
         "Unrelated input profiles changed unexpectedly")
    print("=== TROPICARIUM V25 TOUCH 180-DEGREE CORRECTION ===")
    print("Goodix physical input:",event)
    print("PASS: existing V24 mapping: "+LABWC_NAME+" -> DSI-1")
    print("PASS: no competing udev/default/touch calibration matrix")
    print("PASS: adds device-specific libinput category: "+INPUT_DEVICE)
    print("PASS: matrix: "+MATRIX)
    print("PASS: all other rc.xml data left intact")
    print("PASS: F=5+5, E=5+4, E2=4+5, POS ID 25687777, FURS OFF")
    print("No changes to Kivy, ADS, XWayland, output rotation or credentials")
    return raw,changed

def atomic(path,data):
    need(path.is_file() and not path.is_symlink(),"Unsafe write target")
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v25_",dir=path.parent)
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

def apply():
    before,after=prepare()
    directory=BACKUP_DIR/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    need(not directory.exists(),"Backup destination exists")
    directory.mkdir(mode=0o700,parents=True,exist_ok=False)
    backup=directory/"rc.xml"
    backup.write_bytes(before)
    backup.chmod(0o600)
    need(CONF.read_bytes()==before,"rc.xml changed during preparation")
    atomic(CONF,after)
    record={"backup":str(backup),"before":sha(before),"after":sha(after),
            "matrix":MATRIX,"device":INPUT_DEVICE}
    try:
        MARK.parent.mkdir(parents=True,exist_ok=True)
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(record,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if CONF.read_bytes()==after:atomic(CONF,before)
        raise
    print("APPLIED: Goodix 180-degree calibration to labwc.")
    print("Backup:",backup)
    print("NEXT: sudo reboot")
    print("TEST: top-left should activate top-left (not bottom-right).")

def status():
    verify_installation()
    root=parse_xml(CONF.read_bytes())
    touch_map(root)
    print("V25 marker present:",MARK.is_file())
    print("User input calibrations:",existing_calibration(root))
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("rc.xml matches installed V25:",
              sha(CONF.read_bytes())==record.get("after"))
    print("Status read-only.")

def rollback():
    verify_installation()
    need(MARK.is_file() and not MARK.is_symlink(),"V25 marker missing")
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    need(backup.parent.parent==BACKUP_DIR and backup.is_file() and
         not backup.is_symlink(),"Backup path invalid")
    original=backup.read_bytes()
    current=CONF.read_bytes()
    need(sha(original)==record["before"],"Backup checksum mismatch")
    need(sha(current)==record["after"],
         "rc.xml changed after V25; refuse to overwrite newer edits")
    touch_map(parse_xml(original))
    touch_map(parse_xml(current))
    atomic(CONF,original)
    MARK.unlink()
    print("ROLLED BACK only V25 touch matrix.")
    print("Run sudo reboot to activate the restored mapping.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for action in ("check","apply","status","rollback"):
        group.add_argument("--"+action,action="store_true")
    args=parser.parse_args()
    if args.check:
        prepare()
        print("DRY RUN ONLY: no file changed.")
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
