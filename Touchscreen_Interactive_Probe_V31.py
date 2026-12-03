#!/usr/bin/env python3
"""Touchscreen Interactive Probe V31 — no changes to running services or files.

For Tropicarium (as pi via SSH):
  python3 /home/pi/Touchscreen_Interactive_Probe_V31.py --raw \
      | tee /home/pi/tropicarium_touch_raw_v31.txt

Test Kivy delivery in an ISOLATED, non-payment app (as pi):
  /home/wa_stopshop_mb/WA/Main_program/Fis/venv/bin/python \
      /home/pi/Touchscreen_Interactive_Probe_V31.py --kivy \
      | tee /home/pi/tropicarium_touch_kivy_v31.txt

All kiosk services MUST BE STOPPED before either test. V31 does not stop or
enable anything. ADS may remain running. Only tap harmless positions on
the DSI screen, never a login/password or payment control during --raw.
The --kivy test displays a blank, labeled test window and registers touches.
With --mouse-only, exclude Kivy's probesysfs raw Goodix input only inside
the isolated test process. Keep SDL-generated mouse input ENABLED. No
persistent system, UI, labwc, or Kivy config modifications are made.
Close it using Ctrl+C over SSH; reboot later to restore the usual kiosk.
"""
# V31 mouse-only touch test:
#   systemctl --user stop tropicarium-kiosk.service
#   KIVY_NO_ARGS=1 /home/wa_stopshop_mb/WA/Main_program/Fis/venv/bin/python \
#       /home/pi/Touchscreen_Interactive_Probe_V31.py --mouse-only
#   systemctl --user restart tropicarium-kiosk.service
import argparse
import ctypes
import ctypes.util
import fcntl
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import time

GOODIX="Goodix Capacitive TouchScreen"
STEPS=(
    ("TOP-LEFT",0.10,0.10),
    ("TOP-RIGHT",0.90,0.10),
    ("CENTER",0.50,0.50),
    ("BOTTOM-LEFT",0.10,0.90),
    ("BOTTOM-RIGHT",0.90,0.90),
)
EVENT=struct.Struct("@llHHi")
EV_KEY=1
EV_ABS=3
BTN_TOUCH=330
ABS_X=0
ABS_Y=1
ABS_MT_POSITION_X=53
ABS_MT_POSITION_Y=54

def die(reason):
    raise SystemExit("STOP: "+reason)

def require(condition,reason):
    if not condition:die(reason)

def run(args):
    try:
        p=subprocess.run(args,capture_output=True,text=True,
                         check=False,timeout=5)
        return p.returncode,(p.stdout or p.stderr).strip()
    except (OSError,subprocess.TimeoutExpired):
        return 99,"unavailable"

def preflight():
    require(os.geteuid()!=0,"Run as pi, not sudo")
    statuses={}
    for service in ("tropicarium-kiosk.service","bouquetmat.service"):
        rc,out=run(["systemctl","--user","is-active",service])
        statuses[service]=out.splitlines()[0] if out else "unknown"
        require(statuses[service] not in
                ("active","activating","reloading"),
                service+" is active. Stop it BEFORE touch testing.")
    print("READ-ONLY V31 — "+socket.gethostname(),flush=True)
    print("Kiosk services:",statuses,flush=True)
    print("No changes to POS, doors, calibration, ads, FURS or layouts.",
          flush=True)

def find_touchscreen():
    devices=[]
    for ev in sorted(Path("/sys/class/input").glob("event*")):
        try:
            if (ev/"device/name").read_text().strip()==GOODIX:
                devices.append((ev.name,(ev/"device").resolve()))
        except OSError:
            pass
    require(len(devices)==1,
            "Expected one Goodix touchscreen, found "+str(len(devices)))
    name,path=devices[0]
    print("Physical touchscreen:",name,str(path),flush=True)
    return "/dev/input/"+name

def abs_info(fd,code):
    # Linux EVIOCGABS(code) _IOR('E', 0x40 + code, struct input_absinfo).
    ioctl=(2<<30)|(24<<16)|(ord("E")<<8)|(0x40+code)
    mem=bytearray(24)
    try:
        fcntl.ioctl(fd,ioctl,mem,True)
        values=struct.unpack("iiiiii",mem)
        if values[2]<=values[1]:return None
        return (values[1],values[2])
    except OSError:return None

def axes(fd):
    ranges={
        "MT_X":abs_info(fd,ABS_MT_POSITION_X),
        "MT_Y":abs_info(fd,ABS_MT_POSITION_Y),
        "X":abs_info(fd,ABS_X),
        "Y":abs_info(fd,ABS_Y),
    }
    print("Raw axis ranges:",ranges,flush=True)
    if ranges["MT_X"] and ranges["MT_Y"]:
        return (ABS_MT_POSITION_X,ABS_MT_POSITION_Y,
                ranges["MT_X"],ranges["MT_Y"])
    if ranges["X"] and ranges["Y"]:
        return (ABS_X,ABS_Y,ranges["X"],ranges["Y"])
    die("Touchscreen has no paired absolute X/Y axes")

class XPointer:
    def __init__(self):
        self.lib=None
        self.display=None
        name=ctypes.util.find_library("X11")
        if not name:return
        try:
            self.lib=ctypes.CDLL(name)
            self.lib.XOpenDisplay.argtypes=[ctypes.c_char_p]
            self.lib.XOpenDisplay.restype=ctypes.c_void_p
            self.lib.XDefaultRootWindow.argtypes=[ctypes.c_void_p]
            self.lib.XDefaultRootWindow.restype=ctypes.c_ulong
            self.lib.XQueryPointer.argtypes=[
                ctypes.c_void_p,ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_int),ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_uint)]
            self.lib.XQueryPointer.restype=ctypes.c_int
            self.lib.XCloseDisplay.argtypes=[ctypes.c_void_p]
            self.display=self.lib.XOpenDisplay(
                os.environ.get("DISPLAY",":0").encode())
        except (OSError,AttributeError):
            self.display=None
    def coords(self):
        if not self.display:return None
        root=self.lib.XDefaultRootWindow(self.display)
        root_out=ctypes.c_ulong()
        child_out=ctypes.c_ulong()
        x=ctypes.c_int(); y=ctypes.c_int()
        wx=ctypes.c_int(); wy=ctypes.c_int()
        mask=ctypes.c_uint()
        found=self.lib.XQueryPointer(
            self.display,root,ctypes.byref(root_out),
            ctypes.byref(child_out),ctypes.byref(x),ctypes.byref(y),
            ctypes.byref(wx),ctypes.byref(wy),ctypes.byref(mask))
        return (x.value,y.value) if found else None
    def close(self):
        if self.display:
            self.lib.XCloseDisplay(self.display)
            self.display=None

class Reader:
    def __init__(self,fd):
        self.fd=fd
        self.poller=select.poll()
        self.poller.register(fd,select.POLLIN)
        self.remainder=b""
    def events(self,timeout_ms):
        if not self.poller.poll(timeout_ms):
            return []
        try:
            raw=os.read(self.fd,EVENT.size*64)
        except BlockingIOError:
            return []
        self.remainder+=raw
        output=[]
        while len(self.remainder)>=EVENT.size:
            chunk=self.remainder[:EVENT.size]
            self.remainder=self.remainder[EVENT.size:]
            sec,usec,typ,code,val=EVENT.unpack(chunk)
            output.append((typ,code,val))
        return output
    def flush(self):
        for _ in range(10):
            if not self.poller.poll(0):break
            self.events(0)

def normalize(val,rng):
    if val is None:return None
    return (float(val)-rng[0])/(rng[1]-rng[0])

def capture_one(reader,xcode,ycode,xrange,yrange,pointer):
    x=y=None
    pressed=False
    begin_count=0
    release_count=0
    deadline=time.monotonic()+25
    while time.monotonic()<deadline:
        for typ,code,val in reader.events(300):
            if typ==EV_ABS:
                if code==xcode:x=val
                elif code==ycode:y=val
            elif typ==EV_KEY and code==BTN_TOUCH:
                if val==1:
                    begin_count+=1
                    pressed=True
                elif val==0:
                    release_count+=1
                    pressed=False
                    # A physical contact just ended. Look for an unexpected
                    # second down/up from the driver within 300 ms.
                    deadline2=time.monotonic()+0.30
                    while time.monotonic()<deadline2:
                        for t2,c2,v2 in reader.events(35):
                            if t2==EV_ABS:
                                if c2==xcode:x=v2
                                elif c2==ycode:y=v2
                            elif t2==EV_KEY and c2==BTN_TOUCH:
                                if v2==1:begin_count+=1
                                elif v2==0:release_count+=1
                    time.sleep(0.08)
                    p=pointer.coords()
                    return {
                        "raw":(x,y),
                        "norm":(normalize(x,xrange),normalize(y,yrange)),
                        "pointer":p,
                        "presses":begin_count,
                        "releases":release_count,
                    }
    die("No completed Goodix touch seen. Check touchscreen event device and access.")

def run_raw():
    preflight()
    os.environ.setdefault("DISPLAY",":0")
    os.environ.setdefault("XAUTHORITY",str(Path.home()/".Xauthority"))
    device=find_touchscreen()
    fd=os.open(device,os.O_RDONLY|os.O_NONBLOCK)
    pointer=XPointer()
    try:
        xcode,ycode,xrange,yrange=axes(fd)
        reader=Reader(fd)
        print("X11 cursor readback:", "available" if pointer.display else
              "unavailable",flush=True)
        print("Tap positions on the PHYSICAL DSI screen, with the kiosk stopped.",
              flush=True)
        results=[]
        for label,tx,ty in STEPS:
            print("\nTEST "+label+": Press ENTER here, then tap that ONE "
                  "screen position ONCE.",flush=True)
            input()
            reader.flush()
            result=capture_one(reader,xcode,ycode,xrange,yrange,pointer)
            results.append((label,tx,ty,result))
            print("  Goodix raw x/y:",result["raw"],flush=True)
            print("  Goodix normalized x/y:",result["norm"],flush=True)
            print("  X11 cursor x/y:",result["pointer"],flush=True)
            print("  Raw press/release contacts:",
                  result["presses"],result["releases"],flush=True)
        print("\n==== SUMMARY: raw hardware and X11 cursor ====",flush=True)
        for label,tx,ty,result in results:
            print(label,"physical target",f"({tx:.2f},{ty:.2f})",
                  "raw-normalized",result["norm"],
                  "X-cursor",result["pointer"],
                  "contacts",result["presses"],flush=True)
        raw_extra=sum(max(0,r["presses"]-1) for _,_,_,r in results)
        print("EXTRA HARDWARE TOUCH-DOWNS:",raw_extra,flush=True)
        print("If raw extra=0 but Kivy probe counts 2 for one tap,"
              " duplication is in the application/compositor path.",flush=True)
        print("If raw is correct but cursor is mirrored/shifted,"
              " mapping/calibration is the likely layer.",flush=True)
    finally:
        pointer.close()
        os.close(fd)

def run_kivy(mouse_only=False):
    preflight()
    # Kivy otherwise interprets the program's --kivy flag as its own CLI option.
    # This must be set BEFORE importing kivy, and only affects this test process.
    os.environ["KIVY_NO_ARGS"]="1"
    os.environ.setdefault("DISPLAY",":0")
    os.environ.setdefault("XAUTHORITY",str(Path.home()/".Xauthority"))
    os.environ.setdefault("SDL_VIDEODRIVER","x11")
    os.environ.setdefault("KIVY_WINDOW","sdl2")
    # Match the production graphics layout, but do not load Panel.py,
    # backend code, payment libraries, or customer data.
    try:
        from kivy.config import Config
        if mouse_only:
            # Remove Kivy's direct Goodix input only in this test process.
            # Keep SDL-generated mouse input: needed by the working kiosk.
            providers = list(Config.items("input"))
            direct = [(key, value) for key, value in providers
                      if value.strip().lower().startswith("probesysfs")]
            if not direct:
                die("No Kivy probesysfs provider found; refusing test")
            for key, value in direct:
                Config.remove_option("input", key)
            require(Config.has_option("input", "mouse"),
                    "Mouse input provider missing")
            print("KIVY V31 MOUSE-ONLY MODE: removed probing providers",
                  direct, flush=True)
            print("KIVY V31 MOUSE-ONLY MODE: retaining mouse:",
                  Config.get("input", "mouse"), flush=True)
        for key,value in (
            ("fullscreen","0"),("borderless","1"),
            ("position","custom"),("left","0"),("top","0"),
            ("width","1280"),("height","800"),("rotation","270"),
        ):
            Config.set("graphics",key,value)
        from kivy.app import App
        from kivy.uix.floatlayout import FloatLayout
        from kivy.uix.label import Label
        from kivy.graphics import Color,Ellipse
    except ImportError as exc:
        die("Kivy not available in this Python environment: "+repr(exc))
    class TestArea(FloatLayout):
        def __init__(self,**kw):
            super().__init__(**kw)
            self.down_count=0
            self.up_count=0
            self.status=Label(
                text="SAFE TOUCH TEST — NO PURCHASES, NO DOORS\n"
                     "Tap the center ONCE. Observe the increment.",
                font_size=24,halign="center",valign="middle",
                size_hint=(1,0.28),pos_hint={"x":0,"top":1})
            self.add_widget(self.status)
            with self.canvas.after:
                Color(0.2,0.9,0.2,0.9)
                self.mark=Ellipse(pos=(-100,-100),size=(30,30))
        def on_touch_down(self,touch):
            self.down_count+=1
            self.mark.pos=(touch.x-15,touch.y-15)
            desc=(
                f"DOWN={self.down_count} UP={self.up_count} "
                f"device={touch.device} pos=({touch.x:.0f},{touch.y:.0f}) "
                f"double_tap={bool(getattr(touch,'is_double_tap',False))}"
            )
            print("KIVY_TOUCH_DOWN:",desc,flush=True)
            self.status.text="SAFE TOUCH TEST — NO PAYMENTS / DOORS\n"+desc
            return True
        def on_touch_up(self,touch):
            self.up_count+=1
            print("KIVY_TOUCH_UP:",
                  f"down={self.down_count} up={self.up_count}",
                  f"device={touch.device}",flush=True)
            return True
    class TestApp(App):
        def build(self):
            self.title="Tropicarium isolated touch test V31"
            print("KIVY V31 ready. Tap center once, then corners.",
                  "Ctrl+C in SSH exits.",flush=True)
            return TestArea()
    TestApp().run()

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--raw",action="store_true")
    group.add_argument("--kivy",action="store_true")
    group.add_argument("--mouse-only",action="store_true")
    args=parser.parse_args()
    if args.raw:run_raw()
    else:run_kivy(mouse_only=args.mouse_only)

if __name__=="__main__":
    main()
