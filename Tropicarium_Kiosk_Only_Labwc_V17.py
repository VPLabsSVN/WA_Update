#!/usr/bin/env python3
"""Tropicarium V17: disable desktop shell, KEEP labwc/Wayland/XWayland.

Pi checks:
  python3 /home/pi/Tropicarium_Kiosk_Only_Labwc_V17.py --check
Apply ONLY after a passing check:
  sudo python3 /home/pi/Tropicarium_Kiosk_Only_Labwc_V17.py --install
  sudo reboot
Restore with SSH:
  sudo python3 /home/pi/Tropicarium_Kiosk_Only_Labwc_V17.py --rollback
  sudo reboot

Leaves LightDM desktop-autologin (B4), labwc compositor, XWayland,
Pi Connect, system XDG autostart services, SSH, Kivy, and MPV ADS intact.
Only comments out known desktop *shell* launch commands (taskbar and
desktop-icon/wallpaper launchers) in /etc/xdg/labwc/autostart.
Fail-closed if the installation does not match expected Tropicarium setup.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
SYSTEM=Path("/etc/xdg/labwc/autostart")
USER=Path("/home/pi/.config/labwc/autostart")
USER_UNITS=Path("/home/pi/.config/systemd/user")
BACKUP_DIR=Path("/var/lib/tropicarium/kiosk-only-labwc-v17")
MARK=BACKUP_DIR/"state.json"
TAG="# TROPICARIUM-V17-DISABLED-DESKTOP-SHELL: "

def fail(why):
    raise SystemExit("STOP: "+why)

def require(condition,why):
    if not condition:fail(why)

def safe_regular(p):
    require(p.is_file() and not p.is_symlink(),
            "Missing/unsafe file: "+str(p))

def get_value(src, key):
    vals=[node.value for node in ast.parse(src).body
          if isinstance(node,ast.Assign)
          for t in node.targets
          if isinstance(t,ast.Name) and t.id==key]
    require(len(vals)==1,"Unexpected number of "+key+" definitions")
    return ast.literal_eval(vals[0])

def installation_safety():
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium installation not found")
    for filename in ("Panel.py","Panel_backend_merged.py",
                     "Fiscalisation.py","bp_sent.txt"):
        safe_regular(APP/filename)
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Verified Tropicarium V9 marker missing")
    panel=(APP/"Panel.py").read_text(encoding="utf-8")
    back=(APP/"Panel_backend_merged.py").read_text(encoding="utf-8")
    fiscal=(APP/"Fiscalisation.py").read_text(encoding="utf-8")
    layout=get_value(panel,"PANEL_TYPE_CONFIGS")
    require(get_value(panel,"PANEL_TYPE")=="F", "Main module is not F")
    require(tuple(layout["F"][k] for k in ("visible_items","left_count","right_count"))==(10,5,5)
            and tuple(layout["E"][k] for k in ("visible_items","left_count","right_count"))==(9,5,4),
            "E/F module layout differs from Tropicarium")
    require(get_value(panel,"PAYMENT_ENABLED") is False,"POS is not disabled")
    require(get_value(back,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Wrong backend identity (not Tropicarium)")
    require(get_value(back,"RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer not disabled")
    require({"bp_sent=0","allowed=0"} <=
            set((APP/"bp_sent.txt").read_text(encoding="utf-8").splitlines()),
            "BP/FURS registration is not disabled")
    require("Tropicarium fiscalisation disabled" in fiscal,
            "FURS hard guard missing")
    require((APP/".tropicarium_v9_customer_grid_recursion").exists(),
            "V9 not confirmed")
    for name in ("tropicarium-kiosk.service","tropicarium-ads.service"):
        path=USER_UNITS/name
        safe_regular(path)
        require("Description=Tropicarium" in path.read_text(encoding="utf-8"),
                "Unexpected user service: "+name)
        wanted=USER_UNITS/"default.target.wants"/name
        require(wanted.is_symlink(),"Not enabled at login: "+name)
    safe_regular(USER)
    require("# >>> TROPICARIUM V12 KIOSK AUTOSTART >>>" in
            USER.read_text(encoding="utf-8"),
            "User labwc autostart hook missing; cannot guarantee kiosk")
    safe_regular(SYSTEM)
    require(not (Path("/home/pi/.config/tropicarium/preview-boot-enabled")).exists(),
            "Older offline preview boot marker present")
    return True

def desktop_kind(line):
    stripped=line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    # Match only known Raspberry Pi desktop shell launchers. Leave the XDG
    # autostart dispatcher alone: Pi Connect may depend upon its .desktop hooks.
    if re.search(r"(?<![\w-])wf-panel-pi(?![\w-])",stripped):
        return "wf-panel-pi taskbar"
    if re.search(r"(?<![\w-])pcmanfm(?![\w-])",stripped) and "--desktop" in stripped:
        return "pcmanfm desktop/wallpaper"
    if re.search(r"(?<![\w-])rpd-wallpaper(?![\w-])",stripped):
        return "rpd-wallpaper"
    return None

def analyze(data):
    text=data.decode("utf-8")
    matches=[]
    for number,line in enumerate(text.splitlines(keepends=True),1):
        kind=desktop_kind(line)
        if kind:
            matches.append((number,kind))
    return matches

def patched(data):
    lines=data.decode("utf-8").splitlines(keepends=True)
    result=[]
    for line in lines:
        result.append(TAG+line if desktop_kind(line) else line)
    modified="".join(result).encode("utf-8")
    require(modified!=data, "No known desktop shell launchers found; no modifications")
    return modified

def digest(data):
    return hashlib.sha256(data).hexdigest()

def atomic_write(path,data,stat_info):
    fd,tmp=tempfile.mkstemp(prefix=".tropicarium_v17_",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp,stat.S_IMODE(stat_info.st_mode))
        os.chown(tmp,stat_info.st_uid,stat_info.st_gid)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def status():
    installation_safety()
    print("=== TROPICARIUM KIOSK-ONLY / DESKTOP SHELL V17 ===")
    print("Labwc compositor remains installed and required.")
    print("LightDM desktop autologin, XWayland, Pi Connect remain intact.")
    print("Current system autostart:",SYSTEM)
    data=SYSTEM.read_bytes()
    matches=analyze(data)
    if matches:
        print("Desktop launch commands to disable on next reboot:")
        for number,what in matches:
            print("  line",number,":",what)
    else:
        print("No active known desktop shell commands in system autostart.")
    user_hook=USER.read_text()
    print("V12 kiosk labwc hook:", "present" if "TROPICARIUM V12 KIOSK AUTOSTART" in user_hook else "missing")
    print("V17 marker:",MARK.exists())
    if MARK.exists():
        safe_regular(MARK)
        try:
            state=json.loads(MARK.read_text(encoding="utf-8"))
            print("Installed patch matches current file:",
                  digest(data)==state.get("after_sha256"))
        except PermissionError:
            print("Root-owned V17 state exists; use sudo --status for checksum details.")
        print("Original patch preserved in private root backup.")
    print("No files altered by --check or --status.")

def install():
    require(os.geteuid()==0,"Install requires sudo")
    installation_safety()
    require(not MARK.exists(),"V17 already installed; use --status or --rollback")
    require(not BACKUP_DIR.exists(),
            "V17 backup directory already exists; inspect before proceeding")
    data=SYSTEM.read_bytes()
    hits=analyze(data)
    require(len(hits)>0,
            "No recognized desktop shell launch commands in /etc/xdg/labwc/autostart")
    print("PASS: Tropicarium F/E, services, POS/FURS and user autostart verified")
    print("Desktop launchers to disable:")
    for line,kind in hits:print("  line",line,":",kind)
    # No changes to LightDM, boot target, XDG autostart, Wayland or applications.
    original_stat=SYSTEM.stat()
    change=patched(data)
    require(analyze(change)==[],"Patch did not disable all known desktop shell lines")
    BACKUP_DIR.mkdir(parents=True,mode=0o700,exist_ok=False)
    backup=BACKUP_DIR/("autostart_before_v17_"+
           datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")+".bak")
    backup.write_bytes(data)
    backup.chmod(0o600)
    state={
        "system_autostart":str(SYSTEM),
        "backup":str(backup),
        "before_sha256":digest(data),
        "after_sha256":digest(change),
        "disabled":hits,
    }
    try:
        atomic_write(SYSTEM,change,original_stat)
        with MARK.open("x",encoding="utf-8") as f:
            json.dump(state,f,indent=2)
            f.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if SYSTEM.read_bytes()==change:
            atomic_write(SYSTEM,data,original_stat)
        raise
    print("INSTALLED: desktop shell will not autostart after next graphical login.")
    print("Kept: labwc, XWayland, Pi Connect, SSH, Tropicarium Kivy + MPV.")
    print("NEXT: sudo reboot")
    print("Rollback: sudo python3 /home/pi/Tropicarium_Kiosk_Only_Labwc_V17.py --rollback")

def rollback():
    require(os.geteuid()==0,"Rollback requires sudo")
    require(MARK.is_file() and not MARK.is_symlink(),"V17 marker absent")
    state=json.loads(MARK.read_text(encoding="utf-8"))
    require(state.get("system_autostart")==str(SYSTEM),
            "Unexpected autostart path in marker")
    backup=Path(state["backup"])
    require(backup.parent==BACKUP_DIR,"Unexpected backup path")
    safe_regular(backup)
    safe_regular(SYSTEM)
    original=backup.read_bytes()
    current=SYSTEM.read_bytes()
    require(digest(original)==state["before_sha256"],
            "Backup checksum mismatch")
    require(digest(current)==state["after_sha256"],
            "System autostart changed after install, manual reconciliation needed")
    atomic_write(SYSTEM,original,SYSTEM.stat())
    MARK.unlink()
    print("ROLLBACK COMPLETED: original system labwc autostart restored.")
    print("Reboot: sudo reboot")

def main():
    parser=argparse.ArgumentParser()
    args=parser.add_mutually_exclusive_group(required=True)
    for n in ("check","status","install","rollback"):
        args.add_argument("--"+n,action="store_true")
    options=parser.parse_args()
    if options.check or options.status:
        status()
    elif options.install:
        install()
    else:
        rollback()

if __name__=="__main__":
    main()
