#!/usr/bin/env python3
"""Tropicarium V22: switch active panel E2 to F (5+5), keep POS ON and FURS OFF.
Usage (as pi): --check / --apply / --status / --rollback. Then restart kiosk.
Never touches payment library, credentials, ads, ESP, fiscal or inventory.
"""
import argparse, ast, hashlib, json, os, pwd, shutil, stat, tempfile
from pathlib import Path
from datetime import datetime, timezone

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL=APP/"Panel.py"
BACK=APP/"Panel_backend_merged.py"
FISC=APP/"Fiscalisation.py"
STATE=APP/"bp_sent.txt"
MARK=APP/".tropicarium_v22_main_f.json"
PRIVATE=Path("/home/pi/.local/share/tropicarium-private/v22-main-f")
EXPECT={"E":(9,5,4,5,4),"E2":(9,4,5,4,5),"F":(10,5,5,5,5)}

def stop(why):raise SystemExit("STOP: "+why)
def need(x,why):
    if not x:stop(why)
def sha(b):return hashlib.sha256(b).hexdigest()
def one(tree,key):
    nodes=[n for n in tree.body if isinstance(n,ast.Assign)
           for target in n.targets if isinstance(target,ast.Name)
           and target.id==key]
    need(len(nodes)==1,"Expected one top-level "+key)
    return nodes[0]
def get(tree,key):return ast.literal_eval(one(tree,key).value)
def safe(path):
    need(path.is_file() and not path.is_symlink(),
         "Missing/unexpected symlink: "+str(path))

def inspect():
    need(os.geteuid()!=0 and os.getuid()==pwd.getpwnam("pi").pw_uid,
         "Run as pi without sudo")
    need(APP.is_dir() and not APP.is_symlink(),"Missing Tropicarium installation")
    for p in (PANEL,BACK,FISC,STATE):
        safe(p)
        need(p.resolve().is_relative_to(APP.resolve()),
             "Source is outside Tropicarium: "+str(p))
    need((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
         "Verified V9 grid marker missing")
    src=PANEL.read_text(encoding="utf-8")
    tree=ast.parse(src)
    backend=ast.parse(BACK.read_text(encoding="utf-8"))
    cfg=get(tree,"PANEL_TYPE_CONFIGS")
    for name,want in EXPECT.items():
        need(name in cfg,"Module "+name+" missing")
        got=tuple(cfg[name][k] for k in ("visible_items","left_count","right_count",
                                         "left_rows","right_rows"))
        need(got==want, name+" module layout differs: "+repr(got))
        need(cfg[name]["left_cols"]==1 and cfg[name]["right_cols"]==1,
             name+" expected single columns")
    need(get(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
         "Wrong backend identity; Orhideja must remain untouched")
    need(get(tree,"PANEL_POSITION")==0,"Main panel position changed")
    need(get(tree,"PAYMENT_ENABLED") is True,"Expected POS enabled")
    need(str(get(tree,"PAYMENT_POS_ID"))=="25687777","Unexpected POS ID")
    need(get(backend,"RECEIPT_PRINTER_ENABLED") is False,
         "Receipt printer unexpectedly enabled")
    need({"bp_sent=0","allowed=0"} <=
         set(STATE.read_text(encoding="utf-8").splitlines()),
         "FURS BP state not disabled")
    need("Tropicarium fiscalisation disabled" in FISC.read_text(encoding="utf-8"),
         "FURS hard guard missing")
    return src,tree

def patch(source,tree):
    need(get(tree,"PANEL_TYPE")=="E2",
         "Expected E2 currently active; use --status if already F")
    node=one(tree,"PANEL_TYPE")
    need(node.lineno==node.end_lineno,"Unexpected multiline PANEL_TYPE")
    lines=source.splitlines(keepends=True)
    i=node.lineno-1
    old=lines[i]
    start,end=node.value.col_offset,node.value.end_col_offset
    need(ast.literal_eval(old[start:end])=="E2",
         "PANEL_TYPE source position mismatch")
    lines[i]=old[:start]+repr("F")+old[end:]
    changed="".join(lines)
    compile(changed,str(PANEL),"exec")
    newtree=ast.parse(changed)
    need(get(newtree,"PANEL_TYPE")=="F","Main module still not F")
    for name in ("PANEL_TYPE_CONFIGS","PAYMENT_ENABLED","PAYMENT_POS_ID",
                 "PAYMENT_TERMINAL_IP","PAYMENT_TERMINAL_PORT",
                 "PAYMENT_DLL_PATH","PAYMENT_CURRENCY",
                 "PAYMENT_INTEGRATOR_ID","PANEL_POSITION","ADS_ENABLED"):
        need(get(newtree,name)==get(tree,name),
             "Unexpected modification to "+name)
    need(changed!=source,"No change generated")
    return changed

def atomic(path,data):
    safe(path)
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v22_",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp,stat.S_IMODE(st.st_mode))
        os.chown(temp,st.st_uid,st.st_gid)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)

def check():
    src,tree=inspect()
    need(not MARK.exists(),"V22 already installed; use --status")
    updated=patch(src,tree)
    print("PASS: E2 4+5 saved, E 5+4 saved, F 5+5 saved")
    print("PASS: main selection switches E2 -> F (10 items)")
    print("PASS: POS remains enabled, ID 25687777")
    print("PASS: IP/port/TIM library unchanged; FURS remains disabled")
    print("PASS: ads, credentials, input calibration, assets and state unchanged")
    return src.encode(),updated.encode()

def apply():
    before,after=check()
    folder=PRIVATE/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    need(not folder.exists(),"Backup destination exists")
    folder.mkdir(mode=0o700,parents=True,exist_ok=False)
    backup=folder/"Panel.py"
    backup.write_bytes(before)
    backup.chmod(0o600)
    need(PANEL.read_bytes()==before,"Panel.py changed while preparing patch")
    atomic(PANEL,after)
    try:
        with MARK.open("x",encoding="utf-8") as file:
            json.dump({"backup":str(backup),"before":sha(before),
                       "after":sha(after)},file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        if PANEL.read_bytes()==after:atomic(PANEL,before)
        raise
    print("APPLIED: Main is F 5+5. E and E2 retained.")
    print("POS enabled / FURS disabled remain unchanged.")
    print("Restart only kiosk: systemctl --user restart tropicarium-kiosk.service")

def status():
    src,tree=inspect()
    print("Main module:",get(tree,"PANEL_TYPE"))
    for name in ("E","E2","F"):
        print(name+":",get(tree,"PANEL_TYPE_CONFIGS")[name])
    print("POS enabled:",get(tree,"PAYMENT_ENABLED"))
    print("POS ID:",get(tree,"PAYMENT_POS_ID"))
    print("FURS registration:",STATE.read_text().strip().replace("\n","; "))
    print("V22 marker present:",MARK.is_file())
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("Panel unchanged after V22:",sha(PANEL.read_bytes())==record["after"])

def rollback():
    inspect()
    need(MARK.is_file() and not MARK.is_symlink(),"V22 marker missing")
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    need(backup.parent.parent==PRIVATE and backup.is_file()
         and not backup.is_symlink(),"Unsafe backup")
    before=backup.read_bytes()
    need(sha(before)==record["before"],"Backup checksum mismatch")
    need(sha(PANEL.read_bytes())==record["after"],
         "Panel.py changed after V22; refusing to overwrite newer edits")
    atomic(PANEL,before)
    MARK.unlink()
    print("ROLLED BACK only V22 main selection to E2.")
    print("Restart kiosk to activate.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for option in ("check","apply","status","rollback"):
        group.add_argument("--"+option,action="store_true")
    args=parser.parse_args()
    if args.check:
        check()
        print("DRY RUN ONLY: no file changed")
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
