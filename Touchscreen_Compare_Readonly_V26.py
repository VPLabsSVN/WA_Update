#!/usr/bin/env python3
"""Touchscreen comparison V26 — read-only Raspberry Pi kiosk audit.

Run on Tropicarium, Majoska, Jagodic or Videm Raspberry Pi:
    python3 /home/pi/Touchscreen_Compare_Readonly_V26.py | tee ~/touch_compare_$(hostname).txt

This script DOES NOT modify anything. It doesn't record live keystrokes or
taps, stop/start services, open doors, move the mouse or change configuration.
Only prints touch-specific input/display data (not passwords or credentials).
"""
import ast
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET

HOME=Path.home()
ENV=os.environ.copy()
ENV.setdefault("DISPLAY",":0")
ENV.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
ENV.setdefault("XAUTHORITY",str(HOME/".Xauthority"))
ENV.setdefault("WAYLAND_DISPLAY","wayland-0")

def section(label):
    print("\n========== "+label+" ==========")

def cmd(args, limit=5000, environment=None):
    if not shutil.which(args[0]):
        print(f"Unavailable: {args[0]}")
        return ""
    try:
        p=subprocess.run(args,capture_output=True,text=True,
                         errors="replace",env=environment,
                         timeout=8,check=False)
        out=(p.stdout or p.stderr or "").strip()
        print(f"$ {' '.join(args)} (exit {p.returncode})")
        print(out[:limit] if out else "(no output)")
        if len(out)>limit:print("[truncated]")
        return out
    except (OSError,subprocess.TimeoutExpired) as e:
        print(f"{args[0]}: {type(e).__name__}: {e}")
        return ""

def device_list():
    p=Path("/proc/bus/input/devices")
    if p.is_file():
        for group in p.read_text(errors="replace").split("\n\n"):
            if re.search(r"Goodix|touch|ft5|ili|edt|waveshare",group,re.I):
                print(group[:1800])
    base=Path("/sys/class/input")
    for event in sorted(base.glob("event*")):
        try:
            name=(event/"device/name").read_text().strip()
        except OSError:
            continue
        if not re.search(r"Goodix|touch|ft5|ili|edt|waveshare",name,re.I):
            continue
        print("Input event:",event.name,"Name:",name)
        print("Device path:",str((event/"device").resolve()))
        if shutil.which("udevadm"):
            props=subprocess.run(
                ["udevadm","info","--query=property",
                 "--name=/dev/input/"+event.name],
                capture_output=True,text=True,errors="replace",
                timeout=8,check=False)
            for ln in props.stdout.splitlines():
                if ln.startswith(("ID_INPUT_TOUCHSCREEN=",
                                  "LIBINPUT_CALIBRATION_MATRIX=",
                                  "ID_PATH=","ID_VENDOR_ID=","ID_MODEL_ID=")):
                    print("  "+ln)
        path=Path("/dev/input")/event.name
        try:
            with path.open("rb",buffering=0) as f:
                print("Readable by this user: yes (no events read)")
        except OSError:
            print("Readable by this user: no")

def xml_paths():
    for path in (HOME/".config/labwc/rc.xml",
                 Path("/etc/xdg/labwc/rc.xml")):
        print("\n"+str(path)+":")
        if not path.is_file():
            print("  (not found)");continue
        try:root=ET.fromstring(path.read_bytes())
        except (OSError,ET.ParseError) as e:
            print("  XML error:",type(e).__name__);continue
        for el in root.iter():
            tag=el.tag.split("}")[-1]
            if tag=="touch":
                print("  Touch map:",dict(el.attrib))
            if tag=="libinput":
                for dev in el:
                    if dev.tag.split("}")[-1]!="device":continue
                    cal=[(x.tag.split("}")[-1],(x.text or "").strip())
                         for x in dev if x.tag.split("}")[-1] in
                         ("calibrationMatrix","rotationAngle","sendEventsMode")]
                    if cal:
                        print("  Libinput device:",dev.attrib,cal)

def udev_rules():
    d=Path("/etc/udev/rules.d")
    if not d.is_dir():return
    for p in sorted(d.glob("*.rules")):
        try:lines=p.read_text(errors="replace").splitlines()
        except OSError:continue
        for n,line in enumerate(lines,1):
            if ("LIBINPUT_CALIBRATION_MATRIX" in line or
                ("Goodix" in line and "touch" in line.lower())):
                clean=line.strip()
                # Show only matrix, match input names and rule path, not
                # arbitrary environment variables or other private fields.
                mat=re.search(r"LIBINPUT_CALIBRATION_MATRIX[^=]*=[^\"]*\"([^\"]+)\"",clean)
                name=re.search(r"ATTRS?\{name\}\s*==\s*\"([^\"]+)\"",clean)
                print(f"{p}:{n}",
                      "device=",name.group(1) if name else "(unspecified)",
                      "matrix=",mat.group(1) if mat else "(present/unknown)")

def touch_configs():
    bases=(HOME/"fix-displays.sh",HOME/"fix-display.sh",
           HOME/"display.sh",HOME/"rotate.sh",
           HOME/".config/labwc/autostart",
           Path("/etc/xdg/labwc/autostart"),
           HOME/".config/wayfire.ini",
           HOME/".config/kanshi/config",
           Path("/boot/firmware/config.txt"),
           Path("/boot/config.txt"))
    pat=re.compile(r"xinput|xrandr|wlr-randr|rotate|transform|"
                   r"DSI|HDMI|dtoverlay|video=|KIVY|SDL_VIDEODRIVER",
                   re.I)
    for p in bases:
        if not p.is_file():continue
        print("\n"+str(p)+":")
        try:ls=p.read_text(errors="replace").splitlines()
        except OSError:continue
        shown=0
        for n,line in enumerate(ls,1):
            if not pat.search(line):continue
            if re.search(r"password|secret|token|key=|certificate",line,re.I):
                continue
            print(f"  {n}: {line[:200]}")
            shown+=1
            if shown>=35:print("  [truncated]");break

def extract_panel_settings():
    found=[]
    roots=(Path("/home/wa_stopshop_mb/WA/Main_program/Fis/Panel.py"),
           Path("/home/pi/Panel.py"))
    for source in roots:
        if not source.is_file():continue
        try:
            tree=ast.parse(source.read_text(encoding="utf-8"))
        except (OSError,SyntaxError) as e:
            print("  Panel source unparseable",str(source),type(e).__name__)
            continue
        print("  Source:",source)
        for node in ast.walk(tree):
            if not isinstance(node,ast.Call):continue
            fun=node.func
            if not (isinstance(fun,ast.Attribute) and fun.attr=="set"
                    and isinstance(fun.value,ast.Name)
                    and fun.value.id=="Config" and len(node.args)>=3):
                continue
            try:
                sec=ast.literal_eval(node.args[0])
                key=ast.literal_eval(node.args[1])
                value=ast.literal_eval(node.args[2])
            except (ValueError,SyntaxError,TypeError):
                continue
            if ((sec=="graphics" and key in (
                    "rotation","width","height","fullscreen","borderless",
                    "left","top","position")) or
                (sec=="input" and key in (
                    "mouse","mtdev","hidinput","wm_touch"))):
                print(f"  Config[{sec}] {key} = {value} (line {node.lineno})")
        break
    if not any(p.is_file() for p in roots):
        print("  No standard Panel.py found")

def kivy_input_configuration():
    import configparser
    locations=(HOME/".kivy/config.ini",
               Path("/home/pi/.kivy/config.ini"),
               Path("/home/wa_stopshop_mb/.kivy/config.ini"))
    for path in locations:
        if not path.is_file():
            continue
        print("  Kivy config:",path)
        config=configparser.ConfigParser(interpolation=None)
        try:
            config.read(str(path),encoding="utf-8")
        except (OSError,configparser.Error):
            print("  Cannot parse Kivy input configuration")
            continue
        if config.has_section("input"):
            for name in ("mouse","mtdev","hidinput","probesysfs","wm_touch"):
                if config.has_option("input",name):
                    print("  "+name+" = "+config.get("input",name)[:160])
        else:
            print("  No [input] section")
    if shutil.which("journalctl"):
        for unit in ("tropicarium-kiosk.service","bouquetmat.service"):
            try:
                p=subprocess.run(["journalctl","--user","-u",unit,
                                  "-b","--no-pager","-n","220"],
                                 capture_output=True,text=True,
                                 timeout=7,check=False)
            except (OSError,subprocess.TimeoutExpired):
                continue
            match=[]
            for line in p.stdout.splitlines():
                if re.search(r"\[(?:INFO|WARNING|DEBUG)\s*\].*\[(?:MTD|Mouse|HIDInput|Input|ProbeSysfs)\s*\]",
                             line,re.I):
                    match.append(line[-220:])
            if match:
                print("  "+unit+" recent Kivy input-provider messages:")
                for line in match[-18:]:
                    print("  "+line)

def kiosk_units():
    if not shutil.which("systemctl"):return
    for unit in ("tropicarium-kiosk.service","tropicarium-ads.service",
                 "bouquetmat.service","bouquetmat-ads.service"):
        result=subprocess.run(
            ["systemctl","--user","is-active",unit],
            capture_output=True,text=True,timeout=5,check=False)
        val=(result.stdout or "").strip()
        if val in ("active","activating","reloading"):
            print(unit,":",val)
            p=subprocess.run(["systemctl","--user","show",unit,
                              "-p","MainPID"],capture_output=True,
                             text=True,timeout=5,check=False)
            print(p.stdout.strip())
            match=re.search(r"MainPID=(\d+)",p.stdout)
            if match:
                try:
                    env=Path("/proc/"+match.group(1)+"/environ").read_bytes()
                    wanted=("DISPLAY","WAYLAND_DISPLAY","SDL_VIDEODRIVER",
                            "KIVY_WINDOW","KIVY_NO_ARGS")
                    for part in env.split(b"\0"):
                        key,_,value=part.partition(b"=")
                        if key.decode(errors="ignore") in wanted:
                            print("  "+key.decode()+": "+value.decode(errors="replace")[:60])
                except OSError:pass

def main():
    section("READ-ONLY TOUCHSCREEN COMPARISON V26")
    print("Hostname:",socket.gethostname())
    print("OS:",Path("/etc/os-release").read_text(errors="replace").splitlines()[0]
          if Path("/etc/os-release").is_file() else "(unknown)")
    print("Session:",os.environ.get("XDG_SESSION_TYPE","unknown"))
    print("No changes, no touch taps recorded, no services restarted.")
    section("RUNNING KIOSK AND DISPLAY ENVIRONMENT")
    kiosk_units()
    section("WAYLAND OUTPUTS")
    cmd(["wlr-randr"],environment=ENV)
    section("XWAYLAND/X11 DISPLAYS")
    cmd(["xrandr","--listmonitors"],limit=1200,environment=ENV)
    section("TOUCH INPUT DEVICES")
    device_list()
    section("LIBINPUT TOUCH CALIBRATION (CLI snapshot, not compositor proof)")
    if shutil.which("libinput"):
        result=subprocess.run(["libinput","list-devices"],
                              capture_output=True,text=True,timeout=10)
        data=result.stdout or result.stderr
        for group in data.split("\n\n"):
            if re.search(r"Goodix|touch|ft5|ili|edt|waveshare",group,re.I):
                print(group[:1700]+"\n")
    else:
        print("libinput list-devices unavailable")
    section("LABWC TOUCH AND DEVICE CALIBRATION")
    xml_paths()
    section("UDEV INPUT CALIBRATION RULES")
    udev_rules()
    section("OLDER DISPLAY FIX SCRIPTS / BOOT SETTINGS")
    touch_configs()
    section("KIVY INPUT AND ROTATION SETTINGS")
    extract_panel_settings()
    section("KIVY INPUT PROVIDERS / POTENTIAL DOUBLE CLICKS")
    kivy_input_configuration()
    section("X11 TOUCH SETTINGS (if a real X11 session exists)")
    if shutil.which("xinput"):
        output=cmd(["xinput","list","--short"],limit=2400,environment=ENV)
        if "Xwayland" in output:
            print("Note: xinput sees XWayland virtual devices; xinput"
                  " calibration on Wayland cannot configure the physical Goodix.")
    section("CONCLUSION")
    print("Compare machine reports. Screenshots/cursor direction must be")
    print("measured separately; a saved libinput matrix does not prove")
    print("the correct calibration was loaded or that Kivy sees one click.")

if __name__=="__main__":
    main()
