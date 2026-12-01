#!/usr/bin/env python3
"""Tropicarium V7.2 Kivy 2.1 Label.padding fix, scoped to label IDs.

Changes ONLY the two exact 4-item padding lines belonging to unique
instructions_body / terms_body widget IDs. Keeps enclosing BoxLayout padding.
Install path: /home/wa_stopshop_mb/WA/Main_program/Fis/Panel.py
Command: python3 Tropicarium_Kivy_Label_Padding_V7_2.py --check | --apply
"""
from pathlib import Path
import argparse
import ast
from datetime import datetime, timezone
import os
import shutil
import subprocess

APP = Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
PANEL = APP / 'Panel.py'
BACKEND = APP / 'Panel_backend_merged.py'
FISCAL = APP / 'Fiscalisation.py'
STATE = APP / 'bp_sent.txt'
MARK = APP / '.tropicarium_kivy_label_padding_v7_2'
TARGETS = ('instructions_body','terms_body')
OLD = 'padding: [0, 0, 0, dp(70)]'
NEW = 'padding: [0, 0]'

def stop(message):
    raise SystemExit('STOP: '+message)

def require(condition,message):
    if not condition: stop(message)

def literal(source,name):
    hits = []
    for node in ast.parse(source).body:
        if isinstance(node,ast.Assign):
            for target in node.targets:
                if isinstance(target,ast.Name) and target.id==name:
                    hits.append(node)
    require(len(hits)==1,'Expected one top-level '+name+' assignment')
    return ast.literal_eval(hits[0].value)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args=parser.parse_args()
    require(args.check!=args.apply,'Specify --check or --apply')
    require(os.geteuid()!=0,'Run as pi, not sudo')
    require(APP.is_dir() and not APP.is_symlink(),'Installed Tropicarium app directory missing')
    for p in (PANEL,BACKEND,FISCAL,STATE):
        require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(APP.resolve()),'Missing or unsafe file: '+str(p))
    require((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 marker missing')
    require(not MARK.exists(),'V7.2 already applied')
    require(not (APP/'.tropicarium_kivy_label_padding_v7').exists(), 'V7 apparently applied: inspect before V7.2')
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        status=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        require(status.stdout.strip() not in ('active','activating','reloading'),f'{unit} is running; stop before patch')
    source=PANEL.read_text(encoding='utf-8')
    backend=BACKEND.read_text(encoding='utf-8')
    fiscal=FISCAL.read_text(encoding='utf-8')
    require(literal(source,'PANEL_TYPE')=='F','Main module not F')
    layouts=literal(source,'PANEL_TYPE_CONFIGS')
    require(layouts['F']['visible_items']==10 and layouts['F']['left_count']==5 and layouts['F']['right_count']==5, 'F layout changed')
    require(layouts['E']['visible_items']==9 and layouts['E']['left_count']==5 and layouts['E']['right_count']==4, 'E layout changed')
    require(literal(source,'PAYMENT_ENABLED') is False,'POS payment enabled')
    require(literal(backend,'RECEIPT_PRINTER_ENABLED') is False,'Receipt printing enabled')
    require({'bp_sent=0','allowed=0'} <= set(STATE.read_text(encoding='utf-8').splitlines()),'BP/FURS gates are not disabled')
    require('Tropicarium fiscalisation disabled' in fiscal,'V6 fiscal guard missing')
    lines=source.splitlines(keepends=True)
    print('INFO: matching 4-value padding lines in complete file:',
          sum(line.strip()==OLD for line in lines))
    # Never require a whole-file count; unrelated widgets can use the same padding.
    changes={}
    for widget_id in TARGETS:
        hits=[i for i,line in enumerate(lines) if line.strip()==f'id: {widget_id}']
        require(len(hits)==1,f'{widget_id}: expected one widget ID, found {len(hits)}')
        i=hits[0]
        id_indent=len(lines[i])-len(lines[i].lstrip(' '))
        padding_hits=[]
        for j in range(i+1,min(i+24,len(lines))):
            line=lines[j]
            indent=len(line)-len(line.lstrip(' '))
            if line.strip() and indent < id_indent:
                break
            if line.strip().startswith('padding:') and indent==id_indent:
                padding_hits.append(j)
        require(len(padding_hits)==1,f'{widget_id}: expected exactly one padding in label block')
        j=padding_hits[0]
        require(lines[j].strip()==OLD,f'{widget_id}: padding is not expected four-value expression')
        require(j not in changes, f'Duplicate padding assignment at line {j+1}')
        changes[j]=widget_id
    require(len(changes)==2,'Must fix both labels together')
    revised_lines=lines[:]
    for j,name in sorted(changes.items()):
        revised_lines[j]=lines[j].replace(OLD,NEW,1)
        print(f'PASS: {name} line {j+1}: {OLD} -> {NEW}')
    revised=''.join(revised_lines)
    remaining = [i+1 for i,line in enumerate(revised_lines) if line.strip()==OLD]
    if remaining:
        print('INFO: other identical padding expressions left unchanged at lines:', remaining)
    compile(revised,str(PANEL),'exec')
    print('PASS: Python source compiles; original BoxLayout paddings untouched')
    print('PASS: F/E module layouts, POS, BP/FURS, backend config unchanged')
    if args.check:
        print('DRY RUN ONLY. NO FILES MODIFIED.')
        return
    backup=APP/('Panel_before_Tropicarium_Kivy_V7_2_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    require(not backup.exists(),'Backup name collision')
    shutil.copy2(PANEL,backup)
    temp=PANEL.with_name(PANEL.name+'.tropicarium_v7_2_tmp')
    try:
        with temp.open('x',encoding='utf-8') as f: f.write(revised)
        os.chmod(temp,PANEL.stat().st_mode & 0o777)
        os.replace(temp,PANEL)
        MARK.write_text('Tropicarium V7.2: only instructions_body/terms_body Label padding fixed\n',encoding='utf-8')
    finally:
        if temp.exists(): temp.unlink()
    print('APPLIED: Tropicarium Panel.py only. Backup:',backup)
    print('No services started. Orhideja unchanged.')
    print('Retry manual Kivy kiosk startup; no unattended boot enabled.')

if __name__=='__main__':
    main()
