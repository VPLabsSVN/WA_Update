#!/usr/bin/env python3
"""Tropicarium V12.1: safe Kivy autostart in the VERIFIED labwc/XWayland session.

Pi usage:
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --check
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --install
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --start
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --status
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --stop
  python3 Tropicarium_Kiosk_Autostart_V12_1.py --remove

Installs a *user* systemd unit, started from the user's labwc autostart.
It does not enable default.target service startup (would race XWayland).
Requires desktop autologin to start automatically after cold boot.
This is NOT console-only Xorg mode; migrate separately after boot test.
Preserves existing labwc autostart, never starts payments/ads/FURS.
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL = APP/"Panel.py"
BACKEND = APP/"Panel_backend_merged.py"
FISCAL = APP/"Fiscalisation.py"
STATE = APP/"bp_sent.txt"
LAUNCHER = APP/"bouquetmat_launcher.py"
UNIT_NAME = "tropicarium-kiosk.service"
MARK_START = "# >>> TROPICARIUM V12 KIOSK AUTOSTART >>>"
MARK_END = "# <<< TROPICARIUM V12 KIOSK AUTOSTART <<<"
PREVIEW_MARKER = Path("/home/pi/.config/tropicarium/preview-boot-enabled")

def abort(message):
    raise SystemExit("STOP: " + message)

def ensure(condition, message):
    if not condition: abort(message)

def command(argv, timeout=15):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()

def parse_setting(source, name):
    hits = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    hits.append(node.value)
    ensure(len(hits) == 1, "Expected a single setting: "+name)
    return ast.literal_eval(hits[0])

def user_and_paths():
    ensure(os.geteuid() != 0, "Run as pi, without sudo")
    account = pwd.getpwnam("pi")
    ensure(os.getuid() == account.pw_uid, "Must run as pi")
    home = Path(account.pw_dir)
    ensure(home == Path("/home/pi"), "Unexpected pi home path")
    base = home/".config"
    labwc = base/"labwc"/"autostart"
    unit = base/"systemd"/"user"/UNIT_NAME
    runner = home/".local"/"bin"/"tropicarium-kiosk-run.sh"
    backups = base/"tropicarium"/"autostart-backups"
    return home, labwc, unit, runner, backups, account.pw_uid

def app_safety():
    ensure(APP.is_dir() and not APP.is_symlink(), "Tropicarium installation missing")
    # Virtual environments normally symlink bin/python to the system Python.
    # Check source/config files for symlinks, but allow a valid executable
    # interpreter symlink. Refusing this normal venv layout blocked V12.
    for path in (PANEL, BACKEND, FISCAL, STATE, LAUNCHER):
        ensure(path.is_file() and not path.is_symlink(),
               "Missing or unsafe application file: "+str(path))
    interpreter = APP/"venv/bin/python"
    ensure(interpreter.is_file() and os.access(interpreter, os.X_OK)
           and interpreter.resolve().is_file(),
           "Missing or non-executable virtual environment Python: "+str(interpreter))
    print("PASS: venv Python executable (symlinks allowed):", interpreter.resolve())
    ensure((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
           "Verified Tropicarium V9 marker missing")
    panel_source = PANEL.read_text(encoding="utf-8")
    backend = BACKEND.read_text(encoding="utf-8")
    fiscal = FISCAL.read_text(encoding="utf-8")
    ensure(parse_setting(panel_source,"PANEL_TYPE")=="F", "Main panel is not F")
    conf = parse_setting(panel_source,"PANEL_TYPE_CONFIGS")
    ensure((conf["F"]["visible_items"],conf["F"]["left_count"],conf["F"]["right_count"])==(10,5,5),
           "Main F layout unexpected")
    ensure((conf["E"]["visible_items"],conf["E"]["left_count"],conf["E"]["right_count"])==(9,5,4),
           "Side E layout unexpected")
    ensure(parse_setting(panel_source,"PAYMENT_ENABLED") is False,
           "PAYMENT_ENABLED not False; abort")
    ensure(parse_setting(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
           "Backend identity not Tropicarium")
    ensure(parse_setting(backend,"RECEIPT_PRINTER_ENABLED") is False,
           "Receipt printer enabled; abort")
    ensure({"bp_sent=0","allowed=0"} <=
           set(STATE.read_text(encoding="utf-8").splitlines()),
           "FURS/BP state not disabled")
    ensure("Tropicarium fiscalisation disabled" in fiscal,
           "Fiscalization hard guard not found")
    ensure(shutil.which("xset") is not None, "Install x11-xserver-utils (xset) first")
    ensure(not PREVIEW_MARKER.exists(),
           "Old OFFLINE preview boot marker is active. First run: python3 /home/pi/Tropicarium_Desktopless_Preview_Boot_V1.py --disable")
    return "PASS: F=5+5, E=5+4, POS off, FURS off, backend Tropicarium"

def kiosk_running():
    status, stdout, _ = command(["ps","-eo","args="])
    if status != 0:
        return False
    return any(("bouquetmat_launcher.py" in line or "Panel_backend_merged.py" in line)
               and "python" in line.lower() for line in stdout.splitlines())

def runner_text(uid):
    return """#!/bin/sh
# Tropicarium Kivy full kiosk, verified XWayland runtime.
set -eu
export DISPLAY=:0
export XAUTHORITY=/home/pi/.Xauthority
export XDG_RUNTIME_DIR=/run/user/"""+str(uid)+"""
export SDL_VIDEODRIVER=x11
export KIVY_WINDOW=sdl2
export PYTHONUNBUFFERED=1
cd /home/wa_stopshop_mb/WA/Main_program/Fis
# Wait for the graphical session after login; XWayland can be late.
n=0
until xset q >/dev/null 2>&1; do
    n=$((n+1))
    if [ "$n" -gt 90 ]; then
        echo "Tropicarium: X display not available; restarting service"
        exit 1
    fi
    sleep 2
done
exec /home/wa_stopshop_mb/WA/Main_program/Fis/venv/bin/python -u /home/wa_stopshop_mb/WA/Main_program/Fis/bouquetmat_launcher.py
"""

def unit_text(runner):
    return """[Unit]
Description=Tropicarium Kivy kiosk (full application, XWayland)
Documentation=man:systemd.service(5)

[Service]
Type=simple
WorkingDirectory=/home/wa_stopshop_mb/WA/Main_program/Fis
ExecStart="""+str(runner)+"""
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=20
NoNewPrivileges=yes

# This unit is intentionally started by labwc autostart, NOT enabled at
# default.target: graphical X authentication must exist first.
"""

def autostart_block():
    return ("\n"+MARK_START+"\n"
            "# Start exactly one user-systemd kiosk after labwc login.\n"
            "systemctl --user start tropicarium-kiosk.service &\n"
            +MARK_END+"\n")

def inspect():
    home, labwc, unit, runner, backups, uid = user_and_paths()
    print("AUTOSTART STATUS")
    print("Installed unit:", unit.exists())
    print("Installed runner:", runner.exists())
    print("Labwc autostart:", labwc if labwc.exists() else "(missing)")
    text = labwc.read_text(encoding="utf-8") if labwc.is_file() else ""
    print("Labwc V12 tag:",MARK_START in text and MARK_END in text)
    print("Old preview boot marker:",PREVIEW_MARKER.exists())
    rc,out,_ = command(["systemctl","get-default"])
    print("System default boot target:",out if rc==0 else "(unavailable)")
    rc,out,_ = command(["systemctl","--user","show",UNIT_NAME,
                        "--property=LoadState,ActiveState,SubState,UnitFileState",
                        "--no-pager"])
    print("User unit:",out.replace("\n",", ") if out else "(unavailable)")
    print("Kiosk manually running:",kiosk_running())
    print("NOTE: automatic startup requires labwc desktop AUTLOGIN; this script does not change it.")
    return home,labwc,unit,runner,backups,uid

def install():
    home,labwc,unit,runner,backups,uid=inspect()
    print(app_safety())
    ensure(not kiosk_running(), "Kiosk still manually running; stop it with Ctrl+C")
    ensure(not unit.exists() and not unit.is_symlink(), "Existing kiosk unit; refuse overwrite")
    ensure(not runner.exists() and not runner.is_symlink(), "Existing kiosk runner; refuse overwrite")
    ensure(not labwc.is_symlink(), "Labwc autostart is a symlink; refuse edit")
    if labwc.exists():
        ensure(labwc.is_file(), "Labwc autostart is not a regular file")
        current=labwc.read_text(encoding="utf-8")
    else:
        current="#!/bin/sh\n"
    ensure(MARK_START not in current and MARK_END not in current,
           "V12 block already exists or is damaged")
    rc,boot,_=command(["systemctl","get-default"])
    ensure(rc==0 and boot=="graphical.target",
           "Boot target is not graphical.target. For this XWayland method, set graphical desktop boot first.")
    ensure(Path("/etc/xdg/labwc/autostart").is_file()
           or Path("/usr/bin/labwc").exists(),
           "Labwc session not detected. Do not install untested startup.")
    backups.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup=backups/("labwc_before_v12_"+datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")+".bak")
    ensure(not backup.exists(), "Backup path already exists")
    if labwc.exists():
        shutil.copy2(labwc,backup)
    else:
        backup.write_text("",encoding="utf-8")
    backup.chmod(0o600)
    runner.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    unit.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    labwc.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    try:
        with runner.open("x",encoding="utf-8") as file:
            file.write(runner_text(uid))
        runner.chmod(0o700)
        with unit.open("x",encoding="utf-8") as file:
            file.write(unit_text(runner))
        unit.chmod(0o600)
        with labwc.open("w",encoding="utf-8") as file:
            file.write(current.rstrip("\n")+"\n"+autostart_block())
        labwc.chmod(labwc.stat().st_mode | stat.S_IXUSR)
        rc,out,err=command(["systemctl","--user","daemon-reload"])
        ensure(rc==0, "systemd user daemon-reload failed: "+err)
    except BaseException:
        for path in (unit,runner):
            if path.exists(): path.unlink()
        if labwc.exists():
            if backup.stat().st_size:
                shutil.copy2(backup,labwc)
            else:
                labwc.unlink()
        raise
    print("INSTALLED: user unit + labwc autostart trigger")
    print("BACKUP:",backup)
    print("NOT STARTED yet. Run --start to test; then reboot to test boot behavior.")
    print("If the desktop requires a password at boot, configure Desktop Autologin in raspi-config.")

def remove():
    home,labwc,unit,runner,backups,uid=inspect()
    rc,out,err=command(["systemctl","--user","stop",UNIT_NAME])
    print("Stop service:", "OK" if rc==0 else err)
    if labwc.exists() and labwc.is_file() and not labwc.is_symlink():
        data=labwc.read_text(encoding="utf-8")
        if MARK_START in data or MARK_END in data:
            ensure(data.count(MARK_START)==1 and data.count(MARK_END)==1
                   and data.index(MARK_START)<data.index(MARK_END),
                   "Damaged autostart markers; manually inspect")
            start=data.index(MARK_START)
            end=data.index(MARK_END)+len(MARK_END)
            data=data[:start]+data[end:]
            labwc.write_text(data,encoding="utf-8")
    for path in (unit,runner):
        if path.exists():
            ensure(path.is_file() and not path.is_symlink(),"Unsafe file: "+str(path))
            path.unlink()
    command(["systemctl","--user","daemon-reload"])
    print("REMOVED Tropicarium V12 autostart files. Other labwc entries preserved.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for name in ("check","install","start","status","stop","remove"):
        group.add_argument("--"+name,action="store_true")
    args=parser.parse_args()
    if args.check or args.status:
        inspect()
        if args.check:
            print(app_safety())
            print("READ-ONLY CHECK COMPLETE. Ready for --install.")
        return
    if args.install:
        install()
        return
    home,labwc,unit,runner,backups,uid=user_and_paths()
    if args.start:
        print(app_safety())
        ensure(unit.is_file() and runner.is_file(), "Install first: --install")
        ensure(not kiosk_running(),"A manual kiosk is running; stop it before starting service")
        rc,out,err=command(["systemctl","--user","start",UNIT_NAME],timeout=20)
        ensure(rc==0,"Start failed: "+err)
        print("STARTED service (it may still be waiting for XWayland).")
        print("Status: systemctl --user status tropicarium-kiosk.service")
        print("Logs: journalctl --user -u tropicarium-kiosk.service -n 60 --no-pager")
        return
    if args.stop:
        rc,out,err=command(["systemctl","--user","stop",UNIT_NAME])
        print("STOP:", "OK" if rc==0 else err)
        return
    if args.remove:
        remove()

if __name__=="__main__":
    main()
