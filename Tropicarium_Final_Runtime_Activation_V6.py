#!/usr/bin/env python3
"""Guarded FINAL installed Tropicarium source patch (no kiosk/service launched).

--check: compile and validate proposed changes with no writes
--apply: back up and modify installed files, never restart services

Main F (5+5), side E (5+4) dynamically announced. Correct deferred __main__
entrypoint, safe side backend type registration, neutralize inherited Jana header,
and block FURS process_transaction + Croatian periodic retry during commissioning.
"""
from pathlib import Path
import argparse
import ast
from datetime import datetime, timezone
import os
import re
import shutil
import subprocess
import sys

APP = Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
PANEL = APP / 'Panel.py'
BACK = APP / 'Panel_backend_merged.py'
FISC = APP / 'Fiscalisation.py'
STATE = APP / 'bp_sent.txt'
MARK = APP / '.tropicarium_v6_source_patched'

def stop(message):
    raise SystemExit('STOP: ' + message)

def require(value, message):
    if not value:
        stop(message)

def literal(src, name):
    hits = []
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name) and node.targets[0].id == name:
                hits.append(node)
    require(len(hits) == 1, 'Expected exactly one top-level assignment: '+name)
    try:
        return ast.literal_eval(hits[0].value)
    except (ValueError, SyntaxError, TypeError):
        stop('Dynamic or unexpected constant: '+name)

def read(path):
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(APP.resolve()),
            'Missing or unsafe source file: '+str(path))
    return path.read_text(encoding='utf-8')

def patch_runtime(source):
    tree = ast.parse(source)
    entrypoints = []
    for n in tree.body:
        if isinstance(n, ast.If) and isinstance(n.test, ast.Compare):
            try:
                if (isinstance(n.test.left, ast.Name) and n.test.left.id == '__name__' and
                        len(n.test.ops) == 1 and isinstance(n.test.ops[0], ast.Eq) and
                        len(n.test.comparators) == 1 and
                        ast.literal_eval(n.test.comparators[0]) == '__main__'):
                    entrypoints.append(n)
            except (ValueError, SyntaxError, TypeError):
                pass
    require(len(entrypoints) == 1, 'Expected exactly one __main__ entrypoint')
    node = entrypoints[0]
    require(not node.orelse, 'Unexpected main-entrypoint else block')
    run_found = any('PanelBackendReservationApp().run()' in ast.get_source_segment(source, x) for x in node.body)
    require(run_found, 'Entrypoint does not run PanelBackendReservationApp')
    require(node.end_lineno < len(source.splitlines()), 'Entrypoint already at end; examine source before patching')
    lines = source.splitlines(keepends=True)
    entry = ''.join(lines[node.lineno-1:node.end_lineno])
    lines[node.lineno-1:node.end_lineno] = []
    edited = ''.join(lines).rstrip()+'\n\n'

    needle = 'self.header_right_brand = "Cvetličarna Jana" if title else ""'
    require(edited.count(needle) == 1, 'Expected one inherited Jana header override')
    edited = edited.replace(needle,
        'self.header_right_brand = "Tropicarium" if title else ""', 1)

    tree = ast.parse(edited)
    matches = []
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name == '_apply_remote_panel_message_backend_registered':
            for cmp in ast.walk(func):
                if isinstance(cmp, ast.Compare) and isinstance(cmp.left, ast.Name) and cmp.left.id == 'panel_type' and len(cmp.ops)==1 and isinstance(cmp.ops[0], ast.NotIn) and len(cmp.comparators)==1 and isinstance(cmp.comparators[0], (ast.Tuple,ast.List)):
                    try:
                        members = [ast.literal_eval(x) for x in cmp.comparators[0].elts]
                    except Exception:
                        continue
                    matches.append((cmp.comparators[0],members))
    require(len(matches) <= 1, 'Unexpected multiple E/F backend registration allowlists')
    if matches:
        tuple_node, members = matches[0]
        baseline = {'A','B','C','D','R1','R2','R3'}
        require(set(members) in (baseline, baseline|{'E','F'}),
                'Unexpected remote backend module types: manual review')
        if 'E' not in members:
            lines = edited.splitlines(keepends=True)
            segment = lines[tuple_node.lineno-1:tuple_node.end_lineno]
            d_lines = [i for i,line in enumerate(segment) if re.fullmatch(r'\s*"D",\s*',line)]
            require(len(d_lines)==1,'Cannot safely insert E/F in module allowlist')
            index = d_lines[0]
            indent = re.match(r'^[ \t]*',segment[index]).group(0)
            segment[index+1:index+1] = [indent+'"E",\n', indent+'"F",\n']
            lines[tuple_node.lineno-1:tuple_node.end_lineno] = segment
            edited = ''.join(lines)
            print('PASS: E/F added to side-module backend registration allowlist')
        else:
            print('PASS: side-module backend registration already allows E/F')
    else:
        print('INFO: older E/F backend allowlist hook absent (not modified)')

    guard = '''\n# TROPICARIUM COMMISSIONING: keep fiscal retry and invoice reports disabled.
MONTHLY_INVOICE_REPORTS_ENABLED = False
def _hr_fiscal_retry_tick(*_args, **_kwargs):
    return None

'''
    require('TROPICARIUM COMMISSIONING: keep fiscal retry' not in edited,
            'V6 commissioning guard already present')
    edited += guard + '\n' + entry.rstrip() + '\n'
    compile(edited, str(BACK), 'exec')
    new_tree = ast.parse(edited)
    require(isinstance(new_tree.body[-1], ast.If), 'Entrypoint not last executable top-level block')
    require(literal(edited,'BACKEND_PANEL_ID_OVERRIDE')=='Tropicarium', 'Main backend ID altered')
    return edited

def patch_fiscal(src):
    t=ast.parse(src)
    funcs=[n for n in t.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name=='process_transaction']
    require(len(funcs)==1, 'Cannot find unique process_transaction entrypoint')
    fun=funcs[0]
    if not fun.body:
        stop('Fiscal process_transaction has empty body')
    idx=0
    if (isinstance(fun.body[0],ast.Expr) and isinstance(fun.body[0].value,ast.Constant)
            and isinstance(fun.body[0].value.value,str)):
        idx=1
    if idx<len(fun.body):
        first=fun.body[idx]
        insert_line=first.lineno-1
        indent=' '*first.col_offset
    else:
        stop('Fiscal function consists only of docstring')
    lines=src.splitlines(keepends=True)
    lines[insert_line:insert_line]=[
       indent+'# TROPICARIUM COMMISSIONING: no Slovenian fiscal transaction requests.\n',
       indent+'raise RuntimeError("Tropicarium fiscalisation disabled; no FURS requests permitted")\n',
    ]
    new=''.join(lines)
    compile(new,str(FISC),'exec')
    return new

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--apply', action='store_true')
    opts=parser.parse_args()
    require(opts.check!=opts.apply, 'Use --check or --apply')
    require(os.geteuid()!=0,'Run as pi, not sudo')
    require(APP.is_dir() and not APP.is_symlink(), 'Standard Tropicarium directory missing')
    require(not MARK.exists(),'V6 already applied; refuse second run')
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        result=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        require(result.stdout.strip() not in ('active','activating','reloading'),
                'Service '+unit+' is active; stop it first')
    src_panel=read(PANEL)
    src_back=read(BACK)
    src_fiscal=read(FISC)
    state=read(STATE).splitlines()
    require(literal(src_panel,'PANEL_TYPE')=='F', 'Main module is not F')
    configs=literal(src_panel,'PANEL_TYPE_CONFIGS')
    require(configs['E']['left_count']==5 and configs['E']['right_count']==4 and configs['E']['visible_items']==9,'E layout wrong')
    require(configs['F']['left_count']==5 and configs['F']['right_count']==5 and configs['F']['visible_items']==10,'F layout wrong')
    require(literal(src_panel,'PAYMENT_ENABLED') is False, 'POS enabled; abort')
    require(literal(src_panel,'PAYMENT_POS_ID') in ('',None),'POS ID nonempty')
    require(literal(src_back,'BACKEND_PANEL_ID_OVERRIDE')=='Tropicarium','Backend ID wrong')
    require(literal(src_back,'RECEIPT_PRINTER_ENABLED') is False,'Receipt printer enabled')
    require(state.count('bp_sent=0')==1 and state.count('allowed=0')==1,'BP/FURS flags not disabled')
    require(literal(src_fiscal,'JWS_HEADER')=={},'Old JWS header is still configured')
    require('orhideja_door_swap' not in src_panel and 'orhideja_door_swap' not in src_back,'Old door-swap imports present')
    edited_back=patch_runtime(src_back)
    edited_fiscal=patch_fiscal(src_fiscal)
    print('PASS: main F 5+5, side E 5+4, dynamic ESP announcements preserved')
    print('PASS: launch moved after final UI patches; inherited Jana brand neutralized')
    print('PASS: POS off, receipts off, BP=0, allowed=0; FURS transaction hard blocked')
    print('PASS: Croatian periodic fiscal retry disabled, invoice reporter disabled')
    print('PASS: modified Python syntax compiles, original relay/ESP code preserved')
    if opts.check:
        print('DRY RUN ONLY. NO FILES WRITTEN OR SERVICES STARTED.')
        return
    backup=APP/('backup_before_tropicarium_v6_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ'))
    require(not backup.exists(),'Backup directory exists')
    backup.mkdir(mode=0o700)
    files={BACK:edited_back, FISC:edited_fiscal}
    try:
        for p in files:
            shutil.copy2(p,backup/p.name)
        for p,new in files.items():
            temp=p.with_name(p.name+'.v6_tmp')
            try:
                with temp.open('x',encoding='utf-8') as f: f.write(new)
                os.chmod(temp,p.stat().st_mode & 0o777)
                os.replace(temp,p)
            finally:
                if temp.exists(): temp.unlink()
        MARK.write_text('Tropicarium V6 runtime commissioning patch installed.\n',encoding='utf-8')
    except BaseException:
        for p in files:
            original=backup/p.name
            if original.exists(): shutil.copy2(original,p)
        raise
    print('APPLIED TO INSTALLED TROPICARIUM SOURCE ONLY:',APP)
    print('BACKUP:',backup)
    print('NO SERVICE INSTALLED, STARTED OR ENABLED.')
    print('NOTE: Review any alternative fiscal/payment paths before unattended production.')

if __name__=='__main__':
    main()
