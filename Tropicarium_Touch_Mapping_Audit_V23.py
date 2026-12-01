#!/usr/bin/env python3
"""Read-only Tropicarium V23 DSI touchscreen mapping and Kivy rotation audit.

Run as pi through SSH:
  python3 /home/pi/Tropicarium_Touch_Mapping_Audit_V23.py
No changes; no touchscreen input recording, passwords, cursor movement,
service restart, display transform, or physical outputs.
"""
import ast
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL=ROOT/"Panel.py"
UID=pwd.getpwnam("pi").pw_uid
SHOW_ENV=("DISPLAY","WAYLAND_DISPLAY","XDG_RUNTIME_DIR",
          "XAUTHORITY","KCFG_GRAPHICS_ROTATION","KCFG_GRAPHICS_WIDTH",
          "KCFG_GRAPHICS_HEIGHT","SDL_VIDEODRIVER","KIVY_WINDOW")

def block(label):
    print("\n========== "+label+" ==========")

def cmd(argv, env=None, maxchars=5500):
    try:
        p=subprocess.run(argv,env=env,capture_output=True,text=True,
                         errors="replace",timeout=8)
        out=(p.stdout or p.stderr).strip()
        if len(out)>maxchars:out=out[:maxchars]+"\n...[truncated]"
        return f"[rc={p.returncode}] "+out
    except (OSError,subprocess.TimeoutExpired) as e:
        return type(e).__name__+": "+str(e)

def safeenv():
    e=os.environ.copy()
    e.update({"DISPLAY":":0","XAUTHORITY":"/home/pi/.Xauthority",
              "XDG_RUNTIME_DIR":"/run/user/"+str(UID),
              "WAYLAND_DISPLAY":"wayland-0"})
    return e

def check_kivy_config():
    if not PANEL.is_file():
        print("Panel.py not found");return
    tree=ast.parse(PANEL.read_text(encoding="utf-8"))
    seen=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Call):continue
        f=n.func
        if not (isinstance(f,ast.Attribute) and f.attr=="set"
                and isinstance(f.value,ast.Name) and f.value.id=="Config"
                and len(n.args)>=3):continue
        try:
            section=ast.literal_eval(n.args[0])
            key=ast.literal_eval(n.args[1])
            value=ast.literal_eval(n.args[2])
        except (ValueError,TypeError,SyntaxError):continue
        if section in ("graphics","input") and key in (
            "rotation","fullscreen","position","left","top",
            "width","height","borderless","mouse","mtdev","hidinput","wm_touch"):
            seen.append((n.lineno,section,key,str(value)))
    for row in sorted(seen):
        print(f"Line {row[0]} Config[{row[1]}] {row[2]} = {row[3]}")
    if not seen:print("No known static Kivy graphics/input settings found")

def labwc_config():
    paths=[
        Path("/home/pi/.config/labwc/rc.xml"),
        Path("/etc/xdg/labwc/rc.xml"),
        Path("/home/pi/.config/labwc/autostart"),
        Path("/etc/xdg/labwc/autostart"),
    ]
    for p in paths:
        print("\n",p,"present:",p.is_file())
        if not p.is_file():continue
        try:
            data=p.read_text(encoding="utf-8",errors="replace")
        except OSError as e:
            print("  Read error:",type(e).__name__)
            continue
        if p.suffix==".xml":
            try:
                root=ET.fromstring(data)
            except ET.ParseError:
                print("  XML parse error; report for manual inspection")
                continue
            for el in root.iter():
                tag=el.tag.split("}")[-1].lower()
                if tag in ("touch","libinput","calibrationmatrix",
                           "maptooutput","orientation","output","transform"):
                    attrs={k:v for k,v in el.attrib.items()
                           if k.lower() in (
                           "devicename","maptooutput","mouseemulation",
                           "name","output","transform","calibrationmatrix")}
                    inner=(el.text or "").strip()[:150]
                    print("  <"+tag+">",attrs,"value:",inner)
        else:
            for n,line in enumerate(data.splitlines(),1):
                if re.search(r"touch|rotate|transform|output|wlr-randr|xinput|"
                             r"calibrat|kiosk|panel",line,re.I):
                    print(f"  line {n}: {line[:190]}")

def events():
    data=Path("/proc/bus/input/devices")
    if data.is_file():
        raw=data.read_text(encoding="utf-8",errors="replace")
        for group in raw.split("\n\n"):
            if re.search(r"touch|goodix|ft5|ili|edt|waveshare|hid.*multi",group,re.I):
                print("\nTouch candidate:")
                for line in group.splitlines():
                    if re.match(r"[NPHBS]:",line):
                        print("  "+line[:160])
    base=Path("/sys/class/input")
    for p in sorted(base.glob("event*")):
        try:
            name=(p/"device/name").read_text().strip()
        except OSError:continue
        if re.search(r"touch|goodix|ft5|ili|edt|waveshare|hid.*multi",name,re.I):
            print("\n",p.name,":",name)
            dev="/dev/input/"+p.name
            if shutil.which("udevadm"):
                _,out=cmd_raw(["udevadm","info","--query=property","--name="+dev])
                for line in out.splitlines():
                    if line.startswith(("ID_INPUT_TOUCHSCREEN=",
                                        "LIBINPUT_CALIBRATION_MATRIX=",
                                        "ID_PATH=","ID_VENDOR_ID=","ID_MODEL_ID=")):
                        print("  "+line)

def cmd_raw(argv):
    try:
        p=subprocess.run(argv,capture_output=True,text=True,
                         errors="replace",timeout=8)
        return p.returncode,p.stdout
    except (OSError,subprocess.TimeoutExpired):
        return 99,""

def rules():
    for directory in (Path("/etc/udev/rules.d"),):
        if not directory.is_dir():continue
        for p in sorted(directory.glob("*.rules")):
            try:lines=p.read_text(encoding="utf-8",errors="replace").splitlines()
            except OSError:continue
            for no,line in enumerate(lines,1):
                if "LIBINPUT_CALIBRATION_MATRIX" in line or "ID_INPUT_TOUCHSCREEN" in line:
                    # Only print file/line; contents may include unrelated values.
                    matrix=re.search(r'LIBINPUT_CALIBRATION_MATRIX[^"]*["]([^"]+)["]',line)
                    print(str(p)+":"+str(no),"calibration rule found",
                          "(contents not printed)")

def service_env():
    rc,out=cmd_raw(["systemctl","--user","show","tropicarium-kiosk.service",
                    "-p","MainPID"])
    match=re.search(r"MainPID=(\d+)",out)
    if not match:
        print("Kiosk PID not found");return
    pid=int(match.group(1))
    print("Kiosk PID:",pid)
    try:buf=Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:return
    settings={}
    for part in buf.split(b"\0"):
        key,sep,value=part.partition(b"=")
        if sep:
            k=key.decode(errors="ignore")
            if k in SHOW_ENV:
                settings[k]=value.decode(errors="replace")[:200]
    print("Display-related environment only:",settings)

def main():
    if os.getuid()!=UID or os.geteuid()==0:
        raise SystemExit("Run as pi via SSH, NOT sudo")
    block("TROPICARIUM V23 READ-ONLY TOUCH MAPPING AUDIT")
    print("No changes to compositor, touchscreen, Pi Connect or Kivy.")
    block("DSI AND HDMI DISPLAY LAYOUT")
    print(cmd(["wlr-randr"],env=safeenv(),maxchars=4500)
          if shutil.which("wlr-randr") else "wlr-randr missing")
    print(cmd(["xrandr","--listmonitors"],env=safeenv(),maxchars=900)
          if shutil.which("xrandr") else "xrandr missing")
    block("KIVY CONFIGURATION")
    check_kivy_config()
    block("KIOSK DISPLAY ENVIRONMENT")
    service_env()
    block("TOUCH DEVICES")
    events()
    if shutil.which("libinput"):
        block("LIBINPUT DEVICES")
        out=cmd(["libinput","list-devices"],maxchars=14000)
        if "[rc=0]" in out:
            groups=out.split("\n\n")
            for part in groups:
                if re.search(r"touch|goodix|ft5|ili|edt|waveshare",part,re.I):
                    print(part[:1800]+"\n")
        else:print(out[:650])
    else:
        print("libinput command not installed (diagnostic is still useful).")
    block("LABWC TOUCH ASSOCIATION AND OUTPUT CONFIG")
    labwc_config()
    block("UDEV CALIBRATION RULE PRESENCE")
    rules()
    block("NEXT STEP")
    print("Check physically: does a fingertip pressed on the DSI activate")
    print("a control ABOVE the finger at every location, or does the offset")
    print("vary between the top, center and bottom?")
    print("Do not change rotation/matrix until the device and mapping are known.")

if __name__=="__main__":
    main()
