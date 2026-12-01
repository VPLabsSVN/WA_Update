#!/usr/bin/env python3
"""Stage-to-standard-path installer for NEW Tropicarium Pi, without enabling services.

Examples:
  python3 Tropicarium_Install_Stage_To_Standard_Path_V5.py --check
  python3 Tropicarium_Install_Stage_To_Standard_Path_V5.py --install

Install location: /home/wa_stopshop_mb/WA/Main_program/Fis
No systemd changes; no subprocess; no ESP/POS/FURS calls.
"""
from pathlib import Path
import argparse, ast, datetime, os, shutil, sys

STAGE=Path("/home/pi/tropicarium_stage")
SOURCE=STAGE/"snapshot/Main_program"
APP=SOURCE/"Fis"
DEST_PARENT=Path("/home/wa_stopshop_mb/WA")
DEST=DEST_PARENT/"Main_program"
TEMP=DEST_PARENT/".Main_program_tropicarium_v5_tmp"
READY=Path("/etc/wa-tropicarium-ready")
MARKERS=(
    ".tropicarium-finalizer-v2-applied",
    ".tropicarium-ef-layout-v3",
    ".tropicarium_orhideja_swap_removed_v4",
)
IGNORE_DIR={"__pycache__","wa_ui_patch_backups",".git","venv",".venv",".pytest_cache"}
IGNORE_EXT={".pyc",".pyo",".p12",".pfx",".pem",".key",".crt",".der",".log",".bak",".sqlite",".sqlite3"}
IGNORE_FILES={"orhideja_door_swap.py", "inverter_backend_latest.json"}

def stop(msg):
    raise SystemExit("STOP: "+msg)
def require(cond,msg):
    if not cond: stop(msg)
def statics(source):
    d={}
    tree=ast.parse(source)
    for n in tree.body:
        if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name):
            try: d[n.targets[0].id]=ast.literal_eval(n.value)
            except (ValueError,TypeError,SyntaxError): pass
    return d

def skip(directory, entries):
    skipped=[]
    for name in entries:
        item=Path(directory)/name
        if name in IGNORE_DIR or name in IGNORE_FILES or item.suffix.lower() in IGNORE_EXT:
            skipped.append(name)
    return skipped

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--install",action="store_true")
    args=parser.parse_args()
    require(args.check!=args.install,"specify exactly one of --check or --install")
    require(os.geteuid()!=0,"run as pi, not sudo")
    require(STAGE.is_dir() and not STAGE.is_symlink(),"Tropicarium stage missing")
    require(SOURCE.is_dir() and not SOURCE.is_symlink() and APP.is_dir() and not APP.is_symlink(),"staged Main_program/Fis missing")
    require(SOURCE.resolve().is_relative_to(STAGE.resolve()),"staged source escapes stage")
    for marker in MARKERS:
        require((STAGE/marker).is_file(),"required safety patch absent: "+marker)
    require(not READY.exists(),"commissioning-ready marker already exists; stop")
    require(not DEST.exists() and not DEST.is_symlink(),"destination already exists; refusing overwrite: "+str(DEST))
    require(not TEMP.exists() and not TEMP.is_symlink(),"partial installer directory present; inspect before retry: "+str(TEMP))
    for root,dirs,files in os.walk(SOURCE,followlinks=False):
        for name in dirs+files:
            path=Path(root)/name
            if path.is_symlink():
                stop("source has a symlink: "+str(path.relative_to(SOURCE)))
    panel=(APP/"Panel.py").read_text(encoding="utf-8")
    backend=(APP/"Panel_backend_merged.py").read_text(encoding="utf-8")
    fiscal=(APP/"Fiscalisation.py").read_text(encoding="utf-8")
    state=(APP/"bp_sent.txt").read_text(encoding="utf-8")
    p,b,f=statics(panel),statics(backend),statics(fiscal)
    require(p.get("PANEL_TYPE")=="F","main type is not F")
    conf=p.get("PANEL_TYPE_CONFIGS")
    require(isinstance(conf,dict),"panel layouts not literal dictionary")
    for name,slots,left,right in [("E",9,5,4),("F",10,5,5)]:
        row=conf.get(name,{})
        require((row.get("visible_items"),row.get("left_count"),row.get("right_count"))==(slots,left,right),
                name+" layout inconsistent")
    require(p.get("PAYMENT_ENABLED") is False,"POS enabled unexpectedly")
    require(p.get("PAYMENT_POS_ID") in ("",None),"POS ID not cleared")
    require(b.get("BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium","backend ID differs")
    require(b.get("BACKEND_PANEL_NAME_OVERRIDE")=="Tropicarium","backend name differs")
    require(b.get("RECEIPT_PRINTER_ENABLED") is False,"receipt printing not disabled")
    require(f.get("JWS_HEADER")=={},"old fiscal certificate header retained")
    require(state.splitlines().count("bp_sent=0")==1 and state.splitlines().count("allowed=0")==1,
            "BP/FURS gates are not disabled")
    require("orhideja_door_swap" not in panel and "orhideja_door_swap" not in backend,
            "old physical swap references remain")
    require(not (APP/"orhideja_door_swap.py").exists(),
            "old swap module remains in active source")
    for filename in ("Panel.py","Panel_backend_merged.py","Fiscalisation.py","bouquetmat_launcher.py"):
        x=APP/filename
        require(x.is_file(),"missing active file: "+filename)
        compile(x.read_text(encoding="utf-8"),str(x),"exec")
    require(DEST_PARENT.is_dir() and os.access(DEST_PARENT,os.W_OK|os.X_OK),
            "create writable standard directory first: sudo install -d -o pi -g pi /home/wa_stopshop_mb /home/wa_stopshop_mb/WA")
    print("PASS: Tropicarium staged E/F code and POS/FURS disablement")
    print("PASS: no old 4/7 swap; active Python compiles")
    print("STANDARD INSTALL:",DEST)
    print("PASS: target does not exist; no existing application will be overwritten")
    print("EXCLUDES: stale backups, virtualenvs, logs, certificate/key files and old telemetry")
    print("WARNING: Embedded strings and alternative payment/fiscal paths require independent review")
    if args.check:
        print("DRY RUN ONLY. No files copied; no services touched.")
        return
    try:
        shutil.copytree(SOURCE,TEMP,ignore=skip,symlinks=False)
        # Revalidate the copied critical configuration without executing the app.
        cp=(TEMP/"Fis/Panel.py").read_text(encoding="utf-8")
        cb=(TEMP/"Fis/Panel_backend_merged.py").read_text(encoding="utf-8")
        cs=(TEMP/"Fis/bp_sent.txt").read_text(encoding="utf-8")
        require(statics(cp).get("PANEL_TYPE")=="F","installed copy lost main type F")
        require(statics(cb).get("BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium","installed copy lost identity")
        require("allowed=0" in cs and "bp_sent=0" in cs,"installed BP/FURS flags changed")
        os.replace(TEMP,DEST)
    except BaseException:
        print("INSTALL INCOMPLETE. Inspect (and if safe remove) temporary directory:",TEMP)
        raise
    receipt=STAGE/"standard_path_install_v5.txt"
    receipt.write_text(
        "Installed: "+datetime.datetime.now(datetime.timezone.utc).isoformat()+"\n"+
        "Destination: "+str(DEST)+"\n"+
        "No services or venv installed or started. Commissioning marker not created.\n",
        encoding="utf-8")
    print("INSTALLED FILES:",DEST)
    print("NO SYSTEMD SERVICE INSTALLED, ENABLED OR STARTED.")
    print("No venv created yet. POS/FURS unchanged and disabled.")
    print("Next: test display in isolated E/F touchscreen preview.")

if __name__=="__main__":
    main()
