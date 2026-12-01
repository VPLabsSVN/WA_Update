#!/usr/bin/env python3
"""Tropicarium V7 Kivy 2.1 Label.padding compatibility fix.

Only modifies the two terms/instructions Label.padding expressions in the
INSTALLED Tropicarium Panel.py. Leaves BoxLayout four-sided padding untouched.
Usage: python3 Tropicarium_Kivy_Label_Padding_V7.py --check | --apply
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess

APP = Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
PANEL = APP / 'Panel.py'
BACKEND = APP / 'Panel_backend_merged.py'
STATE = APP / 'bp_sent.txt'
MARK = APP / '.tropicarium_kivy_label_padding_v7'
TARGETS = ('instructions_body', 'terms_body')
OLD = 'padding: [0, 0, 0, dp(70)]'
NEW = 'padding: [0, 0]'

def stop(message):
    raise SystemExit('STOP: '+message)

def require(condition, message):
    if not condition: stop(message)

def literal(source, name):
    hits = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    hits.append(node)
    require(len(hits) == 1, f'Expected one {name} assignment')
    return ast.literal_eval(hits[0].value)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--apply', action='store_true')
    opts = parser.parse_args()
    require(opts.check != opts.apply, 'Specify --check or --apply')
    require(os.geteuid() != 0, 'Run as pi, not sudo')
    require(APP.is_dir() and not APP.is_symlink(), 'Standard-path Tropicarium installation missing')
    require(PANEL.is_file() and not PANEL.is_symlink() and PANEL.resolve().is_relative_to(APP.resolve()), 'Unsafe Panel.py')
    require(BACKEND.is_file() and not BACKEND.is_symlink(), 'Backend file missing')
    require(not MARK.exists(), 'V7 already installed; inspect current file rather than running again')
    require((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 marker missing')
    for unit in ('bouquetmat.service', 'bouquetmat-ads.service', 'inverter-udp-bridge.service'):
        status = subprocess.run(['systemctl', '--user', 'is-active', unit],capture_output=True, text=True, timeout=10)
        require(status.stdout.strip() not in ('active','activating','reloading'), f'{unit} is running; stop before modifying')
    source = PANEL.read_text(encoding='utf-8')
    back = BACKEND.read_text(encoding='utf-8')
    require(literal(source,'PANEL_TYPE')=='F', 'Main module type is not F')
    layout=literal(source, 'PANEL_TYPE_CONFIGS')
    require(layout['F']['visible_items']==10 and layout['E']['visible_items']==9, 'E/F layouts changed')
    require(literal(source,'PAYMENT_ENABLED') is False, 'POS enabled; abort')
    require(literal(back,'RECEIPT_PRINTER_ENABLED') is False, 'Printing enabled; abort')
    require(STATE.is_file() and {'bp_sent=0','allowed=0'} <= set(STATE.read_text(encoding='utf-8').splitlines()),
            'Fiscal state not disabled')
    lines = source.splitlines(keepends=True)
    edited = []
    for widget_id in TARGETS:
        hits=[i for i,line in enumerate(lines) if line.strip() == f'id: {widget_id}']
        require(len(hits)==1, f'{widget_id}: expected exactly one matching widget id')
        i=hits[0]
        id_indent = len(lines[i])-len(lines[i].lstrip(' '))
        preceding=lines[max(0,i-5):i]
        require(any(line.strip()=='Label:' and len(line)-len(line.lstrip(' ')) == id_indent-4 for line in preceding),
                f'{widget_id}: id does not belong to an expected Label block')
        pads=[]
        for j in range(i+1,min(i+18,len(lines))):
            line=lines[j]
            indent=len(line)-len(line.lstrip(' '))
            if line.strip() and indent < id_indent:
                break
            if line.strip().startswith('padding:') and indent==id_indent:
                pads.append(j)
        require(len(pads)==1, f'{widget_id}: expected exactly one padding declaration')
        j=pads[0]
        require(lines[j].strip()==OLD, f'{widget_id}: unexpected padding: {lines[j].strip()}')
        lines[j]=lines[j].replace(OLD, NEW, 1)
        edited.append(widget_id)
    revised=''.join(lines)
    require(source.count(OLD) >= 2, 'Expected original 4-valued Label padding not found')
    require(source != revised and revised.count(NEW) >= 2, 'No modifications made')
    compile(revised, str(PANEL),'exec')
    print('PASS: Kivy 2.1 two-value Label.padding for instructions and terms screens')
    print('PASS: BoxLayout and other layout padding unchanged')
    print('PASS: Python source compiles, E/F layout and POS/FURS gate intact')
    if opts.check:
        print('DRY RUN ONLY. No changes written.')
        return
    backup=APP/('Panel_before_Tropicarium_Kivy_V7_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    require(not backup.exists(), 'Timestamped backup exists')
    shutil.copy2(PANEL, backup)
    temp=PANEL.with_name(PANEL.name+'.tropicarium_v7_tmp')
    try:
        with temp.open('x',encoding='utf-8') as fp:
            fp.write(revised)
        os.chmod(temp,PANEL.stat().st_mode & 0o777)
        os.replace(temp,PANEL)
        MARK.write_text('V7: instructions_body + terms_body use Kivy 2.1 Label.padding 2 values\n',encoding='utf-8')
    finally:
        if temp.exists(): temp.unlink()
    print('APPLIED to installed Tropicarium Panel.py only.')
    print('BACKUP:',backup)
    print('No services started, no controller commands sent, Orhideja unchanged.')
    print('Retry a manual kiosk launch, do not enable unattended boot yet.')

if __name__=='__main__':
    main()
