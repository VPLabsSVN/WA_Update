#!/usr/bin/env python3
"""Tropicarium V14: READ-ONLY DSI/Kivy display visibility diagnosis.

Run from SSH as pi:
  python3 /home/pi/Tropicarium_DSI_Window_Audit_V14.py

This never changes Kivy, moves windows, restarts services or changes outputs.
Prints only display/session/layout information and filtered Kivy log lines.
Does not read or print passwords, auth cookies, API tokens or account files.
"""
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
UNIT="tropicarium-kiosk.service"
UID=pwd.getpwnam("pi").pw_uid
SHOW_KEYS=("DISPLAY","WAYLAND_DISPLAY","XAUTHORITY","XDG_RUNTIME_DIR",
           "XDG_SESSION_TYPE","DESKTOP_SESSION","KCFG_GRAPHICS_SHOW_CURSOR",
           "KCFG_KIVY_KEYBOARD_MODE","SDL_VIDEODRIVER","KIVY_WINDOW")

def title(text):
    print("\n"+"="*9+" "+text+" "+"="*9)

def cmd(argv, env=None, timeout=9, limit=5000):
    try:
        p=subprocess.run(argv,capture_output=True,text=True,errors="replace",
                         env=env,timeout=timeout)
        body=(p.stdout or "").strip()
        if not body and p.stderr.strip():
            body="stderr: "+p.stderr.strip()
        if len(body)>limit:
            body=body[:limit]+"\n...[output truncated]"
        return f"[rc={p.returncode}] "+(body or "(no output)")
    except (OSError,subprocess.TimeoutExpired) as exc:
        return type(exc).__name__+": "+str(exc)[:120]

def sysctl_fields(fields):
    res=subprocess.run(["systemctl","--user","show",UNIT,"--no-pager",
                        *["--property="+x for x in fields]],
                       capture_output=True,text=True,timeout=10)
    values={}
    for line in res.stdout.splitlines():
        if "=" in line:
            k,v=line.split("=",1)
            values[k]=v
    return values

def proc_env(pid):
    try:
        raw=Path(f"/proc/{pid}/environ").read_bytes()
    except (OSError,ValueError):
        return {}
    result={}
    for item in raw.split(b"\0"):
        key,sep,value=item.partition(b"=")
        if sep:
            name=key.decode("ascii",errors="ignore")
            if name in SHOW_KEYS:
                result[name]=value.decode(errors="replace")[:200]
    return result

def proc_cmd(pid):
    try:
        raw=Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return [s.decode(errors="replace") for s in raw if s]
    except OSError:
        return []

def session_info():
    print(cmd(["loginctl","list-sessions","--no-legend"],limit=1700))
    p=subprocess.run(["loginctl","list-sessions","--no-legend"],
                     capture_output=True,text=True)
    for line in p.stdout.splitlines():
        fields=line.split()
        if len(fields)<2 or fields[1]!="1000":continue
        sid=fields[0]
        print("Session "+sid+":")
        print(cmd(["loginctl","show-session",sid,"--no-pager",
                   "-p","Type","-p","Class","-p","Name","-p","Active",
                   "-p","State","-p","Seat","-p","Display"],limit=1800))

def display_environ(source):
    env=os.environ.copy()
    env["DISPLAY"]=source.get("DISPLAY",":0")
    env["XAUTHORITY"]=source.get("XAUTHORITY","/home/pi/.Xauthority")
    env["XDG_RUNTIME_DIR"]=source.get("XDG_RUNTIME_DIR",f"/run/user/{UID}")
    if source.get("WAYLAND_DISPLAY"):
        env["WAYLAND_DISPLAY"]=source["WAYLAND_DISPLAY"]
    return env

def x11_status(source, heading):
    env=display_environ(source)
    title(heading)
    print("Probe DISPLAY:",env.get("DISPLAY"))
    print("XAUTHORITY path:",env.get("XAUTHORITY"))
    auth=Path(env.get("XAUTHORITY",""))
    print("XAUTHORITY file exists:",auth.is_file())
    print("xset connectivity:",cmd(["xset","q"],env=env,timeout=5,limit=900))
    for label,argv in [
        ("xrandr monitors",["xrandr","--listmonitors"]),
        ("xrandr screen/output geometry",["xrandr","--query"]),
        ("X11 window tree",["xwininfo","-root","-tree"]),
        ("WM window locations",["wmctrl","-lG"]),
    ]:
        if not shutil.which(argv[0]):
            print(label+": (tool not installed)")
            continue
        if argv[0]=="xwininfo":
            result=cmd(argv,env=env,timeout=7,limit=20000)
            rawlines=result.splitlines()
            shown=[row for row in rawlines if re.search(
                r"children|XWAYLAND|Bouquet|tropic|Kivy|panel|Panel|python|\\+\\d+\\+\\d+",
                row,re.I)]
            print(label+":\n"+"\n".join(shown[:35]) if shown else label+": no matching window")
        else:
            print(label+":\n"+cmd(argv,env=env,timeout=7,limit=4500))

def main():
    if os.geteuid()==0 or os.getuid()!=UID:
        raise SystemExit("Run as pi (not sudo); read-only checks require own user session")
    title("TROPICARIUM V14: DSI WINDOW / REBOOT AUDIT")
    print("NOTE: No changes will be made.")
    print("App:",APP,"exists:",APP.is_dir())
    title("KIOSK USER SERVICE")
    fields=sysctl_fields(("LoadState","ActiveState","SubState","UnitFileState",
                          "MainPID","ExecMainStartTimestamp","NRestarts"))
    for k in ("LoadState","ActiveState","SubState","UnitFileState",
              "MainPID","ExecMainStartTimestamp","NRestarts"):
        print(k+":",fields.get(k,"(unavailable)"))
    print("Boot target:",cmd(["systemctl","get-default"],limit=400))
    pid=int(fields.get("MainPID") or "0")
    kiosk_env=proc_env(pid) if pid>0 else {}
    if pid>0:
        print("Service process executable:",
              (proc_cmd(pid)[0] if proc_cmd(pid) else "(unavailable)"))
    print("Kiosk environment (only display-related keys):",kiosk_env)
    title("CURRENT SSH SESSION")
    print("SSH/current shell environment:",
          {k:os.environ[k] for k in SHOW_KEYS if k in os.environ})
    title("DESKTOP SESSION")
    session_info()
    print("Current user graphical processes (names only):")
    p=subprocess.run(["ps","-eo","pid=,user=,comm="],capture_output=True,text=True)
    for ln in p.stdout.splitlines():
        vals=ln.split()
        if len(vals)>=3 and vals[1]=="pi" and any(
            t in vals[2].lower() for t in ("labwc","wayland","xwayland","lxpanel","kivy","python")
        ):
            print("  pid",vals[0], "name",vals[2])
    title("CONNECTED DRM OUTPUTS")
    entries=sorted(Path("/sys/class/drm").glob("card*-*/status"))
    for path in entries:
        name=path.parent.name
        try:
            status=path.read_text().strip()
        except OSError:
            continue
        print(name,"status:",status)
        if status=="connected":
            modes=path.parent/"modes"
            if modes.exists():
                try: print("  available modes:",", ".join(modes.read_text().splitlines()[:6]))
                except OSError: pass
    for p in sorted(Path("/sys/class/backlight").glob("*/brightness")):
        try:
            print("Backlight:",p.parent.name,"brightness",
                  p.read_text().strip(),"/",
                  (p.parent/"max_brightness").read_text().strip())
        except OSError:pass
    title("SESSION DISPLAY VARIABLES")
    p=subprocess.run(["systemctl","--user","show-environment"],
                     capture_output=True,text=True)
    systemd_env={}
    for item in p.stdout.splitlines():
        name,sep,value=item.partition("=")
        if sep and name in SHOW_KEYS:systemd_env[name]=value
    print("User-systemd display environment:",systemd_env)
    # Detect labwc compositor's own display values without printing other env.
    for ln in subprocess.run(["ps","-eo","pid=,user=,comm="],
                              capture_output=True,text=True).stdout.splitlines():
        parts=ln.split()
        if len(parts)>=3 and parts[1]=="pi" and parts[2] in ("labwc","rpd-labwc"):
            compositor_env=proc_env(parts[0])
            print("Labwc environment (only display-related keys):",compositor_env)
            if compositor_env.get("WAYLAND_DISPLAY"):
                systemd_env["WAYLAND_DISPLAY"]=compositor_env["WAYLAND_DISPLAY"]
            break
    if shutil.which("wlr-randr"):
        env=display_environ(systemd_env)
        if "WAYLAND_DISPLAY" not in env: env["WAYLAND_DISPLAY"]="wayland-0"
        title("WAYLAND COMPOSITOR MONITOR LAYOUT")
        print(cmd(["wlr-randr"],env=env,timeout=7,limit=5500))
    else:
        print("wlr-randr not installed, no changes attempted")

    x11_status(kiosk_env or systemd_env or {}, "X11 PROBE USING KIOSK SETTINGS")
    if (systemd_env.get("DISPLAY") and kiosk_env.get("DISPLAY") != systemd_env.get("DISPLAY")):
        x11_status(systemd_env,"X11 PROBE USING LOGGED-IN DESKTOP DISPLAY")

    title("KIVY RECENT SERVICE LOG MARKERS (CURRENT BOOT)")
    p=subprocess.run(["journalctl","--user","-u",UNIT,"-b","-n","220",
                     "--no-pager","-o","cat"],capture_output=True,text=True,
                     errors="replace",timeout=12)
    filter_tokens=("[Window","[GL ","[Base ","[CRITICAL","[ERROR",
                  "Traceback","Exception","No available","unable to open",
                  "video driver","Display","screen","kivy","window","X11")
    selected=[line for line in p.stdout.splitlines()
              if any(key.lower() in line.lower() for key in filter_tokens)]
    for line in selected[-55:]:
        print(line[:260])
    if not selected:
        print("No selected Kivy window/error log lines in last 220 entries")
    title("END OF READ-ONLY AUDIT")
    print("Please share output of this script, especially display geometry, "
          "connected DSI outputs and any window positions.")
    print("Do not restart or edit display parameters until we compare them.")

if __name__=="__main__":
    main()
