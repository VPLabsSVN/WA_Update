#!/usr/bin/env python3
"""Tropicarium V13: repair reboot autostart + hide Kivy cursor + disable desktop OSK.

Only upgrades the NEW Tropicarium V12.1 user-level service/runner on the Pi.
Does not touch Orhideja, PLC/ESP, POS, fiscalisation or admin accounts.

Usage (run as pi, not sudo):
  python3 Tropicarium_Boot_Cursor_Keyboard_V13.py --check
  python3 Tropicarium_Boot_Cursor_Keyboard_V13.py --install
  python3 Tropicarium_Boot_Cursor_Keyboard_V13.py --restart
  python3 Tropicarium_Boot_Cursor_Keyboard_V13.py --status
  python3 Tropicarium_Boot_Cursor_Keyboard_V13.py --rollback

Desktop autologin is separate: sudo raspi-config nonint do_boot_behaviour B4
User-level service starts on default.target and also via labwc autostart.
It waits for XWayland (the *known working* DISPLAY=:0) before launching.
Kivy's custom admin keypad is preserved. Hardware keyboard and SSH preserved.
"""
from pathlib import Path
import argparse
import ast
from datetime import datetime, timezone
import json
import os
import pwd
import shutil
import stat
import subprocess
import tempfile

HOME = Path("/home/pi")
APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
UNIT_NAME = "tropicarium-kiosk.service"
UNIT = HOME/".config/systemd/user"/UNIT_NAME
RUNNER = HOME/".local/bin/tropicarium-kiosk-run.sh"
OSK = HOME/".config/autostart/squeekboard.desktop"
STATE = HOME/".config/tropicarium/v13_boot_cursor_keyboard_state.json"
OLDER_PREVIEW = HOME/".config/tropicarium/preview-boot-enabled"
BASENAME = "tropicarium_v13"
INSERT_AFTER = "export PYTHONUNBUFFERED=1"
KIVY_ENV = (
    "export KCFG_GRAPHICS_SHOW_CURSOR=0\n"
    "export KCFG_KIVY_KEYBOARD_MODE=system"
)
INSTALL_BLOCK = "\n[Install]\nWantedBy=default.target\n"
OSK_OVERRIDE = (
    "[Desktop Entry]\n"
    "Type=Application\n"
    "Name=Squeekboard\n"
    "Hidden=true\n"
    "# Tropicarium V13: user override for desktop on-screen keyboard.\n"
)

def stop(message):
    raise SystemExit("STOP: "+message)

def require(condition, message):
    if not condition: stop(message)

def run(args, timeout=20):
    try:
        p = subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        return p.returncode,p.stdout.strip(),p.stderr.strip()
    except (OSError,subprocess.TimeoutExpired) as exc:
        return 99,"",type(exc).__name__

def setting(code, name):
    hits = [
        n.value for n in ast.parse(code).body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name) and t.id==name
    ]
    require(len(hits)==1,"Expected one "+name+" constant")
    return ast.literal_eval(hits[0])

def user_check():
    require(os.geteuid()!=0,"Run as pi (not sudo)")
    p=pwd.getpwnam("pi")
    require(os.getuid()==p.pw_uid and p.pw_dir==str(HOME),
            "This script is for the logged-in pi user")

def valid_file(path):
    require(path.is_file() and not path.is_symlink(),
            "Missing or unexpected symlink: "+str(path))

def safety():
    user_check()
    require(not OLDER_PREVIEW.exists(),
            "Old OFFLINE preview boot still active; disable it first")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium standard application missing")
    panel=APP/"Panel.py"
    backend=APP/"Panel_backend_merged.py"
    fiscal=APP/"Fiscalisation.py"
    bp=APP/"bp_sent.txt"
    for f in (panel,backend,fiscal,bp,APP/"bouquetmat_launcher.py"):
        valid_file(f)
    interpreter=APP/"venv/bin/python"
    require(interpreter.is_file() and os.access(interpreter,os.X_OK),
            "Kivy venv interpreter missing (normal Python symlink accepted)")
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Verified V9 customer-grid fix missing")
    base=panel.read_text(encoding="utf-8")
    back=backend.read_text(encoding="utf-8")
    fis=fiscal.read_text(encoding="utf-8")
    cfg=setting(base,"PANEL_TYPE_CONFIGS")
    require(setting(base,"PANEL_TYPE")=="F", "Main module is not F")
    require(tuple(cfg["F"][k] for k in ("visible_items","left_count","right_count"))==(10,5,5),
            "Main F configuration changed")
    require(tuple(cfg["E"][k] for k in ("visible_items","left_count","right_count"))==(9,5,4),
            "Side E configuration changed")
    require(setting(base,"PAYMENT_ENABLED") is False,"PAYMENT_ENABLED is not False")
    require(setting(back,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Wrong backend identity")
    require(setting(back,"RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer enabled")
    require({"bp_sent=0","allowed=0"} <= set(bp.read_text().splitlines()),
            "BP/FURS registration is enabled")
    require("Tropicarium fiscalisation disabled" in fis,
            "Fail-closed fiscalisation guard missing")
    valid_file(UNIT)
    valid_file(RUNNER)
    service=UNIT.read_text(encoding="utf-8")
    runner=RUNNER.read_text(encoding="utf-8")
    require("Description=Tropicarium Kivy kiosk" in service,
            "Unexpected user systemd service")
    require(("ExecStart="+str(RUNNER)) in service,
            "Service is not starting expected runner")
    require("Restart=always" in service,
            "Service restart safety not configured")
    require("KIVY_WINDOW=sdl2" in runner and
            "SDL_VIDEODRIVER=x11" in runner and
            "DISPLAY=:0" in runner and
            str(APP/"bouquetmat_launcher.py") in runner,
            "Runner is not the known working XWayland Kivy launcher")
    require(run(["systemctl","--user","show",UNIT_NAME,"--property=LoadState"])[1]
            .find("LoadState=loaded")>=0,"User service is not loaded")
    return service,runner

def status():
    user_check()
    print("===== TROPICARIUM BOOT / UI STATUS =====")
    for label,unit in (("Tropicarium user service",UNIT_NAME),):
        rc,out,err=run(["systemctl","--user","show",unit,
            "--property=LoadState,ActiveState,SubState,UnitFileState",
            "--no-pager"])
        print(label+":",out.replace("\n",", ") if out else err)
        rc,out,err=run(["systemctl","--user","is-enabled",unit])
        print("Enabled on user default.target:",out if out else "(unknown)")
    rc,out,_=run(["systemctl","get-default"])
    print("System default target:",out)
    rc,out,_=run(["systemctl","is-active","display-manager.service"])
    print("Desktop display-manager:",out)
    rc,out,_=run(["loginctl","show-user","pi","--property=State,Linger"])
    print("Pi user login state:",out.replace("\n",", "))
    rc,out,_=run(["ps","-eo","comm="])
    print("labwc process present:",any(line.strip() in ("labwc","rpd-labwc") for line in out.splitlines()))
    print("Old preview boot marker present:",OLDER_PREVIEW.exists())
    print("V13 configuration installed:",STATE.is_file())
    if RUNNER.is_file():
        source=RUNNER.read_text(encoding="utf-8")
        print("Cursor disabled in service runner:", "KCFG_GRAPHICS_SHOW_CURSOR=0" in source)
        print("Kivy virtual keyboard disabled:", "KCFG_KIVY_KEYBOARD_MODE=system" in source)
    print("Squeekboard user autostart disabled:",OSK.is_file() and "Hidden=true" in OSK.read_text(errors="replace"))
    print("Desktop autologin is NOT inferred from graphical.target.")
    print("Check in: sudo raspi-config -> System Options -> Boot / Auto Login -> Desktop Autologin")
    return

def save_atomic(path,content,mode):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".tropicarium_v13_",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(tmp,mode)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def already_running_user_unit():
    rc,out,_=run(["systemctl","--user","is-active",UNIT_NAME])
    return rc==0 and out=="active"

def install():
    require(not STATE.exists(),"V13 already installed; use --status or --rollback")
    old_unit,old_runner=safety()
    require(old_runner.count(INSERT_AFTER)==1,
            "Runner missing unique environment insert anchor")
    require(KIVY_ENV not in old_runner,
            "Runner already has these UI settings")
    require("[Install]" not in old_unit,
            "Service already has [Install] section; inspect current setup")
    require(not OSK.is_symlink(),"Unsafe Squeekboard user override symlink")
    osk_existed=OSK.exists()
    if osk_existed:
        valid_file(OSK)
        content=OSK.read_text(encoding="utf-8")
        require(OSK_OVERRIDE.strip()==content.strip(),
                "Existing Squeekboard user override is custom; avoid overwriting it")
    new_runner=old_runner.replace(INSERT_AFTER,INSERT_AFTER+"\n"+KIVY_ENV,1)
    new_unit=old_unit.rstrip("\n")+INSTALL_BLOCK
    require(new_runner!=old_runner and new_unit!=old_unit,"No effective changes")
    if osk_existed:
        print("INFO: compatible Squeekboard override already installed")
    print("PASS: verified old V12.1 unit and known working XWayland runner")
    print("PASS: normal F 5+5, E 5+4, POS off, FURS off")
    print("PASS: will enable user service at default.target")
    print("PASS: Kivy cursor hidden and Kivy virtual keyboard set to system")
    print("PASS: only desktop Squeekboard OSK hidden; physical keyboard/SSH intact")
    if already_running_user_unit():
        print("INFO: kiosk is already running under systemd. Install will not stop it.")
    backup_dir=STATE.parent/("v13_backup_"+datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ"))
    require(not backup_dir.exists(),"Backup destination exists")
    backup_dir.mkdir(mode=0o700,parents=True,exist_ok=False)
    shutil.copy2(UNIT,backup_dir/"tropicarium-kiosk.service")
    shutil.copy2(RUNNER,backup_dir/"tropicarium-kiosk-run.sh")
    (backup_dir/"tropicarium-kiosk.service").chmod(0o600)
    (backup_dir/"tropicarium-kiosk-run.sh").chmod(0o600)
    try:
        save_atomic(RUNNER,new_runner,0o700)
        save_atomic(UNIT,new_unit,0o600)
        if not osk_existed:
            save_atomic(OSK,OSK_OVERRIDE,0o644)
        rc,out,err=run(["systemctl","--user","daemon-reload"])
        require(rc==0,"systemd user daemon-reload failed: "+err)
        rc,out,err=run(["systemctl","--user","enable",UNIT_NAME])
        require(rc==0,"systemd user enable failed: "+err)
        save_atomic(STATE,json.dumps({
            "version":13,"backup_dir":str(backup_dir),
            "osk_existed":osk_existed,
        },indent=2)+"\n",0o600)
    except BaseException:
        shutil.copy2(backup_dir/"tropicarium-kiosk.service",UNIT)
        shutil.copy2(backup_dir/"tropicarium-kiosk-run.sh",RUNNER)
        if not osk_existed and OSK.exists():
            OSK.unlink()
        run(["systemctl","--user","daemon-reload"])
        raise
    print("INSTALLED: Tropicarium V13. Backup:",backup_dir)
    print("Service enabled for pi user systemd manager at login.")
    print("Kivy cursor/virtual keyboard changes take effect after --restart.")
    print("Desktop autologin MUST be enabled separately:")
    print("  sudo raspi-config nonint do_boot_behaviour B4")
    print("Then reboot and check kiosk startup; SSH remains enabled.")

def restart():
    safety()
    require(STATE.is_file(),"Install V13 before restart")
    # Refuse starting a second Kivy process while some other manual kiosk runs.
    rc,lines,err=run(["ps","-eo","pid=,args="])
    require(rc==0,"Cannot inspect running processes: "+err)
    service_active=already_running_user_unit()
    if not service_active:
        non_service=[line for line in lines.splitlines()
                     if ("bouquetmat_launcher.py" in line or "Panel_backend_merged.py" in line)
                     and "python" in line.lower()]
        require(not non_service,
                "Another manual kiosk is running; close it first")
    rc,out,err=run(["systemctl","--user","restart",UNIT_NAME],timeout=30)
    require(rc==0,"Restart failed: "+err)
    print("RESTART REQUESTED via user systemd. Inspect:")
    print("systemctl --user status tropicarium-kiosk.service --no-pager")
    print("journalctl --user -u tropicarium-kiosk.service -b -n 40 --no-pager")

def rollback():
    user_check()
    require(STATE.is_file() and not STATE.is_symlink(),
            "V13 marker not found")
    state=json.loads(STATE.read_text(encoding="utf-8"))
    backup_dir=Path(state["backup_dir"])
    require(backup_dir.parent==STATE.parent and backup_dir.is_dir() and not backup_dir.is_symlink(),
            "Backup directory is unexpected")
    for f in ("tropicarium-kiosk.service","tropicarium-kiosk-run.sh"):
        valid_file(backup_dir/f)
    rc,out,err=run(["systemctl","--user","disable",UNIT_NAME])
    require(rc==0,"Failed disabling user service: "+err)
    shutil.copy2(backup_dir/"tropicarium-kiosk.service",UNIT)
    shutil.copy2(backup_dir/"tropicarium-kiosk-run.sh",RUNNER)
    if not state["osk_existed"] and OSK.exists():
        valid_file(OSK)
        require(OSK.read_text(encoding="utf-8")==OSK_OVERRIDE,
                "Squeekboard override changed since install; inspect before remove")
        OSK.unlink()
    rc,out,err=run(["systemctl","--user","daemon-reload"])
    require(rc==0,"Reload failed: "+err)
    STATE.unlink()
    print("V13 ROLLED BACK to V12.1, preserving user's labwc autostart.")
    print("Already-running kiosk must be restarted for UI changes to revert.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for opt in ("check","install","restart","status","rollback"):
        group.add_argument("--"+opt,action="store_true")
    args=parser.parse_args()
    if args.status:
        status()
    elif args.check:
        status()
        safety()
        print("CHECK PASS: Existing service and all safety gates valid.")
        print("No files changed.")
    elif args.install:
        install()
    elif args.restart:
        restart()
    else:
        rollback()

if __name__=="__main__":
    main()
