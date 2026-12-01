#!/usr/bin/env python3
"""Tropicarium V7.4: target the offending Label.padding, not all terms labels.

Run on the NEW Tropicarium Pi:
  python3 Tropicarium_Kivy_Label_Padding_V7_4.py --check
  python3 Tropicarium_Kivy_Label_Padding_V7_4.py --apply

Does not modify the source on the original Orhideja machine. Does not
enable/start services, talk to ESP32, or touch POS/fiscalisation.
"""
import argparse
import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess

APP = Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
PANEL = APP / 'Panel.py'
BACKEND = APP / 'Panel_backend_merged.py'
FISCAL = APP / 'Fiscalisation.py'
STATE = APP / 'bp_sent.txt'
MARKER = APP / '.tropicarium_kivy_label_padding_v7_4'
OLD = 'padding: [0, 0, 0, dp(70)]'
NEW = 'padding: [0, 0]'
TARGET_IDS = {'instructions_body', 'terms_body'}

def stop(message):
    raise SystemExit('STOP: ' + message)

def require(condition, message):
    if not condition: stop(message)

def literal(source, name):
    hits = [n for n in ast.parse(source).body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name) and t.id == name]
    require(len(hits) == 1, f'Expected one {name} assignment')
    return ast.literal_eval(hits[0].value)

def indent(line):
    return len(line) - len(line.lstrip(' '))

def identify_owner(lines, i):
    """Locate enclosing KV widget from indentation, not adjacency to widget id."""
    pad_indent = indent(lines[i])
    require(pad_indent > 0, f'Padding at line {i+1} is not in an indented widget')
    for j in range(i - 1, -1, -1):
        content = lines[j].strip()
        if not content or content.startswith('#'):
            continue
        if indent(lines[j]) >= pad_indent:
            continue
        # The nearest less-indented statement must be the owning Kivy widget.
        require(content.endswith(':'), f'Line {i+1}: enclosing line {j+1} is not a KV widget: {content[:90]}')
        require(content in ('Label:', 'TitleLabel:'),
                f'Line {i+1}: owner is {content!r}, not a known Label')
        ids = [
            line.strip()[3:].strip()
            for line in lines[j + 1:i]
            if indent(line) == pad_indent and line.strip().startswith('id:')
        ]
        require(len(ids) == 1 and ids[0] in TARGET_IDS,
                f'Line {i+1}: owner {content} has unexpected ID(s): {ids}. No change made.')
        return ids[0], j+1
    stop(f'No owning KV widget found for padding line {i+1}')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    require(args.check != args.apply, 'Specify exactly one of --check or --apply')
    require(os.geteuid() != 0, 'Run as pi, not sudo')
    require(APP.is_dir() and not APP.is_symlink(), 'Tropicarium app directory missing')
    for p in (PANEL, BACKEND, FISCAL, STATE):
        require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(APP.resolve()),
                f'Missing or unsafe file: {p}')
    require((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 marker missing')
    require(not MARKER.exists(), 'V7.4 already applied; do not repeat')
    for p in (APP/'.tropicarium_kivy_label_padding_v7',
              APP/'.tropicarium_kivy_label_padding_v7_1',
              APP/'.tropicarium_kivy_label_padding_v7_2',
              APP/'.tropicarium_kivy_label_padding_v7_3'):
        require(not p.exists(), 'An earlier padding fix has already been applied: '+p.name)
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        status = subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        require(status.stdout.strip() not in ('active','activating','reloading'),
                unit + ' is running; stop the kiosk before modification')
    ps = subprocess.run(['ps','-eo','args='], capture_output=True,text=True,timeout=10,check=True)
    require(not any(
        'bouquetmat_launcher.py' in line or 'Panel_backend_merged.py' in line
        for line in ps.stdout.splitlines()
    ), 'Kiosk appears to be manually running; stop it first')

    source = PANEL.read_text(encoding='utf-8')
    backend = BACKEND.read_text(encoding='utf-8')
    fiscal = FISCAL.read_text(encoding='utf-8')
    state = set(STATE.read_text(encoding='utf-8').splitlines())
    require(literal(source,'PANEL_TYPE')=='F', 'Main module type is not F')
    layout=literal(source,'PANEL_TYPE_CONFIGS')
    require((layout['E']['visible_items'],layout['E']['left_count'],layout['E']['right_count'])==(9,5,4), 'E layout changed')
    require((layout['F']['visible_items'],layout['F']['left_count'],layout['F']['right_count'])==(10,5,5), 'F layout changed')
    require(literal(source,'PAYMENT_ENABLED') is False, 'POS enabled: abort')
    require(literal(backend,'RECEIPT_PRINTER_ENABLED') is False,'Receipt printer enabled: abort')
    require({'bp_sent=0','allowed=0'} <= state, 'BP/FURS gates are not disabled')
    require('Tropicarium fiscalisation disabled' in fiscal, 'V6 fiscal fail-closed guard missing')

    lines=source.splitlines(keepends=True)
    offenders=[i for i,line in enumerate(lines) if line.strip()==OLD]
    print('Exact offending padding expressions:',len(offenders))
    require(len(offenders) in (1,2), 'Unexpected count; inspect source before modifying')
    owners=[]
    for i in offenders:
        ident, widget_line=identify_owner(lines,i)
        owners.append(ident)
        print(f'PASS: line {i+1} belongs to {ident} (widget at line {widget_line})')
    require(len(set(owners))==len(owners), 'Multiple offending paddings in one widget')
    revised_lines=lines[:]
    for i in offenders:
        revised_lines[i]=lines[i].replace(OLD,NEW,1)
    revised=''.join(revised_lines)
    require(revised!=source,'No change proposed')
    compile(revised,str(PANEL),'exec')
    require(sum(line.strip()==OLD for line in revised_lines)==0,'Offending padding remains')
    print('PASS: Only confirmed Kivy Label padding changed; BoxLayout unaffected')
    print('PASS: Main F, side E, payment/fiscalization guards and backend preserved')
    print('PASS: Python source compiles')
    if args.check:
        print('DRY RUN ONLY: no file changed')
        return
    backup=APP/('Panel_before_Tropicarium_Kivy_V7_4_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    require(not backup.exists(),'Timestamped backup exists')
    shutil.copy2(PANEL,backup)
    temp=PANEL.with_name('Panel.py.tropicarium_v7_4_tmp')
    try:
        with temp.open('x',encoding='utf-8') as fp:
            fp.write(revised)
        os.chmod(temp,PANEL.stat().st_mode & 0o777)
        os.replace(temp,PANEL)
        MARKER.write_text('Kivy 2.1 Label.padding compatibility fix (V7.4)\n',encoding='utf-8')
    finally:
        if temp.exists(): temp.unlink()
    print('APPLIED: installed Tropicarium Panel.py only. Backup:', backup)
    print('NO SERVICES STARTED. ORHIDEJA UNCHANGED.')

if __name__ == '__main__':
    main()
