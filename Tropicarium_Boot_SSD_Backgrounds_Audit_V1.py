#!/usr/bin/env python3
"""Read-only Tropicarium kiosk, boot media and background photo audit.

Usage:
    python3 /home/pi/Tropicarium_Boot_SSD_Backgrounds_Audit_V1.py

Does NOT install/enable/start/stop anything, write files, read passwords,
or contact backend/ESP32. Prints only status, sources, media and filenames.
"""
from pathlib import Path
import ast
import re
import struct
import subprocess

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
ASSET_DIR = Path("/home/wa_stopshop_mb/WA/Main_program/Panel")
PANEL = APP / "Panel.py"

def run(args, timeout=9):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"(unavailable: {type(exc).__name__})"

def emit_heading(s):
    print("\n" + "=" * 10 + " " + s + " " + "=" * 10)

def png_info(path):
    try:
        with path.open("rb") as f:
            data = f.read(24)
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return f"{w}x{h}"
    except OSError:
        pass
    return "(dimensions unavailable)"

def file_metadata(path):
    if not path.is_file():
        return "MISSING"
    st = path.stat()
    return f"present, {st.st_size:,} bytes, {png_info(path)}"

def get_str_assignment(tree, name):
    hits = [
        n.value for n in tree.body
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
        if isinstance(t, ast.Name) and t.id == name
    ]
    if len(hits) != 1:
        return "(not uniquely declared)"
    node = hits[0]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        if isinstance(node.left, ast.Name) and node.left.id == "PANEL_DIR":
            try:
                return "PANEL_DIR + " + repr(ast.literal_eval(node.right))
            except (ValueError,TypeError):
                return "(dynamic)"
    try:
        return repr(ast.literal_eval(node))
    except (ValueError,TypeError):
        return "(dynamic)"

def class_bg(tree, cls):
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            bases = [b.id for b in node.bases if isinstance(b,ast.Name)]
            props = []
            for assignment in node.body:
                if isinstance(assignment,ast.Assign):
                    for target in assignment.targets:
                        if isinstance(target,ast.Name) and target.id=="bg_image_source":
                            if (isinstance(assignment.value,ast.Call)
                                and isinstance(assignment.value.func,ast.Name)
                                and assignment.value.func.id=="StringProperty"
                                and len(assignment.value.args)==1
                                and isinstance(assignment.value.args[0],ast.Name)):
                                props.append(assignment.value.args[0].id)
                            else:
                                props.append("(dynamic)")
            return f"base={bases}, declared bg_image_source={props if props else 'inherited'}"
    return "(class not found)"

def service_status(unit, user=False):
    base = ["systemctl"]
    if user:
        base += ["--user"]
    data = run(base+["show",unit,
        "--property=LoadState,UnitFileState,ActiveState,SubState,FragmentPath",
        "--no-pager"])
    return data if data else "(unavailable)"

def main():
    emit_heading("TROPICARIUM READ-ONLY AUDIT")
    print("Application folder:", APP, "exists:", APP.is_dir())
    print("Launcher:", (APP/"bouquetmat_launcher.py").is_file())
    print("Installed V9 customer fix:", (APP/".tropicarium_v9_customer_grid_recursion").exists())

    emit_heading("KIOSK AUTOSTART: USER-SYSTEMD")
    for unit in ["bouquetmat.service","bouquetmat-ads.service","inverter-udp-bridge.service"]:
        print(f"\n[{unit} --user]")
        print(service_status(unit, user=True))
    emit_heading("KIOSK AUTOSTART: SYSTEM-SYSTEMD")
    for unit in ["bouquetmat.service","bouquetmat-ads.service","inverter-udp-bridge.service",
                 "tropicarium.service","orhideja-visual-preview.service"]:
        print(f"\n[{unit} --system]")
        print(service_status(unit))
    emit_heading("DESKTOP / LABWC AUTOSTART ENTRY CHECK")
    paths=[
        Path.home()/".config/labwc/autostart",
        Path("/etc/xdg/labwc/autostart"),
        Path.home()/".config/wayfire.ini",
        Path.home()/".config/lxsession/LXDE-pi/autostart",
    ]
    patterns = [
        Path.home()/".config/autostart",
        Path("/etc/xdg/autostart"),
    ]
    words = ("bouquetmat", "panel_backend_merged.py", "panel.py",
             "tropicarium", "bouquetmat_launcher.py")
    for directory in patterns:
        if directory.is_dir():
            paths.extend(sorted(directory.glob("*.desktop")))
    for path in paths:
        if not path.is_file(): continue
        try:
            content=path.read_text(encoding="utf-8",errors="replace").lower()
        except OSError:
            continue
        matches=[w for w in words if w in content]
        print(f"{path}: {'KIOSK REFERENCE '+', '.join(matches) if matches else 'no known kiosk reference'}")
    cron = run(["crontab","-l"])
    if cron and not cron.startswith("no crontab"):
        entries=[line for line in cron.splitlines()
                 if not line.lstrip().startswith("#") and
                 ("@reboot" in line or "bouquetmat" in line.lower()
                  or "tropicarium" in line.lower())]
        print(f"User crontab: {len(entries)} potential startup or kiosk entries (contents withheld)")
    else:
        print("User crontab: no relevant entries found")
    emit_heading("KIOSK PROCESS NOW")
    ps = run(["ps","-eo","pid=,comm=,args="])
    running=[]
    for line in ps.splitlines():
        if "bouquetmat_launcher.py" in line or "Panel_backend_merged.py" in line:
            if "python" in line.lower():
                running.append("running candidate (command hidden)")
    print("Kiosk processes:", len(running))

    emit_heading("ROOT / APPLICATION / BOOT STORAGE")
    for location in ["/",str(APP),"/boot/firmware","/boot"]:
        if location not in ("/","/boot","/boot/firmware") and not Path(location).exists():
            print(location, "does not exist")
            continue
        print(f"\n{location}:")
        print(run(["findmnt","-n","-T",location,"-o","SOURCE,TARGET,FSTYPE"]))
    print("\nBlock devices:")
    print(run(["lsblk","-o","NAME,TYPE,TRAN,SIZE,FSTYPE,MOUNTPOINTS,MODEL"]))
    print("\nInterpretation: /dev/mmcblk* = microSD; /dev/nvme* = NVMe SSD; "
          "/dev/sd* with TRAN=usb = USB storage (check MODEL to confirm SSD).")
    cmdline = Path("/proc/cmdline")
    if cmdline.is_file():
        try:
            spec=next((x for x in cmdline.read_text().split() if x.startswith("root=")), "(not found)")
            print("Kernel root reference:",spec)
        except OSError:
            pass

    emit_heading("BACKGROUND DEFINITIONS: INSTALLED Panel.py")
    if PANEL.is_file():
        try:
            source=PANEL.read_text(encoding="utf-8")
            tree=ast.parse(source)
            for k in ("BACKGROUND_IMAGE_MAIN","BACKGROUND_IMAGE_ALT","BACKGROUND_IMAGE"):
                print(k, "=", get_str_assignment(tree,k))
            for cls in ("BaseScreen","MenuScreen","SelectionScreen","AdminPanelScreen"):
                print(cls,":",class_bg(tree,cls))
            bg_refs=[
                (idx,line.strip()) for idx,line in enumerate(source.splitlines(),1)
                if re.search(r"\bbg_image_source\b",line) and "StringProperty" not in line
            ]
            print("Additional bg_image_source references (line numbers, no source dumped):",
                  [idx for idx,_ in bg_refs][:50])
        except (OSError,SyntaxError) as exc:
            print("Source analysis unavailable:",type(exc).__name__)
    else:
        print("Panel.py missing")
    emit_heading("BACKGROUND FILES ON THIS PI")
    print("Assets directory:", ASSET_DIR, "exists:", ASSET_DIR.is_dir())
    for name in ("back.png","back2.png","back1.png","Poster.png"):
        print(f"{name}: {file_metadata(ASSET_DIR/name)}")
    print("Home pi Poster.png:",file_metadata(Path.home()/"Poster.png"))
    print("\nAUDIT COMPLETE. No changes made.")
    
if __name__ == "__main__":
    main()
