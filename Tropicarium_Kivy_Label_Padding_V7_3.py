#!/usr/bin/env python3
"""Tropicarium V7.3: repair only the remaining invalid 4-item Kivy Label.padding.

Accepts zero/one/both of the two known labels already corrected; changes only
4-item padding on instructions_body or terms_body. Backups and --check first.
No other BoxLayout paddings or business logic touched.
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess

APP=Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
PANEL=APP/'Panel.py'
BACKEND=APP/'Panel_backend_merged.py'
STATE=APP/'bp_sent.txt'
FISCAL=APP/'Fiscalisation.py'
MARK=APP/'.tropicarium_kivy_label_padding_v7_3'
OLD='padding: [0, 0, 0, dp(70)]'
NEW='padding: [0, 0]'
TARGETS={'instructions_body','terms_body'}

def stop(message): raise SystemExit('STOP: '+message)
def require(cond,message):
    if not cond: stop(message)

def setting(src,name):
    nodes=[n for n in ast.parse(src).body if isinstance(n,ast.Assign)
           for target in n.targets if isinstance(target,ast.Name) and target.id==name]
    require(len(nodes)==1,'Expected one top-level '+name+' assignment')
    return ast.literal_eval(nodes[0].value)

def label_paddings(lines):
    found={}
    for target in TARGETS:
        ids=[i for i,line in enumerate(lines) if line.strip()=='id: '+target]
        require(len(ids)==1,f'{target}: expected exactly one matching id; got {len(ids)}')
        idx=ids[0]
        id_indent=len(lines[idx])-len(lines[idx].lstrip(' '))
        # Require the owner of the ID to be a Label declaration at the previous
        # widget level; ignore comments/blank lines but not other widgets.
        previous=idx-1
        while previous>=0 and not lines[previous].strip():
            previous-=1
        require(previous>=0 and lines[previous].strip()=='Label:' and
                len(lines[previous])-len(lines[previous].lstrip(' '))<id_indent,
                f'{target}: expected a Label immediately preceding its id')
        matches=[]
        for j in range(idx+1,len(lines)):
            text=lines[j].strip()
            if not text:
                continue
            indent=len(lines[j])-len(lines[j].lstrip(' '))
            if indent<id_indent:
                break
            if indent==id_indent and text.startswith('padding:'):
                matches.append(j)
        require(len(matches)<=1,f'{target}: multiple Label padding properties')
        found[target] = matches[0] if matches else None
    return found

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    require(args.check!=args.apply,'Specify exactly one of --check or --apply')
    require(os.geteuid()!=0,'Run as pi, not sudo')
    require(APP.is_dir() and not APP.is_symlink(),'Tropicarium installation missing')
    for p in (PANEL,BACKEND,FISCAL,STATE):
        require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(APP.resolve()),
                'Missing or unsafe file: '+str(p))
    require((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 patch marker missing')
    require(not MARK.exists(),'V7.3 already applied')
    for p in (APP/'.tropicarium_kivy_label_padding_v7',APP/'.tropicarium_kivy_label_padding_v7_1',APP/'.tropicarium_kivy_label_padding_v7_2'):
        require(not p.exists(), 'Earlier patch appears to have been applied: '+p.name)
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        status=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        require(status.stdout.strip() not in ('active','activating','reloading'),unit+' is active; stop it first')
    source=PANEL.read_text(encoding='utf-8')
    backend=BACKEND.read_text(encoding='utf-8')
    fiscal=FISCAL.read_text(encoding='utf-8')
    state=set(STATE.read_text(encoding='utf-8').splitlines())
    require(setting(source,'PANEL_TYPE')=='F','Main F module missing')
    config=setting(source,'PANEL_TYPE_CONFIGS')
    require((config['E']['visible_items'],config['E']['left_count'],config['E']['right_count'])==(9,5,4),'E layout wrong')
    require((config['F']['visible_items'],config['F']['left_count'],config['F']['right_count'])==(10,5,5),'F layout wrong')
    require(setting(source,'PAYMENT_ENABLED') is False,'POS enabled')
    require(setting(backend,'RECEIPT_PRINTER_ENABLED') is False,'Printer enabled')
    require({'bp_sent=0','allowed=0'} <= state,'BP/FURS gates are not disabled')
    require('Tropicarium fiscalisation disabled' in fiscal,'V6 fiscal guard absent')

    lines=source.splitlines(keepends=True)
    found=label_paddings(lines)
    edits=[]
    for target in sorted(TARGETS):
        j=found[target]
        if j is None:
            print(f'INFO: {target}: no explicit padding property; unchanged')
            continue
        value=lines[j].strip()
        print(f'INFO: {target} padding, line {j+1}: {value}')
        if value==OLD:
            edits.append((target,j))
        elif value==NEW:
            print('PASS: already compatible')
        else:
            print('INFO: nonmatching padding left unchanged')
    require(len(edits)>=1,'No known invalid label padding found; inspect instead of modifying')
    require(len(edits)<=2,'Unexpected count of label edits')
    changed={j for _,j in edits}
    other=[i+1 for i,line in enumerate(lines) if line.strip()==OLD and i not in changed]
    if other:
        print('WARNING: same padding expression elsewhere (not touched):',other)
    revised_lines=lines[:]
    for target,j in edits:
        revised_lines[j]=lines[j].replace(OLD,NEW,1)
        print(f'FIX: {target} at line {j+1}: {OLD} -> {NEW}')
    revised=''.join(revised_lines)
    require(source!=revised,'No source changes would be made')
    compile(revised,str(PANEL),'exec')
    print('PASS: Python source compiles, original E/F and payment/fiscalization settings preserved')
    if args.check:
        print('DRY RUN ONLY: nothing modified or started')
        return
    backup=APP/('Panel_before_Tropicarium_Kivy_V7_3_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    require(not backup.exists(),'Backup already exists')
    shutil.copy2(PANEL,backup)
    temp=PANEL.with_name('Panel.py.tropicarium_v7_3_tmp')
    try:
        with temp.open('x',encoding='utf-8') as fp:
            fp.write(revised)
        os.chmod(temp,PANEL.stat().st_mode & 0o777)
        os.replace(temp,PANEL)
        MARK.write_text('Kivy 2.1 label padding adjustment on known terms/instructions IDs only\n',encoding='utf-8')
    finally:
        if temp.exists(): temp.unlink()
    print('APPLIED to installed Tropicarium Panel.py; BACKUP:',backup)
    print('No services started. Orhideja not changed.')

if __name__=='__main__':
    main()
