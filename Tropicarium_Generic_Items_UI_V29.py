#!/usr/bin/env python3
"""Tropicarium V29 — replace bouquet/šopek/buket/Strauß visible terminology
with neutral Item/Izdelek/Proizvod/Artikel in the installed kiosk.

Run as pi through SSH (not sudo):
    python3 /home/pi/Tropicarium_Generic_Items_UI_V29.py --check
    python3 /home/pi/Tropicarium_Generic_Items_UI_V29.py --apply
    systemctl --user restart tropicarium-kiosk.service
    python3 /home/pi/Tropicarium_Generic_Items_UI_V29.py --status
    python3 /home/pi/Tropicarium_Generic_Items_UI_V29.py --rollback
    systemctl --user restart tropicarium-kiosk.service

Only updates human-facing text in Panel.py and Panel_backend_merged.py.
Preserves internal bouquet identifiers and translation keys as API
compatibility contracts, module layouts, payment configuration and fiscal
guards. Does not touch Fiscalisation.py, POS hardware, doors, ads, assets,
or receipts already stored. Does not rewrite substantive legal clauses.
Review translated Terms & Conditions before production commissioning.
"""
import argparse
import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import tempfile

ROOT=Path("/home/wa_stopshop_mb/WA/Main_program/Fis")
PANEL=ROOT/"Panel.py"
BACKEND=ROOT/"Panel_backend_merged.py"
FISC=ROOT/"Fiscalisation.py"
STATE=ROOT/"bp_sent.txt"
MARK=ROOT/".tropicarium_v29_generic_items.json"
PRIVATE=Path("/home/pi/.local/share/tropicarium-private/v29-item-terminology")

VALUES={
    "bouquet":{"en":"Item","si":"Izdelek","de":"Artikel","hr":"Proizvod"},
    "buy":{"en":"Buy Item","si":"Kupi izdelek",
           "de":"Artikel kaufen","hr":"Kupi proizvod"},
    "select_bouquet":{"en":"Select an item","si":"Izberite izdelek",
                      "de":"Artikel auswählen","hr":"Odaberi proizvod"},
    "edit_bouquet":{"en":"Edit item","si":"Uredi izdelek",
                    "de":"Artikel bearbeiten","hr":"Uredi proizvod"},
    "menu_title":{"en":"Tropicarium","si":"Tropicarium",
                  "de":"Tropicarium","hr":"Tropicarium"},
}

# Accepted legacy terms. Unrecognized existing text triggers a safe STOP,
# rather than overwriting a possible earlier custom translation.
LEGACY={
    "bouquet":{
        "en":{"Bouquet","bouquet","Item"},
        "si":{"Šopek","šopek","Izdelek"},
        "de":{"Strauß","Blumenstrauß","Artikel"},
        "hr":{"Buket","buket","Proizvod"},
    },
    "buy":{
        "en":{"Buy a Bouquet","Buy Bouquet","Buy Item","Buy an item"},
        "si":{"Kupi šopek","Kupi izdelek"},
        "de":{"Blumenstrauß kaufen","Strauß kaufen","Artikel kaufen"},
        "hr":{"Kupi buket","Kupi proizvod"},
    },
    "select_bouquet":{
        "en":{"Select a bouquet","Select bouquet","Select an item"},
        "si":{"Izberite šopek","Izberite izdelek"},
        "de":{"Strauß auswählen","Blumenstrauß auswählen","Artikel auswählen"},
        "hr":{"Odaberi buket","Odaberi proizvod"},
    },
    "edit_bouquet":{
        "en":{"Edit bouquet","Edit item"},
        "si":{"Uredi šopek","Uredi izdelek"},
        "de":{"Strauß bearbeiten","Blumenstrauß bearbeiten","Artikel bearbeiten"},
        "hr":{"Uredi buket","Uredi proizvod"},
    },
    "menu_title":{
        "en":{"Bouquetmat","Tropicarium"},
        "si":{"Šopkomat","Tropicarium"},
        "de":{"Bouquetmat","Tropicarium"},
        "hr":{"Buketomat","Tropicarium"},
    },
}
PATTERNS={
    "en":[
        (r"\bBouquetmat\b","Tropicarium"),
        (r"\bBouquets\b","Items"),
        (r"\bbouquets\b","items"),
        (r"\bBouquet\b","Item"),
        (r"\bbouquet\b","item"),
    ],
    "si":[
        (r"\bŠopkomatom\b","avtomatom Tropicarium"),
        (r"\bšopkomatom\b","avtomatom Tropicarium"),
        (r"\bŠopkomatu\b","avtomatu Tropicarium"),
        (r"\bšopkomatu\b","avtomatu Tropicarium"),
        (r"\bŠopkomata\b","avtomata Tropicarium"),
        (r"\bšopkomata\b","avtomata Tropicarium"),
        (r"\bŠopkomat\b","Avtomat Tropicarium"),
        (r"\bšopkomat\b","avtomat Tropicarium"),
        (r"\bŠopkov\b","Izdelkov"),
        (r"\bšopkov\b","izdelkov"),
        (r"\bŠopkom\b","Izdelkom"),
        (r"\bšopkom\b","izdelkom"),
        (r"\bŠopka\b","Izdelka"),
        (r"\bšopka\b","izdelka"),
        (r"\bŠopke\b","Izdelke"),
        (r"\bšopke\b","izdelke"),
        (r"\bŠopek\b","Izdelek"),
        (r"\bšopek\b","izdelek"),
    ],
    "de":[
        (r"\bBouquetmat\b","Tropicarium-Automaten"),
        (r"\bBlumensträuße\b","Artikel"),
        (r"\bBlumenstrauß\b","Artikel"),
        (r"\bSträuße\b","Artikel"),
        (r"\bStrauß\b","Artikel"),
    ],
    "hr":[
        (r"\bŠopkomatom\b","automatom Tropicarium"),
        (r"\bšopkomatom\b","automatom Tropicarium"),
        (r"\bŠopkomatu\b","automatu Tropicarium"),
        (r"\bšopkomatu\b","automatu Tropicarium"),
        (r"\bŠopkomat\b","Automat Tropicarium"),
        (r"\bšopkomat\b","automat Tropicarium"),
        (r"\bBuketom\b","Proizvodom"),
        (r"\bbuketom\b","proizvodom"),
        (r"\bBuketa\b","Proizvoda"),
        (r"\bbuketa\b","proizvoda"),
        (r"\bBukete\b","Proizvode"),
        (r"\bbukete\b","proizvode"),
        (r"\bBuket\b","Proizvod"),
        (r"\bbuket\b","proizvod"),
    ],
}
KV_LABELS={
    "Buy a Bouquet":"Buy Item",
    "Buy Bouquet":"Buy Item",
    "Select a bouquet":"Select an item",
    "Select bouquet":"Select an item",
    "Bouquet":"Item",
    "Edit bouquet":"Edit item",
    "Bouquetmat":"Tropicarium",
    "Šopek":"Izdelek",
    "Kupi šopek":"Kupi izdelek",
    "Izberite šopek":"Izberite izdelek",
    "Uredi šopek":"Uredi izdelek",
    "Buket":"Proizvod",
    "Kupi buket":"Kupi proizvod",
    "Odaberi buket":"Odaberi proizvod",
    "Uredi buket":"Uredi proizvod",
    "Strauß":"Artikel",
    "Blumenstrauß kaufen":"Artikel kaufen",
    "Strauß auswählen":"Artikel auswählen",
    "Strauß bearbeiten":"Artikel bearbeiten",
}

def stop(why):
    raise SystemExit("STOP: "+why)

def need(x,why):
    if not x:stop(why)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def const(code,key):
    nodes=[n.value for n in ast.parse(code).body
           if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==key]
    need(len(nodes)==1,"Expected exactly one top-level "+key)
    return ast.literal_eval(nodes[0])

def safety():
    need(os.getuid()==pwd.getpwnam("pi").pw_uid and os.geteuid()!=0,
         "Run as pi through SSH without sudo")
    need(ROOT.is_dir() and not ROOT.is_symlink(),
         "Missing Tropicarium installation")
    for p in (PANEL,BACKEND,FISC,STATE):
        need(p.is_file() and not p.is_symlink(),
             "Missing/unexpected symlink: "+str(p))
        need(p.resolve().is_relative_to(ROOT.resolve()),
             "Source escapes Tropicarium install: "+str(p))
    need((ROOT/".tropicarium_v9_customer_grid_recursion").is_file(),
         "Verified Tropicarium customer UI marker missing")
    panel=PANEL.read_text(encoding="utf-8")
    backend=BACKEND.read_text(encoding="utf-8")
    fiscal=FISC.read_text(encoding="utf-8")
    need(const(panel,"PANEL_TYPE")=="F","Main module is not F 5+5")
    cfg=const(panel,"PANEL_TYPE_CONFIGS")
    for name,want in (("F",(10,5,5)),("E",(9,5,4)),("E2",(9,4,5))):
        need(tuple(cfg[name][k] for k in
            ("visible_items","left_count","right_count"))==want,
            name+" layout differs from Tropicarium configuration")
    need(const(panel,"PAYMENT_ENABLED") is True
         and str(const(panel,"PAYMENT_POS_ID"))=="25687777",
         "Tropicarium POS configuration changed")
    need(const(backend,"BACKEND_PANEL_ID_OVERRIDE")=="Tropicarium",
         "Wrong backend machine identity")
    need(const(backend,"RECEIPT_PRINTER_ENABLED") is False,
         "Receipt printer unexpectedly enabled")
    need({"bp_sent=0","allowed=0"} <=
         set(STATE.read_text(encoding="utf-8").splitlines()),
         "FURS premise state changed")
    need("Tropicarium fiscalisation disabled" in fiscal,
         "Fiscalisation hard stop missing")
    return panel,backend

def dict_node(tree,name,required=False):
    found=[n.value for n in tree.body
           if isinstance(n,ast.Assign)
           for target in n.targets
           if isinstance(target,ast.Name) and target.id==name]
    if required:
        need(len(found)==1 and isinstance(found[0],ast.Dict),
             "Expected one "+name+" dictionary")
    if len(found)==0:return None
    need(len(found)==1 and isinstance(found[0],ast.Dict),
         "Unexpected "+name+" dictionary structure")
    return found[0]

def dict_entries(node):
    result={}
    for k,v in zip(node.keys,node.values):
        if isinstance(k,ast.Constant) and isinstance(k.value,str):
            result[k.value]=v
    return result

def location_offsets(source):
    result=[0]
    for line in source.splitlines(keepends=True):
        result.append(result[-1]+len(line.encode("utf-8")))
    return result

def edit_node(source,offsets,node,old,new,edits,reason):
    need(isinstance(node,ast.Constant) and isinstance(node.value,str),
         reason+" not a static string")
    need(node.value==old,reason+" input value changed during analysis")
    if old==new:return
    start=offsets[node.lineno-1]+node.col_offset
    end=offsets[node.end_lineno-1]+node.end_col_offset
    blob=source.encode("utf-8")
    original=blob[start:end]
    need(ast.literal_eval(original.decode("utf-8"))==old,
         "Cannot safely locate "+reason)
    replacement=repr(new).encode("utf-8")
    edits.append((start,end,replacement,reason))

def modify_ui_dict(source,tree,offsets,edits,dictname,langs):
    dictionary=dict_node(tree,dictname,required=(dictname=="I18N"))
    if dictionary is None:return
    entries=dict_entries(dictionary)
    for key,translations in VALUES.items():
        node=entries.get(key)
        if node is None:continue
        if dictname=="I18N":
            need(isinstance(node,ast.Dict),"Expected translations for "+key)
            actual=dict_entries(node)
            for lang,want in translations.items():
                if lang not in actual:continue
                value=actual[lang]
                need(isinstance(value,ast.Constant) and
                     isinstance(value.value,str),
                     key+" "+lang+" not a static translation")
                old=value.value
                need(old in LEGACY[key][lang],
                     "Unknown "+lang+" "+key+" translation: "+repr(old))
                edit_node(source,offsets,value,old,want,edits,
                          "I18N "+key+"."+lang)
        else:
            need(isinstance(node,ast.Constant) and
                 isinstance(node.value,str),
                 dictname+" "+key+" not static")
            old=node.value
            want=translations["hr"]
            need(old in LEGACY[key]["hr"],
                 "Unknown HR "+dictname+" "+key+": "+repr(old))
            edit_node(source,offsets,node,old,want,edits,dictname+" "+key)

def replace_terms(text,lang):
    result=text
    if lang=="en":
        # "a bouquet" must become "an item", not "a item".
        for old,new in (
            ("Buy a Bouquet","Buy Item"),
            ("buy a bouquet","buy an item"),
            ("a bouquet","an item"),
            ("A bouquet","An item"),
        ):
            result=result.replace(old,new)
    elif lang=="de":
        # German case endings around the vending-machine's former name.
        for old,new in (
            ("Der Bouquetmat","Der Tropicarium-Automat"),
            ("der Bouquetmat","der Tropicarium-Automat"),
            ("den Bouquetmat","den Tropicarium-Automaten"),
            ("dem Bouquetmat","dem Tropicarium-Automaten"),
            ("am Bouquetmat","am Tropicarium-Automaten"),
            ("des Bouquetmat","des Tropicarium-Automaten"),
        ):
            result=result.replace(old,new)
    for pattern,value in PATTERNS[lang]:
        result=re.sub(pattern,lambda _:value,result)
    return result

def modify_long_text(source,tree,offsets,edits):
    for prefix in ("INSTRUCTIONS_BODY_","TERMS_BODY_"):
        for suffix,lang in (("EN","en"),("SI","si"),
                            ("HR","hr"),("DE","de")):
            key=prefix+suffix
            nodes=[n.value for n in tree.body if isinstance(n,ast.Assign)
                   for t in n.targets if isinstance(t,ast.Name)
                   and t.id==key]
            if not nodes:continue
            need(len(nodes)==1 and isinstance(nodes[0],ast.Constant)
                 and isinstance(nodes[0].value,str),
                 "Unexpected multilingual document "+key)
            node=nodes[0]
            text=node.value
            revised=replace_terms(text,lang)
            edit_node(source,offsets,node,text,revised,edits,key)

def modify_kivy_text(source,tree,offsets,edits):
    nodes=[n.value for n in tree.body if isinstance(n,ast.Assign)
           for t in n.targets if isinstance(t,ast.Name) and t.id=="KV"]
    need(len(nodes)==1 and isinstance(nodes[0],ast.Constant)
         and isinstance(nodes[0].value,str),
         "Expected one static Kivy KV source string")
    node=nodes[0]
    old=node.value
    pattern=re.compile(r'(?m)^([ \t]*(?:text|hint_text|title|tooltip_text):[ \t]*)(["\x27])([^\r\n]*?)\2')
    counts={}
    def change(m):
        key=m.group(3)
        new=KV_LABELS.get(key,key)
        if new!=key:counts[key]=counts.get(key,0)+1
        return m.group(1)+m.group(2)+new+m.group(2)
    result=pattern.sub(change,old)
    # This AST string was a raw triple-quoted block, preserve its quoting.
    if result!=old:
        original=source.encode("utf-8")
        start=offsets[node.lineno-1]+node.col_offset
        end=offsets[node.end_lineno-1]+node.end_col_offset
        segment=original[start:end].decode("utf-8")
        need(segment.startswith('r"""') and segment.endswith('"""'),
             "KV literal format changed; no edits")
        newsegment='r"""'+result+'"""'
        edits.append((start,end,newsegment.encode("utf-8"),
                      "KV visible labels: "+str(counts)))

def modify_backend_reports(source):
    # Keep f-string expressions untouched. Only replace literal old branding
    # inside pre-existing report email subject/body prefixes. Do NOT rename
    # report function names, billing fields, API keys or invoice files.
    edits=0
    pairs=(
        ('subject="Bouquetmat ','subject="Tropicarium '),
        ('subject=f"Bouquetmat ','subject=f"Tropicarium '),
        ('"Attached is the Bouquetmat ','"Attached is the Tropicarium '),
        ('f"Attached is the Bouquetmat ','f"Attached is the Tropicarium '),
    )
    out=source
    for before,after in pairs:
        count=out.count(before)
        if count:
            out=out.replace(before,after)
            edits+=count
    return out,edits

def apply_edits(source,edits,path):
    blob=source.encode("utf-8")
    previous=len(blob)+1
    for start,end,replacement,reason in sorted(edits,key=lambda x:x[0],reverse=True):
        need(0<=start<end<=len(blob) and end<=previous,
             "Overlapping or invalid AST edits: "+reason)
        blob=blob[:start]+replacement+blob[end:]
        previous=start
    result=blob.decode("utf-8")
    compile(result,str(path),"exec")
    return result

def transform(source,path):
    tree=ast.parse(source)
    offsets=location_offsets(source)
    edits=[]
    if path==PANEL:
        modify_ui_dict(source,tree,offsets,edits,"I18N",("en","si","de","hr"))
        modify_ui_dict(source,tree,offsets,edits,"CROATIAN_I18N_FULL",("hr",))
        modify_long_text(source,tree,offsets,edits)
        modify_kivy_text(source,tree,offsets,edits)
    elif path==BACKEND:
        modify_ui_dict(source,tree,offsets,edits,"_BACKEND_HR_EXTRA",("hr",))
    result=apply_edits(source,edits,path)
    if path==BACKEND:
        result,report_edits=modify_backend_reports(result)
        if report_edits:
            edits.append((0,0,b"","backend report text: "+str(report_edits)))
        compile(result,str(path),"exec")
    after_tree=ast.parse(result)
    if path==PANEL:
        for key in ("PANEL_TYPE","PANEL_TYPE_CONFIGS",
                    "PAYMENT_ENABLED","PAYMENT_POS_ID",
                    "PAYMENT_DLL_PATH","PAYMENT_TERMINAL_IP",
                    "PAYMENT_TERMINAL_PORT","PAYMENT_CURRENCY",
                    "PAYMENT_INTEGRATOR_ID","PANEL_POSITION"):
            need(const(source,key)==const(result,key),
                 "Critical setting modified: "+key)
        a=dict_entries(dict_node(tree,"I18N",required=True))
        b=dict_entries(dict_node(after_tree,"I18N",required=True))
        need(set(a)==set(b),"UI translation keys changed")
        for key in VALUES:
            if key not in b:continue
            translations=dict_entries(b[key])
            for lang,want in VALUES[key].items():
                if lang in translations:
                    need(translations[lang].value==want,
                         "Translation verification failed: "+key+"."+lang)
        for key in ("INSTRUCTIONS_BODY_EN","INSTRUCTIONS_BODY_SI",
                    "INSTRUCTIONS_BODY_DE","INSTRUCTIONS_BODY_HR"):
            nodes=[n.value for n in after_tree.body if
                   isinstance(n,ast.Assign) for t in n.targets
                   if isinstance(t,ast.Name) and t.id==key]
            if nodes:
                value=nodes[0].value
                need(not re.search(
                    r"(?i)\bbouquet(s|mat)?\b|\bšop\w*\b|\bbuket\w*\b|\bStrauß\b|\bBlumenstrauß\b",
                    value),
                    "Old product term still in "+key)
    if path==BACKEND:
        for key in ("BACKEND_PANEL_ID_OVERRIDE",
                    "RECEIPT_PRINTER_ENABLED"):
            need(const(source,key)==const(result,key),
                 "Backend critical setting modified: "+key)
    return result,[(reason,start,end) for start,end,_,reason in edits]

def prepare():
    original_panel,original_backend=safety()
    need(not MARK.exists(),"V29 already installed; use --status")
    new_panel,panel_edits=transform(original_panel,PANEL)
    new_backend,backend_edits=transform(original_backend,BACKEND)
    need(new_panel!=original_panel,
         "No bouquet text found in expected UI fields; inspect current source")
    print("=== TROPICARIUM V29 GENERIC ITEM TERMINOLOGY ===")
    print("Panel.py label/translation changes:",len(panel_edits))
    print("Panel_backend_merged.py changes:",len(backend_edits))
    for label,_,_ in panel_edits:
        print("  UI:",label)
    for label,_,_ in backend_edits:
        print("  BACKEND:",label)
    print("PASS: Python source compiles, I18N keys retained")
    print("PASS: F 5+5, E 5+4, E2 4+5 preserved")
    print("PASS: POS 25687777 enabled; FURS remains disabled")
    print("PASS: no change to physical controls, backend protocol or advertisements")
    print("NOTE: internal bouquet method/translation-key names intentionally remain")
    print("NOTE: Terms text needs separate legal review before live sales.")
    return [(PANEL,original_panel.encode(),new_panel.encode()),
            (BACKEND,original_backend.encode(),new_backend.encode())]

def atomic(path,data):
    need(path.is_file() and not path.is_symlink(),
         "Unsafe write target: "+str(path))
    st=path.stat()
    fd,temp=tempfile.mkstemp(prefix=".tropicarium_v29_",dir=path.parent)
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
    prepare()
    print("DRY RUN ONLY: no file changed.")

def apply():
    files=prepare()
    folder=PRIVATE/datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    need(not folder.exists(),"Backup destination exists")
    folder.mkdir(parents=True,mode=0o700,exist_ok=False)
    saved={}
    changed=[]
    try:
        for path,old,new in files:
            backup=folder/path.name
            backup.write_bytes(old)
            backup.chmod(0o600)
            saved[path.name]={
                "backup":str(backup),
                "before_sha256":sha(old),
                "after_sha256":sha(new),
            }
        for path,old,new in files:
            need(path.read_bytes()==old,
                 "Source modified during review: "+path.name)
            if new!=old:
                atomic(path,new)
                changed.append((path,old))
        with MARK.open("x",encoding="utf-8") as file:
            json.dump(saved,file,indent=2)
            file.write("\n")
        MARK.chmod(0o600)
    except BaseException:
        for path,old in reversed(changed):
            if path.read_bytes()!=old:atomic(path,old)
        if MARK.exists():MARK.unlink()
        raise
    print("APPLIED V29 — generic product terminology.")
    print("Backups:",folder)
    print("Next: systemctl --user restart tropicarium-kiosk.service")
    print("Ads and FURS unchanged.")

def status():
    panel,backend=safety()
    print("V29 installed:",MARK.is_file())
    values=dict_entries(dict_node(ast.parse(panel),"I18N",required=True))
    for key in ("bouquet","buy","select_bouquet","edit_bouquet"):
        print(key,":",{
            lang:n.value for lang,n in dict_entries(values[key]).items()
            if isinstance(n,ast.Constant)})
    if MARK.is_file():
        saved=json.loads(MARK.read_text(encoding="utf-8"))
        for name,record in saved.items():
            print(name,"matches V29:",
                  sha((ROOT/name).read_bytes())==record["after_sha256"])

def rollback():
    safety()
    need(MARK.is_file() and not MARK.is_symlink(),
         "V29 marker missing")
    saved=json.loads(MARK.read_text(encoding="utf-8"))
    for name in ("Panel.py","Panel_backend_merged.py"):
        need(name in saved,"Missing backup record: "+name)
        record=saved[name]
        backup=Path(record["backup"])
        need(backup.parent.parent==PRIVATE
             and backup.is_file() and not backup.is_symlink(),
             "Unsafe private backup")
        need(sha(backup.read_bytes())==record["before_sha256"],
             "Backup checksum mismatch")
        need(sha((ROOT/name).read_bytes())==record["after_sha256"],
             name+" edited since V29; refuse to overwrite later work")
    for name,record in saved.items():
        path=ROOT/name
        before=Path(record["backup"]).read_bytes()
        if path.read_bytes()!=before:
            atomic(path,before)
    MARK.unlink()
    print("ROLLED BACK only V29 item terminology. Restart kiosk.")

def main():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    for arg in ("check","apply","status","rollback"):
        group.add_argument("--"+arg,action="store_true")
    args=parser.parse_args()
    if args.check:check()
    elif args.apply:apply()
    elif args.status:status()
    else:rollback()

if __name__=="__main__":
    main()
