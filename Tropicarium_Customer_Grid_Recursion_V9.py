#!/usr/bin/env python3
"""Tropicarium V9 - repair duplicated R3 wrapper capture variables.

Two successive patches used the same global variable names:
  _PRE_R3_DISPLAY_FIX_REFRESH
  _PRE_R3_DISPLAY_FIX_DEFS

When the second wrappers were installed, their global lookup replaced the
captured first method, causing recursion in the first wrapper. Give the
second capture variables unique names, and update ONLY the references inside
the second wrapper definitions. This preserves all older A/B/C/D/R1-R3
behavior and enables the normal customer 5+5 F / side 5+4 E rendering.

--check performs no modifications; --apply backs up installed backend.
No services, POS, fiscalization, locks or credentials changed.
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
BACK = APP / 'Panel_backend_merged.py'
PANEL = APP / 'Panel.py'
FISC = APP / 'Fiscalisation.py'
STATE = APP / 'bp_sent.txt'
MARK = APP / '.tropicarium_v9_customer_grid_recursion'

FIXES = (
    ('_PRE_R3_DISPLAY_FIX_REFRESH', '_wa_r3_selection_refresh_final',
     'refresh_selection_grid'),
    ('_PRE_R3_DISPLAY_FIX_DEFS', '_wa_r3_revolver_definitions_10_first',
     'revolver_definitions'),
)

def fail(reason):
    raise SystemExit('STOP: ' + reason)

def require(ok, reason):
    if not ok: fail(reason)

def assignment(tree, name):
    return [
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
    ]

def constant(src, name):
    nodes=assignment(ast.parse(src), name)
    require(len(nodes)==1, 'Expected exactly one top-level '+name)
    return ast.literal_eval(nodes[0].value)

def modify_duplicate_capture(source):
    tree=ast.parse(source)
    lines=source.splitlines(keepends=True)
    edits={}
    for old_name, wrapper_name, member in FIXES:
        captured=assignment(tree, old_name)
        wrappers=[n for n in tree.body if isinstance(n,ast.FunctionDef)
                  and n.name == wrapper_name]
        require(len(captured)==2,
                f'{old_name}: expected exactly two saved method assignments, got {len(captured)}')
        require(len(wrappers)==2,
                f'{wrapper_name}: expected exactly two wrapper definitions, got {len(wrappers)}')
        first, second=wrappers
        old_capture, new_capture=captured
        require(old_capture.lineno < first.lineno < first.end_lineno <
                new_capture.lineno < second.lineno,
                f'{old_name}: unexpected capture/function order')
        # Both captured values must be class methods, never a dynamic expression.
        for saved in captured:
            v=saved.value
            require(isinstance(v, ast.Attribute) and v.attr == member
                    and isinstance(v.value, ast.Name)
                    and v.value.id == 'PanelBackendReservationApp',
                    f'{old_name}: unexpected captured expression at line {saved.lineno}')
        # A first wrapper must have been bound to the class before second capture.
        binding=[
            n for n in tree.body if isinstance(n,ast.Assign)
            and first.end_lineno < n.lineno < new_capture.lineno
            and any(isinstance(t,ast.Attribute)
                    and t.attr == member
                    and isinstance(t.value,ast.Name)
                    and t.value.id=='PanelBackendReservationApp'
                    for t in n.targets)
            and any(isinstance(v,ast.Name) and v.id==wrapper_name
                    for v in ast.walk(n.value))
        ]
        require(len(binding)==1,
                f'{old_name}: first wrapper not uniquely bound to class before second capture')
        for n in wrappers:
            reads=[x for x in ast.walk(n)
                   if isinstance(x,ast.Name) and isinstance(x.ctx,ast.Load)
                   and x.id==old_name]
            require(len(reads)==1,
                    f'{wrapper_name} at {n.lineno}: expected exactly one saved method use')
        new_name = old_name + '_TROPICARIUM_V9_SECOND'
        require(new_name not in source, 'V9 name already present: '+new_name)
        assignment_line=new_capture.lineno-1
        original=lines[assignment_line]
        require(original.strip()==old_name+' = (',
                f'{old_name}: unexpected second capture at line {assignment_line+1}')
        edits[assignment_line]=(original, original.replace(old_name,new_name,1))
        # Isolate only the second function body; never touch the earlier wrapper
        # or any separate later wrapper using the old name.
        body_start=second.lineno-1
        body_end=second.end_lineno
        target_lines=''.join(lines[body_start:body_end])
        updated_body,num=re.subn(r'\b'+re.escape(old_name)+r'\b',new_name,target_lines)
        require(num==1, f'{wrapper_name}: expected 1 captured reference, found {num}')
        original_body=target_lines.splitlines(keepends=True)
        changed_body=updated_body.splitlines(keepends=True)
        require(len(original_body)==len(changed_body),
                f'{wrapper_name}: patch unexpectedly changed line count')
        for offset,(before,after) in enumerate(zip(original_body,changed_body)):
            if before!=after:
                pos=body_start+offset
                require(pos not in edits,'Overlapping edits')
                edits[pos]=(before,after)
        print(f'PASS: {old_name}: corrected second capture at line {new_capture.lineno}')
        print(f'PASS: {wrapper_name}: second call uses {new_name}')
    result=lines[:]
    for index,(old,new) in edits.items():
        require(result[index]==old, 'Internal patch mismatch')
        result[index]=new
    revised=''.join(result)
    require(revised!=source,'No source changes proposed')
    compile(revised,str(BACK),'exec')
    check_tree=ast.parse(revised)
    for old_name, wrapper_name, member in FIXES:
        new_name=old_name+'_TROPICARIUM_V9_SECOND'
        require(len(assignment(check_tree,old_name))==1,old_name+' original capture not unique')
        require(len(assignment(check_tree,new_name))==1,new_name+' new capture not unique')
        wrappers=[n for n in check_tree.body if isinstance(n,ast.FunctionDef)
                  and n.name==wrapper_name]
        require(len(wrappers)==2,'Wrapper count changed')
        first_reads={x.id for x in ast.walk(wrappers[0]) if isinstance(x,ast.Name) and isinstance(x.ctx,ast.Load)}
        second_reads={x.id for x in ast.walk(wrappers[1]) if isinstance(x,ast.Name) and isinstance(x.ctx,ast.Load)}
        require(old_name in first_reads and new_name not in first_reads,'First wrapper broken')
        require(new_name in second_reads and old_name not in second_reads,'Second wrapper broken')
    return revised

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--apply',action='store_true')
    opts=parser.parse_args()
    require(opts.check!=opts.apply,'Use --check or --apply')
    require(os.geteuid()!=0,'Run as pi; not sudo')
    require(APP.is_dir() and not APP.is_symlink(),'Installed Tropicarium app missing')
    for f in (BACK,PANEL,FISC,STATE):
        require(f.is_file() and not f.is_symlink()
                and f.resolve().is_relative_to(APP.resolve()),
                f'Missing or unsafe file: {f}')
    require((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 marker missing')
    require((APP/'.tropicarium_v8_header_and_grid_diag').is_file(), 'Tropicarium V8 marker missing')
    require(not MARK.exists(),'V9 already applied')
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        status=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        require(status.stdout.strip() not in ('active','activating','reloading'),unit+' is active; stop it first')
    # Also refuse editing while a manually started kiosk process runs.
    ps=subprocess.run(['ps','-eo','pid=,args='],capture_output=True,text=True,timeout=10,check=True)
    require(not any(
        ('bouquetmat_launcher.py' in ln or 'Panel_backend_merged.py' in ln)
        for ln in ps.stdout.splitlines()),'Manual kiosk is still running; stop it first')

    source=BACK.read_text(encoding='utf-8')
    base=PANEL.read_text(encoding='utf-8')
    fis=FISC.read_text(encoding='utf-8')
    state=set(STATE.read_text(encoding='utf-8').splitlines())
    require(constant(base,'PANEL_TYPE')=='F','Main module not F')
    layout=constant(base,'PANEL_TYPE_CONFIGS')
    require((layout['F']['visible_items'],layout['F']['left_count'],layout['F']['right_count'])==(10,5,5),'F layout changed')
    require((layout['E']['visible_items'],layout['E']['left_count'],layout['E']['right_count'])==(9,5,4),'E layout changed')
    require(constant(base,'PAYMENT_ENABLED') is False,'POS enabled')
    require(constant(source,'RECEIPT_PRINTER_ENABLED') is False,'Receipt printer enabled')
    require(constant(source,'BACKEND_PANEL_ID_OVERRIDE')=='Tropicarium','Backend identity changed')
    require({'bp_sent=0','allowed=0'} <= state, 'Fiscal state not disabled')
    require('Tropicarium fiscalisation disabled' in fis,'Fiscalization hard guard missing')
    result=modify_duplicate_capture(source)
    print('PASS: Python source compiles, customer renderer chain no longer self-references')
    print('PASS: F=5+5, E=5+4, POS off, FURS off; relay/ESP source untouched')
    if opts.check:
        print('DRY RUN ONLY: no file changed')
        return
    backup=APP/('Panel_backend_before_Tropicarium_V9_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    require(not backup.exists(),'Timestamped backup exists')
    shutil.copy2(BACK,backup)
    tmp=BACK.with_name('Panel_backend_merged.py.v9_tmp')
    try:
        with tmp.open('x',encoding='utf-8') as fp:
            fp.write(result)
        os.chmod(tmp,BACK.stat().st_mode & 0o777)
        os.replace(tmp,BACK)
        MARK.write_text('V9: unique second R3 saved refresh and definitions callbacks\n',encoding='utf-8')
    finally:
        if tmp.exists(): tmp.unlink()
    print('APPLIED to installed Tropicarium backend only. BACKUP:',backup)
    print('No services started. Orhideja not changed.')

if __name__=='__main__':
    main()
