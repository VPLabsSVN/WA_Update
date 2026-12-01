#!/usr/bin/env python3
"""Tropicarium V21.1 — add E2 4+5 module, select E2, configure POS 25687777.

Run on the NEW Tropicarium Raspberry Pi as 'pi' (not sudo):
    python3 /home/pi/Tropicarium_E2_POS_V21_1.py --check
    python3 /home/pi/Tropicarium_E2_POS_V21_1.py --apply
    systemctl --user restart tropicarium-kiosk.service
    python3 /home/pi/Tropicarium_E2_POS_V21_1.py --status
    python3 /home/pi/Tropicarium_E2_POS_V21_1.py --rollback  # then restart kiosk

This installer only edits the locally installed Tropicarium Panel.py:
  E remains 5+4 (9 slots)
  E2 is added as 4+5 (9 slots)
  F remains 5+5 (10 slots)
  main PANEL_TYPE switches from F -> E2
  PAYMENT_ENABLED False -> True, PAYMENT_POS_ID -> 25687777

It DOES NOT change IP, port, integrator ID, TIM library path, FURS, fiscal
registration, invoice code, physical IO mappings, advertisements, credentials
or network services. No terminal connection or transaction is initiated by
this script. When kiosk is restarted, POS startup will be attempted and
real charges may be possible from customer purchase flows; fiscalisation
is deliberately still disabled, so do not conduct real sales until local
compliance requirements are satisfied.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import tempfile

APP = Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL = APP/"Panel.py"
BACKEND = APP/"Panel_backend_merged.py"
FISCAL = APP/"Fiscalisation.py"
STATE = APP/"bp_sent.txt"
MARK = APP/".tropicarium_v21_1_e2_pos.json"
PRIVATE = Path("/home/pi/.local/share/tropicarium-private/v21_1-e2-pos")
NEW_POS_ID = "25687777"
E = {
    "visible_items": 9, "left_count": 5, "right_count": 4,
    "left_cols": 1, "right_cols": 1, "left_rows": 5, "right_rows": 4,
}
E2 = {
    "visible_items": 9, "left_count": 4, "right_count": 5,
    "left_cols": 1, "right_cols": 1, "left_rows": 4, "right_rows": 5,
}
F = {
    "visible_items": 10, "left_count": 5, "right_count": 5,
    "left_cols": 1, "right_cols": 1, "left_rows": 5, "right_rows": 5,
}

def stop(why):
    raise SystemExit("STOP: "+why)

def require(cond,why):
    if not cond:stop(why)

def digest(blob):
    return hashlib.sha256(blob).hexdigest()

def assign_node(tree,key):
    nodes=[n for n in tree.body if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==key]
    require(len(nodes)==1,"Expected exactly one top-level "+key)
    return nodes[0]

def get_const(tree,key):
    return ast.literal_eval(assign_node(tree,key).value)

def safe_file(path):
    require(path.is_file() and not path.is_symlink(),
            "Missing/unexpected symlink: "+str(path))

def input_state_path(panel_source):
    # Only inventory state can require backup on switch 10 -> 9.
    # This file is NOT altered, restored or read as executable code.
    tree=ast.parse(panel_source)
    nodes=[n for n in tree.body if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id=="STATE_FILE"]
    if len(nodes)!=1:
        return None
    node=nodes[0].value
    if isinstance(node,ast.BinOp) and isinstance(node.op,ast.Add):
        if isinstance(node.left,ast.Name) and node.left.id=="PANEL_DIR":
            suffix=ast.literal_eval(node.right)
            if suffix=="items_state.txt":
                path=Path("/home/wa_stopshop_mb/WA/Main_program/Panel/items_state.txt")
                return path
    return None

def safety():
    require(os.geteuid()!=0 and os.getuid()==pwd.getpwnam("pi").pw_uid,
            "Run as local pi user, not sudo")
    require(APP.is_dir() and not APP.is_symlink(),
            "Tropicarium application directory not found")
    for p in (PANEL,BACKEND,FISCAL,STATE):
        safe_file(p)
        require(p.resolve().is_relative_to(APP.resolve()),
                "Application file escapes Tropicarium directory: "+str(p))
    require((APP/".tropicarium_v9_customer_grid_recursion").is_file(),
            "Working Tropicarium customer-grid V9 marker missing")
    panel=PANEL.read_text(encoding="utf-8")
    backend=BACKEND.read_text(encoding="utf-8")
    fiscal=FISCAL.read_text(encoding="utf-8")
    tree=ast.parse(panel)
    bt=ast.parse(backend)
    conf=get_const(tree,"PANEL_TYPE_CONFIGS")
    require(isinstance(conf,dict),"Module configuration is not a dictionary")
    require(conf.get("E")==E,"Original E 5+4 module differs")
    require(conf.get("F")==F,"Original F 5+5 module differs")
    require(get_const(tree,"PANEL_POSITION")==0,
            "This patch expects the LOCAL MAIN module at position 0")
    require(get_const(bt,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
            "Wrong backend identity (not Tropicarium)")
    require(get_const(bt,"RECEIPT_PRINTER_ENABLED") is False,
            "Receipt printer unexpectedly enabled")
    require({"bp_sent=0","allowed=0"} <=
            set(STATE.read_text(encoding="utf-8").splitlines()),
            "FURS/BP registration is not disabled")
    require("Tropicarium fiscalisation disabled" in fiscal,
            "FURS hard stop missing from Fiscalisation.py")
    require("from tropicarium_theme import" in panel,
            "V18 green theme missing; not the expected working kiosk")
    require("PAYMENT_ENABLED" in panel and "PAYMENT_POS_ID" in panel,
            "POS config missing")
    dll=get_const(tree,"PAYMENT_DLL_PATH")
    ip=get_const(tree,"PAYMENT_TERMINAL_IP")
    port=get_const(tree,"PAYMENT_TERMINAL_PORT")
    currency=get_const(tree,"PAYMENT_CURRENCY")
    integrator=get_const(tree,"PAYMENT_INTEGRATOR_ID")
    require(isinstance(dll,str) and dll.startswith("/home/wa_stopshop_mb/WA/"),
            "Unexpected TIM library path")
    require(isinstance(ip,str) and ip.strip() and isinstance(port,int)
            and 1<=port<=65535,"Unexpected terminal IP/port")
    require(currency=="EUR","Currency is not EUR")
    require(isinstance(integrator,str) and integrator.strip(),
            "Missing existing TIM integrator configuration")
    return panel,conf,tree,(dll,ip,port)

def replace_assignment(lines,node,expected,new_value):
    old=ast.literal_eval(node.value)
    require(old==expected,
            "Unexpected existing "+getattr(node.targets[0],"id","setting")+
            " value; no edits")
    require(node.lineno==node.end_lineno,
            "Unexpected multiline assignment")
    i=node.lineno-1
    line=lines[i]
    start=node.value.col_offset
    end=node.value.end_col_offset
    require(ast.literal_eval(line[start:end])==old,
            "Assignment source position mismatch")
    lines[i]=line[:start]+repr(new_value)+line[end:]

def modify(source):
    tree=ast.parse(source)
    configs=get_const(tree,"PANEL_TYPE_CONFIGS")
    require("E2" not in configs,
            "E2 configuration already exists; refuse duplicate")
    require(get_const(tree,"PANEL_TYPE")=="F",
            "Current main panel must be F before switching to E2")
    require(get_const(tree,"PAYMENT_ENABLED") is False,
            "Payment is already enabled; refuse to change existing config")
    existing_id=get_const(tree,"PAYMENT_POS_ID")
    # Earlier Tropicarium staging may contain a blank value, an int, None,
    # or a nonnumeric commissioning placeholder. They are safe to replace
    # because the target TIM integration expects a POS ID string.
    require(
        existing_id is None or
        (type(existing_id) is int and 0 <= existing_id <= 999999999999999) or
        (type(existing_id) is str and len(existing_id) <= 128 and
         "\\n" not in existing_id and "\\r" not in existing_id),
        "Existing POS ID has an unsupported type; refusing to alter it"
    )

    lines=source.splitlines(keepends=True)
    # Patching same original lines before inserting the new dictionary entry
    # avoids AST line-number displacement.
    replace_assignment(lines,assign_node(tree,"PANEL_TYPE"),"F","E2")
    replace_assignment(lines,assign_node(tree,"PAYMENT_ENABLED"),False,True)
    replace_assignment(lines,assign_node(tree,"PAYMENT_POS_ID"),existing_id,NEW_POS_ID)

    node=assign_node(tree,"PANEL_TYPE_CONFIGS")
    require(isinstance(node.value,ast.Dict),
            "Module configuration is not a literal dictionary")
    close=node.end_lineno-1
    require(lines[close].strip()=="}",
            "Expected PANEL_TYPE_CONFIGS closing brace on its own line")
    prior=lines[close-1].rstrip()
    require(prior.endswith(","),
            "Previous module configuration must have a trailing comma")
    values=", ".join(repr(k)+": "+repr(v) for k,v in E2.items())
    new_entry="    'E2': {"+values+"},\n"
    lines.insert(close,new_entry)
    updated="".join(lines)
    compile(updated,str(PANEL),"exec")
    newtree=ast.parse(updated)
    newconfig=get_const(newtree,"PANEL_TYPE_CONFIGS")
    require(newconfig.get("E2")==E2 and newconfig.get("E")==E
            and newconfig.get("F")==F,
            "E2/E/F post-patch validation failed")
    for name,value in configs.items():
        require(newconfig.get(name)==value,
                "Unrelated "+str(name)+" layout was changed")
    require(get_const(newtree,"PANEL_TYPE")=="E2",
            "Main module was not set to E2")
    require(get_const(newtree,"PAYMENT_ENABLED") is True
            and get_const(newtree,"PAYMENT_POS_ID")==NEW_POS_ID,
            "POS settings validation failed")
    for name in ("PAYMENT_DLL_PATH","PAYMENT_TERMINAL_IP",
                 "PAYMENT_TERMINAL_PORT","PAYMENT_CURRENCY",
                 "PAYMENT_INTEGRATOR_ID","PANEL_POSITION",
                 "ADS_ENABLED"):
        require(get_const(newtree,name)==get_const(tree,name),
                name+" changed unexpectedly")
    return updated,existing_id

def plan():
    panel,conf,tree,payment=safety()
    require(not MARK.exists(),"V21 already installed; use --status/--rollback")
    updated,old_id=modify(panel)
    dll,ip,port=payment
    itemfile=input_state_path(panel)
    print("=== TROPICARIUM V21 / E2 + POS CONFIGURATION ===")
    print("PASS: E preserved 5 left + 4 right, F preserved 5+5")
    print("PASS: new E2 = 4 left + 5 right, 9 displayed slots")
    print("PASS: main selection F -> E2")
    print("PASS: POS False -> True, POS ID",old_id,"->",NEW_POS_ID)
    print("PASS: existing terminal IP/port:",ip,port,"(preserved)")
    print("PASS: TIM library path preserved:",dll)
    print("PASS: FURS/Fiscalisation remains DISABLED")
    print("PASS: Ads, green theme, accounts, backend and ESP source untouched")
    print("WARNING: enabling POS can allow real card charges after kiosk restart.")
    print("WARNING: no payment transaction is issued by this script.")
    print("WARNING: E2 uses 9 slots; item #10 from F is no longer visible.")
    if itemfile is not None:
        print("Original inventory file:",itemfile,
              "(will backup before apply if present)")
    else:
        print("Inventory source dynamically configured; review inventory backup manually")
    if not Path(dll).is_file():
        print("WARNING: TIM shared library not found at configured path.")
        print("         POS may fail at startup until the library is installed.")
    return panel,updated,payment,itemfile

def atomic(path,data):
    safe_file(path)
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v21_",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp,stat.S_IMODE(st.st_mode))
        os.chown(temp,st.st_uid,st.st_gid)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def apply():
    before,after,payment,itemfile=plan()
    directory=PRIVATE/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    require(not directory.exists(),"Backup destination exists")
    directory.mkdir(mode=0o700,parents=True,exist_ok=False)
    saved=directory/"Panel.py"
    saved.write_bytes(before.encode("utf-8"))
    saved.chmod(0o600)
    items_backup=None
    if itemfile is not None and itemfile.is_file() and not itemfile.is_symlink():
        items_backup=directory/"items_state.txt"
        items_backup.write_bytes(itemfile.read_bytes())
        items_backup.chmod(0o600)
    require(PANEL.read_text(encoding="utf-8")==before,
            "Panel.py changed while preparing patch")
    atomic(PANEL,after.encode("utf-8"))
    marker={
        "version":21,
        "before_sha256":digest(before.encode("utf-8")),
        "after_sha256":digest(after.encode("utf-8")),
        "backup":str(saved),
        "items_backup":str(items_backup) if items_backup else None,
        "original_pos_id":get_const(ast.parse(before),"PAYMENT_POS_ID"),
    }
    try:
        fd,temp=tempfile.mkstemp(prefix=".tropicarium_v21_state_",dir=APP)
        with os.fdopen(fd,"w",encoding="utf-8") as file:
            json.dump(marker,file,indent=2)
            file.write("\n")
        os.chmod(temp,0o600)
        os.replace(temp,MARK)
    except BaseException:
        if PANEL.read_text(encoding="utf-8")==after:
            atomic(PANEL,before.encode("utf-8"))
        raise
    print("APPLIED: Tropicarium main=E2 (4+5); POS enabled, ID="+NEW_POS_ID)
    print("PRIVATE BACKUP:",directory)
    print("FURS remains OFF; no charges or backend changes performed yet.")
    print("NEXT: systemctl --user restart tropicarium-kiosk.service")
    print("Then verify 4/5 UI and terminal-ready status without a real sale.")

def status():
    panel,conf,tree,payment=safety()
    print("Tropicarium main module:",get_const(tree,"PANEL_TYPE"))
    for name in ("E","E2","F"):
        c=conf.get(name)
        print(name+":",c if c else "not defined")
    print("POS enabled:",get_const(tree,"PAYMENT_ENABLED"))
    print("POS ID:",get_const(tree,"PAYMENT_POS_ID"))
    print("POS terminal IP,port:",payment[1],payment[2])
    print("Fiscal state:",STATE.read_text(encoding="utf-8").strip().replace("\n",", "))
    print("V21 marker present:",MARK.is_file())
    if MARK.is_file():
        record=json.loads(MARK.read_text(encoding="utf-8"))
        print("Panel unchanged after patch:",
              digest(PANEL.read_bytes())==record.get("after_sha256"))

def rollback():
    panel,conf,tree,payment=safety()
    require(MARK.is_file() and not MARK.is_symlink(),"V21 marker missing")
    record=json.loads(MARK.read_text(encoding="utf-8"))
    backup=Path(record["backup"])
    require(backup.parent.parent==PRIVATE
            and backup.is_file() and not backup.is_symlink(),
            "Unsafe backup path")
    saved=backup.read_bytes()
    require(digest(saved)==record["before_sha256"],
            "Backup checksum mismatch")
    require(digest(PANEL.read_bytes())==record["after_sha256"],
            "Panel.py edited since V21; automatic rollback would erase edits")
    atomic(PANEL,saved)
    MARK.unlink()
    print("ROLLED BACK: restored F module and previous POS configuration.")
    print("Item-state file is NOT overwritten; private original backup retained.")
    print("Restart kiosk: systemctl --user restart tropicarium-kiosk.service")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for opt in ("check","apply","status","rollback"):
        group.add_argument("--"+opt,action="store_true")
    args=parser.parse_args()
    if args.check:
        plan()
        print("CHECK ONLY: no file changed, no terminal connection made.")
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
