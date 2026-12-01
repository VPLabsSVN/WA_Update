#!/usr/bin/env python3
"""Tropicarium V16: independent MPV adverts on HDMI-A-1, with display guard.
Usage (as pi): --check / --install / --start / --status / --stop / --remove.
--run is for the user-systemd service only. Never edits the kiosk program.
"""
import argparse, ast, hashlib, os, pwd, re, shutil, signal, subprocess, sys, time
from pathlib import Path

UID=pwd.getpwnam("pi").pw_uid
APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
ADS=Path("/home/wa_stopshop_mb/WA/Main_program/Ads")
HOME=Path("/home/pi")
UNITNAME="tropicarium-ads.service"
UNIT=HOME/".config/systemd/user"/UNITNAME
RUNNER=HOME/".local/lib/tropicarium-ads-v16.py"
STATE=HOME/".local/state/tropicarium-ads"
PLAYLIST=STATE/"playlist.m3u"
FORMATS={".png",".jpg",".jpeg",".webp",".bmp",".gif",
         ".mp4",".m4v",".mov",".mkv",".webm",".avi"}
MARK="# TROPICARIUM V16 ADS"
STOP=False
UNIT_TEXT="""[Unit]
Description=Tropicarium MPV adverts on HDMI-A-1
After=tropicarium-kiosk.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /home/pi/.local/lib/tropicarium-ads-v16.py --run
Restart=always
RestartSec=8
KillMode=control-group
TimeoutStopSec=15
NoNewPrivileges=yes
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target

"""+MARK+"\n"

def need(ok,why):
    if not ok: raise SystemExit("STOP: "+why)

def call(args,env=None):
    try:
        p=subprocess.run(args,capture_output=True,text=True,timeout=10,env=env)
        return p.returncode,p.stdout.strip(),p.stderr.strip()
    except (OSError,subprocess.TimeoutExpired) as e:
        return 99,"",type(e).__name__

def xenv():
    e=os.environ.copy()
    e.update(DISPLAY=":0",XAUTHORITY="/home/pi/.Xauthority",
             XDG_RUNTIME_DIR="/run/user/"+str(UID),SDL_VIDEODRIVER="x11")
    return e

def connector_online(name):
    for p in Path("/sys/class/drm").glob("card*-"+name+"/status"):
        try:
            if p.read_text().strip()=="connected":return True
        except OSError:pass
    return False

def display_ready():
    if not connector_online("DSI-1") or not connector_online("HDMI-A-1"):
        return False,"DSI-1/HDMI-A-1 not both connected"
    if call(["xset","q"],env=xenv())[0]!=0:
        return False,"XWayland :0 not ready"
    rc,lines,_=call(["xrandr","--query"],env=xenv())
    if rc!=0:return False,"xrandr unable to connect"
    if not re.search(r"(?m)^\S+\s+connected\s+1280x800\+0\+0(?:\s|$)",lines):
        return False,"DSI XWayland geometry not 1280x800+0+0"
    if not re.search(r"(?m)^\S+\s+connected\s+1920x1080\+1280\+0(?:\s|$)",lines):
        return False,"HDMI XWayland geometry not 1920x1080+1280+0"
    return True,"DSI + HDMI at verified positions"

def media():
    need(ADS.is_dir() and not ADS.is_symlink(),"Missing/unsafe Ads folder: "+str(ADS))
    root=ADS.resolve()
    return sorted((p for p in ADS.iterdir() if p.is_file() and not p.is_symlink()
                   and p.suffix.lower() in FORMATS and "\n" not in p.name
                   and "\r" not in p.name and p.resolve().parent==root),
                  key=lambda p:p.name.casefold())

def const(source,key):
    nodes=[n.value for n in ast.parse(source).body
           if isinstance(n,ast.Assign) for t in n.targets
           if isinstance(t,ast.Name) and t.id==key]
    need(len(nodes)==1,"Expected one setting "+key)
    return ast.literal_eval(nodes[0])

def safety():
    for name in ("Panel.py","Panel_backend_merged.py","Fiscalisation.py","bp_sent.txt"):
        p=APP/name
        need(p.is_file() and not p.is_symlink(),"Missing/unsafe "+str(p))
    need((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
         "Working V9 kiosk marker missing")
    panel=(APP/"Panel.py").read_text(encoding="utf-8")
    backend=(APP/"Panel_backend_merged.py").read_text(encoding="utf-8")
    layout=const(panel,"PANEL_TYPE_CONFIGS")
    need(const(panel,"PANEL_TYPE")=="F" and
         tuple(layout["F"][k] for k in ("visible_items","left_count","right_count"))==(10,5,5)
         and tuple(layout["E"][k] for k in ("visible_items","left_count","right_count"))==(9,5,4),
         "Unexpected module layout")
    need(const(panel,"PAYMENT_ENABLED") is False,"POS is enabled")
    need(const(panel,"ADS_ENABLED") is False,"Embedded ads already enabled; would double launch")
    need(const(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium","Wrong backend")
    need(const(backend,"RECEIPT_PRINTER_ENABLED") is False,"Printer is enabled")
    need({"bp_sent=0","allowed=0"}<=set((APP/"bp_sent.txt").read_text().splitlines()),
         "FURS registration state enabled")
    need("Tropicarium fiscalisation disabled" in (APP/"Fiscalisation.py").read_text(),
         "FURS safety guard missing")
    need("LoadState=loaded" in call(["systemctl","--user","show","tropicarium-kiosk.service",
                                    "-p","LoadState"])[1],"Kiosk user service not loaded")
    need(shutil.which("mpv") is not None,"mpv missing; install with sudo apt install -y mpv")
    need(shutil.which("xrandr") and shutil.which("xset"),"xrandr or xset missing")
    need(call(["systemctl","--user","is-active","bouquetmat-ads.service"])[1]!="active",
         "Old bouquetmat-ads service active; stop it first")
    files=media()
    need(bool(files),"No supported photo/video files in Ads folder")
    return files

def mpv_running():
    rc,out,_=call(["ps","-eo","comm="])
    return rc==0 and any(x.strip()=="mpv" for x in out.splitlines())

def status():
    print("ADS FOLDER:",ADS)
    if ADS.is_dir():
        files=media()
        print("SUPPORTED FILES:",len(files))
        print("SAMPLE:",", ".join(p.name for p in files[:12]))
    print("MPV:",shutil.which("mpv") or "MISSING")
    ok,reason=display_ready()
    print("DISPLAY:",("READY" if ok else "NOT READY"),reason)
    print("MPV PROCESS:",mpv_running())
    print("ADS USER UNIT:",call(["systemctl","--user","show",UNITNAME,
                    "-p","LoadState","-p","UnitFileState","-p","ActiveState"])[1].replace("\n",", "))
    print("KIOSK:",call(["systemctl","--user","show","tropicarium-kiosk.service",
                        "-p","ActiveState"])[1])

def install():
    files=safety()
    need(not mpv_running(),"Another MPV is running, prevent duplicate")
    need(not UNIT.exists() and not UNIT.is_symlink(),"Existing ads unit - refuse overwrite")
    need(not RUNNER.exists() and not RUNNER.is_symlink(),"Existing ads runner - refuse overwrite")
    source=Path(__file__).resolve()
    need(source.is_file(),"Downloaded source not readable")
    print("PASS: Tropicarium F/E, POS/FURS off, media:",len(files))
    UNIT.parent.mkdir(parents=True,exist_ok=True)
    RUNNER.parent.mkdir(parents=True,exist_ok=True)
    try:
        shutil.copy2(source,RUNNER)
        RUNNER.chmod(0o700)
        with UNIT.open("x",encoding="utf-8") as f:f.write(UNIT_TEXT)
        UNIT.chmod(0o600)
        rc,_,err=call(["systemctl","--user","daemon-reload"])
        need(rc==0,"systemd reload: "+err)
        rc,_,err=call(["systemctl","--user","enable",UNITNAME])
        need(rc==0,"systemd enable: "+err)
    except BaseException:
        call(["systemctl","--user","disable",UNITNAME])
        if UNIT.is_file() and UNIT.read_text()==UNIT_TEXT:UNIT.unlink()
        if RUNNER.is_file() and RUNNER.read_bytes()==source.read_bytes():RUNNER.unlink()
        call(["systemctl","--user","daemon-reload"])
        raise
    print("INSTALLED + ENABLED; ads not started. Next: --start")

def start():
    safety()
    need(UNIT.is_file() and RUNNER.is_file(),"Install first with --install")
    if call(["systemctl","--user","is-active",UNITNAME])[1]=="active":
        print("ADS ALREADY ACTIVE; use --stop and --start to force reload")
        return
    need(not mpv_running(),"Other MPV running - avoid duplicates")
    rc,_,err=call(["systemctl","--user","start",UNITNAME])
    need(rc==0,"Start failed: "+err)
    print("ADS SERVICE STARTED (monitor must be ready).")
    print("Logs: journalctl --user -u "+UNITNAME+" -n 40 --no-pager")

def remove():
    need(UNIT.is_file() and not UNIT.is_symlink() and MARK in UNIT.read_text(),
         "Not a V16 ads service; refuse remove")
    need(RUNNER.is_file() and not RUNNER.is_symlink(),"Runner missing/unsafe")
    call(["systemctl","--user","stop",UNITNAME])
    rc,_,err=call(["systemctl","--user","disable",UNITNAME])
    need(rc==0,"Disable failed: "+err)
    UNIT.unlink()
    RUNNER.unlink()
    call(["systemctl","--user","daemon-reload"])
    print("ADS SERVICE REMOVED. Kiosk and images untouched.")

def signal_stop(*_):
    global STOP
    STOP=True

def file_manifest(files):
    try:
        s="\n".join(str(p)+"|"+str(p.stat().st_size)+"|"+str(p.stat().st_mtime_ns)
                    for p in files)
    except OSError:return ""
    return hashlib.sha256(s.encode()).hexdigest()

def playlist(files):
    STATE.mkdir(parents=True,exist_ok=True,mode=0o700)
    temp=STATE/"playlist.tmp"
    temp.write_text("#EXTM3U\n"+"\n".join(str(p.resolve()) for p in files)+"\n",
                    encoding="utf-8")
    temp.replace(PLAYLIST)

def command_line():
    return [shutil.which("mpv") or "/usr/bin/mpv",
      "--no-config","--vo=gpu","--gpu-context=x11egl",
      "--title=TROPICARIUM_ADS","--geometry=1920x1080+1280+0",
      "--border=no","--ontop=yes","--video-align-x=0","--video-align-y=0",
      "--keepaspect=no","--video-rotate=90","--image-display-duration=8",
      "--loop-playlist=inf","--force-window=yes","--no-osc",
      "--input-default-bindings=no","--input-vo-keyboard=no",
      "--input-terminal=no","--playlist="+str(PLAYLIST)]

def supervise():
    signal.signal(signal.SIGTERM,signal_stop)
    signal.signal(signal.SIGINT,signal_stop)
    previous=""
    while not STOP:
        ready,reason=display_ready()
        if not ready:
            if reason!=previous:print("[ADS V16] Waiting:",reason,flush=True)
            previous=reason
            time.sleep(3)
            continue
        files=media()
        if not files:
            if previous!="empty":print("[ADS V16] Ads folder empty",flush=True)
            previous="empty"
            time.sleep(5)
            continue
        previous=""
        playlist(files)
        manifest=file_manifest(files)
        print("[ADS V16] MPV starting; ads:",len(files),"HDMI-A-1",flush=True)
        try:
            proc=subprocess.Popen(command_line(),env=xenv(),stdout=sys.stdout,
                                  stderr=sys.stderr)
        except OSError as exc:
            print("[ADS V16] Failed starting MPV",type(exc).__name__,flush=True)
            time.sleep(8)
            continue
        why="MPV exited"
        try:
            while not STOP:
                if proc.poll() is not None:break
                time.sleep(5)
                ready,reason=display_ready()
                if not ready:
                    why="HDMI disconnected or output geometry changed: "+reason
                    break
                if file_manifest(media())!=manifest:
                    why="Ads folder changed; reloading playlist"
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=7)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if not STOP:
            print("[ADS V16] Relaunch reason:",why,flush=True)
            time.sleep(5)

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for option in ("check","install","start","status","stop","remove","run"):
        group.add_argument("--"+option,action="store_true")
    args=parser.parse_args()
    need(os.getuid()==UID and os.geteuid()!=0,"Run as pi (not sudo)")
    if args.check:
        status()
        print("CHECK PASS: media count:",len(safety()),"NO CHANGES")
    elif args.install:install()
    elif args.start:start()
    elif args.status:status()
    elif args.stop:
        rc,_,err=call(["systemctl","--user","stop",UNITNAME])
        need(rc==0,"Stop failed: "+err)
        print("ADS STOPPED; kiosk unaffected")
    elif args.remove:remove()
    else:supervise()

if __name__=="__main__":
    main()
