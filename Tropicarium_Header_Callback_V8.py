#!/usr/bin/env python3
"""Tropicarium V8: repair missing bound Kivy header callback + log selection traceback.

The first live GUI launch reached Kivy event loop but crashed because a
scheduled method _refresh_header_right_info_tulipan was missing on the app
class. The inherited header function exists under the generic name only.
Adds the missing alias to the same callable before the deferred __main__.
Also gives the caught selection refresh RecursionError a full traceback.

Use --check first, --apply second. NEVER starts a service or opens doors.
"""
import argparse, ast, os, shutil, subprocess
from pathlib import Path
from datetime import datetime, timezone

APP=Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
BACK=APP/'Panel_backend_merged.py'
PANEL=APP/'Panel.py'
FISC=APP/'Fiscalisation.py'
STATE=APP/'bp_sent.txt'
MARK=APP/'.tropicarium_v8_header_and_grid_diag'
ALIAS='PanelBackendReservationApp._refresh_header_right_info_tulipan = _refresh_header_right_info_tulipan'
MARKER='# TROPICARIUM V8 HEADER CALLBACK ALIAS / GRID TRACE'
HOOK='''\n# TROPICARIUM V8 HEADER CALLBACK ALIAS / GRID TRACE\n# Clock schedules the named bound method: both names must exist on the class.\nPanelBackendReservationApp._refresh_header_right_info_tulipan = _refresh_header_right_info_tulipan\n'''

def fail(msg): raise SystemExit('STOP: '+msg)
def need(x,msg):
    if not x: fail(msg)
def get_constant(src,name):
    hits=[n for n in ast.parse(src).body if isinstance(n,ast.Assign)
          for t in n.targets if isinstance(t,ast.Name) and t.id==name]
    need(len(hits)==1,'Expected single top-level '+name)
    return ast.literal_eval(hits[0].value)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--check',action='store_true')
    p.add_argument('--apply',action='store_true')
    opts=p.parse_args()
    need(opts.check!=opts.apply,'Use exactly one of --check or --apply')
    need(os.geteuid()!=0,'Run as pi, not sudo')
    need(APP.is_dir() and not APP.is_symlink(),'Installed Tropicarium directory missing')
    for f in (BACK,PANEL,FISC,STATE):
        need(f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(APP.resolve()),'Missing or unsafe file: '+str(f))
    need((APP/'.tropicarium_v6_source_patched').is_file(), 'Tropicarium V6 marker missing')
    need((APP/'.tropicarium_kivy_label_padding_v7_4').is_file(), 'Successful V7.4 marker missing')
    need(not MARK.exists(),'V8 already installed')
    for unit in ('bouquetmat.service','bouquetmat-ads.service','inverter-udp-bridge.service'):
        status=subprocess.run(['systemctl','--user','is-active',unit],capture_output=True,text=True,timeout=10)
        need(status.stdout.strip() not in ('active','activating','reloading'),unit+' running; stop before modifying')
    src=BACK.read_text(encoding='utf-8')
    base=PANEL.read_text(encoding='utf-8')
    fiscal=FISC.read_text(encoding='utf-8')
    need(get_constant(base,'PANEL_TYPE')=='F','Main module not F')
    layout=get_constant(base,'PANEL_TYPE_CONFIGS')
    need((layout['F']['visible_items'],layout['F']['left_count'],layout['F']['right_count'])==(10,5,5),'F layout changed')
    need((layout['E']['visible_items'],layout['E']['left_count'],layout['E']['right_count'])==(9,5,4),'E layout changed')
    need(get_constant(base,'PAYMENT_ENABLED') is False,'POS enabled')
    need(get_constant(src,'RECEIPT_PRINTER_ENABLED') is False,'Printer enabled')
    need(get_constant(src,'BACKEND_PANEL_ID_OVERRIDE')=='Tropicarium','Backend identity not Tropicarium')
    need({'bp_sent=0','allowed=0'} <= set(STATE.read_text(encoding='utf-8').splitlines()),'Fiscal state enabled')
    need('Tropicarium fiscalisation disabled' in fiscal,'Fiscal hard stop absent')
    need(MARKER not in src and ALIAS not in src,'Alias/marker already present')
    tree=ast.parse(src)
    function=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_refresh_header_right_info_tulipan']
    need(len(function)==1,'Expected a unique _refresh_header_right_info_tulipan function')
    assignments=[n for n in tree.body if isinstance(n,ast.Assign) and
                 any(isinstance(t,ast.Attribute) and t.attr=='_refresh_header_right_info' for t in n.targets)]
    need(len(assignments)>=1,'Expected existing generic header callback assignment')
    mains=[]
    for n in tree.body:
        if not isinstance(n,ast.If) or not isinstance(n.test,ast.Compare): continue
        try:
            if (isinstance(n.test.left,ast.Name) and n.test.left.id=='__name__'
                and len(n.test.ops)==1 and isinstance(n.test.ops[0],ast.Eq)
                and len(n.test.comparators)==1 and ast.literal_eval(n.test.comparators[0])=='__main__'):
                mains.append(n)
        except (ValueError,TypeError,SyntaxError): continue
    need(len(mains)==1,'Expected one deferred __main__ block')
    main=mains[0]
    need(main.end_lineno==len(src.splitlines()),'Main block must be last')
    need(main.lineno>function[0].end_lineno,'Header function is not defined before __main__')
    lines=src.splitlines(keepends=True)
    lines.insert(main.lineno-1,HOOK+'\n')
    updated=''.join(lines)
    original='''    except Exception as exc:\n        print(\n            "[GRID SAFETY] selection refresh failed:",\n            repr(exc),\n        )'''
    replacement='''    except Exception as exc:\n        print(\n            "[GRID SAFETY] selection refresh failed:",\n            repr(exc),\n        )\n        # Tropicarium V8 diagnostic: traceback identifies the recursive wrapper.\n        import traceback as _tropicarium_grid_traceback\n        _tropicarium_grid_traceback.print_exc(limit=35)'''
    count=updated.count(original)
    if count==1:
        updated=updated.replace(original,replacement,1)
        print('PASS: grid RecursionError traceback logging enabled')
    else:
        print('INFO: exact grid-safety exception block not found: leaving it unchanged')
    compile(updated,str(BACK),'exec')
    after=ast.parse(updated)
    need(isinstance(after.body[-1],ast.If),'Deferred main is no longer last')
    need(updated.count(ALIAS)==1,'Alias not installed exactly once')
    print('PASS: missing Kivy scheduled callback alias present before app startup')
    print('PASS: main F / side E / POS & fiscal guards unchanged')
    print('PASS: syntax compiles')
    if opts.check:
        print('DRY RUN ONLY: no file changed')
        return
    backup=APP/('Panel_backend_before_Tropicarium_V8_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.py')
    need(not backup.exists(),'Backup name collision')
    shutil.copy2(BACK,backup)
    temp=BACK.with_name('Panel_backend_merged.py.v8_tmp')
    try:
        with temp.open('x',encoding='utf-8') as f: f.write(updated)
        os.chmod(temp,BACK.stat().st_mode & 0o777)
        os.replace(temp,BACK)
        MARK.write_text('V8 header alias; optional grid traceback\n',encoding='utf-8')
    finally:
        if temp.exists(): temp.unlink()
    print('APPLIED to installed Tropicarium backend. BACKUP:',backup)
    print('No services started and no controller/relay commands issued')

if __name__=='__main__':
    main()
