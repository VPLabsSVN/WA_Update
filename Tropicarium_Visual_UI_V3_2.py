#!/usr/bin/env python3
"""Tropicarium Visual UI V3.2 — reversible, source-locked kiosk patch.

Only modifies the three UI files identified by the production preflight.
Does not read or write invoice databases, fiscal state, payment modules or
backend protocol. No kiosk application import during --check.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

ROOT=Path('/home/wa_stopshop_mb/WA/Main_program/Fis')
SERVICE='tropicarium-kiosk.service'
BACKUP_NAME='visual-ui-v3-2'
HASHES={
    'Panel.py':'939158905710c7bb6d26ff71e9ac17e96802728a7fc7a677ec5e29de402da3e6',
    'Panel_backend_merged.py':'7bd9b11df5c5f6a76458eb8345fa964f7097d8dcf8a58f6eb836cb5e38f7f383',
    'wa_b2b_checkout_ui.py':'ac4e0a26580b87643ec4ac74824c73ac7198e3326c51c908ffe51f02cc7c31b6',
}
LABELS={
    'Kupi izdelek':'Cenik','Buy Item':'Price List',
    'Artikel kaufen':'Preisliste','Kupi proizvod':'Cjenik',
}
DARK='0.07, 0.07, 0.07, 1.0'
OLD_PRICE='0.50, 0.45, 0.39, 1.0'

def need(condition,message):
    if not condition:
        raise RuntimeError(message)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def line_edit(lines,n,old,new):
    need(len(lines)>=n and lines[n-1].count(old)==1,
         f'Source anchor mismatch on line {n}: {old!r}')
    lines[n-1]=lines[n-1].replace(old,new,1)

def panel_patch(source):
    lines=source.splitlines(keepends=True)
    # Update the home-screen menu and its user instructions together.
    for n,old in [(474,'Kupi izdelek'),(475,'Buy Item'),
                  (476,'Artikel kaufen'),(477,'Kupi proizvod')]:
        line_edit(lines,n,old,LABELS[old])
    for old in ('Buy Item','Kupi izdelek','Artikel kaufen'):
        line_edit(lines,505,old,LABELS[old])
    line_edit(lines,669,'Kupi proizvod',LABELS['Kupi proizvod'])
    line_edit(lines,2317,'Buy Item',LABELS['Buy Item'])
    # 26sp -> 42sp (+61.5%): default and the customer card overrides.
    # Leave explicit admin card sizing (line 7707) unchanged.
    for n in (1141,7547,7619,7676):
        line_edit(lines,n,'26sp','42sp')
    # The default and common theme override set the white badge text.
    for n in (1146,7350):
        line_edit(lines,n,OLD_PRICE,DARK)
    return ''.join(lines)

def backend_patch(source):
    lines=source.splitlines(keepends=True)
    for n in (4879,4928,6369):
        line_edit(lines,n,'price_font_size="26sp"','price_font_size="42sp"')
    # Keep bare-price green (line 5384) for the dark, badge-less layout.
    # Reserved and restored normal badge colors must agree with base.
    for n in (4769,5643):
        line_edit(lines,n,OLD_PRICE,DARK)
    return ''.join(lines)

B2B_HUNKS=[(1,
  2,
  ['"""WA B2B checkout UI V3, native Tropicarium shell and compact keyboards.\n'],
  ['"""WA B2B checkout UI V3.2, native Tropicarium navigation and larger choices.\n']),
 (101,
  102,
  ["'si':('Nakup na podjetje','Želite račun na podjetje?','NE - običajen nakup','DA - nakup na podjetje',\n"],
  ["'si':('Nakup na podjetje','Ali želite opraviti nakup na podjetje?','NE\\nObičajen nakup','DA\\nNakup na "
   "podjetje',\n"]),
 (108,
  109,
  ["'en':('Business purchase','Do you need a business invoice?','NO - private purchase','YES - business "
   "purchase',\n"],
  ["'en':('Business purchase','Would you like to make a business purchase?','NO\\nPrivate "
   "purchase','YES\\nBusiness purchase',\n"]),
 (115,
  116,
  ["'hr':('Kupnja na tvrtku','Želite li račun na tvrtku?','NE - obična kupnja','DA - kupnja na tvrtku',\n"],
  ["'hr':('Kupnja na tvrtku','Želite li obaviti kupnju na tvrtku?','NE\\nObična kupnja','DA\\nKupnja na "
   "tvrtku',\n"]),
 (122,
  123,
  ["'de':('Firmenkauf','Benötigen Sie eine Firmenrechnung?','NEIN - Privatkauf','JA - Firmenkauf',\n"],
  ["'de':('Firmenkauf','Möchten Sie auf Ihre Firma einkaufen?','NEIN\\nPrivatkauf','JA\\nFirmenkauf',\n"]),
 (245,
  247,
  ['        def button(self,text,fn,primary=False,height=None,key_style=False):\n',
   '            w=Button(text=str(text),font_size=sp(22 if key_style else 21),\n'],
  ['        def button(self,text,fn,primary=False,height=None,key_style=False,font_size=None):\n',
   '            w=Button(text=str(text),font_size=sp(font_size if font_size is not None else (22 if key_style '
   'else 21)),\n']),
 (339,
  341,
  ['                reserve=dp(305 if tax else 365)\n',
   '                host.height=max(dp(150),min(dp(target),available-reserve))\n'],
  ['                # Reserve the actual fixed-height widgets and spacing,\n',
   '                # including the original kiosk navigation row.\n',
   '                fixed=sum(w.height for w in self.body.children\n',
   '                          if w is not host and w.size_hint_y is None)\n',
   '                count=len(self.body.children)+(0 if host.parent is self.body else 1)\n',
   '                reserve=fixed+max(0,count-1)*self.body.spacing\n',
   '                host.height=max(dp(80),min(dp(target),available-reserve))\n']),
 (459,
  459,
  [],
  ['        def go_back(self):\n',
   '            if self.closed:return\n',
   '            phase=self.session.phase\n',
   "            if phase=='choice':\n",
   '                self.cancel()\n',
   "            elif phase=='tax':\n",
   '                if self.matches:\n',
   '                    self.edit_tax()\n',
   '                else:\n',
   '                    self.session.reset()\n',
   '                    self.matches=[]\n',
   "                    self.message=''\n",
   '                    self.no_email=False\n',
   '                    self.render()\n',
   "            elif phase=='company':\n",
   '                self.edit_tax()\n',
   "            elif phase=='email':\n",
   '                self.back_company()\n',
   "            elif phase=='review':\n",
   '                self.edit_email()\n',
   '        def go_home(self):\n',
   '            if self.closed:return\n',
   '            # Close and invalidate the checkout token BEFORE navigating.\n',
   '            self.cancel()\n',
   '            if kiosk_app is not None and not preview:\n',
   '                kiosk_app.goto_menu()\n',
   '        def navigation(self):\n',
   "            home={'si':'Domov','en':'Home','de':'Startseite','hr':'Početna'}[self.lang]\n",
   '            height=dp(90)\n',
   '            spacing=dp(16)\n',
   '            refs=None\n',
   '            if kiosk_app is not None and not preview:\n',
   "                # Match the actual customer item screen's native 90dp\n",
   '                # button row, not the taller reservation container.\n',
   '                for back_id,home_id in (\n',
   "                        ('item_back_btn','item_home_btn'),\n",
   "                        ('check_price_back_btn','check_price_home_btn'),\n",
   "                        ('reservation_back_btn','reservation_home_btn')):\n",
   '                    for screen in kiosk_app.root.screens:\n',
   '                        a=screen.ids.get(back_id)\n',
   '                        b=screen.ids.get(home_id)\n',
   '                        if a is not None and b is not None and a.parent == b.parent:\n',
   '                            refs=(a,b)\n',
   '                            height=a.height if a.height>0 else dp(90)\n',
   '                            spacing=a.parent.spacing\n',
   '                            break\n',
   '                    if refs is not None:\n',
   '                        break\n',
   '            line=BoxLayout(size_hint_y=None,height=height,spacing=spacing)\n',
   '            for i,(caption,icon,fn) in enumerate((\n',
   "                    (self.tr('back'),'ICON_BACK',self.go_back),\n",
   "                    (home,'ICON_HOME',self.go_home))):\n",
   '                w=None\n',
   '                if kiosk_app is not None and not preview:\n',
   '                    try:\n',
   '                        cls=Factory.NavIconButton\n',
   '                        icon_path=refs[i].icon if refs is not None else getattr(kiosk_app,icon)\n',
   '                        w=cls(text=caption,icon=icon_path)\n',
   '                        w.size_hint_x=1\n',
   '                    except Exception:\n',
   "                        print('[WA B2B UI] Native navigation button unavailable')\n",
   '                if w is None:\n',
   '                    w=self.button(caption,fn)\n',
   '                else:\n',
   '                    def invoke(*_,button=w,action=fn):\n',
   '                        if not self.closed and button.parent is line and button.get_root_window() is not '
   'None:\n',
   '                            self.touch_timer()\n',
   '                            action()\n',
   '                    w.bind(on_release=invoke)\n',
   '                line.add_widget(w)\n',
   '            self.body.add_widget(line)\n',
   '        def choice(self):\n',
   '            # Two large actions, centered within the actually available area.\n',
   '            # Preserve the existing NO / YES ordering and callbacks.\n',
   "            self.body.add_widget(self.label(self.tr('question'),38,112))\n",
   "            host=AnchorLayout(anchor_x='center',anchor_y='center')\n",
   "            stack=BoxLayout(orientation='vertical',size_hint=(1,None),spacing=dp(18))\n",
   "            no=self.button(self.tr('private'),lambda:self.complete(True),font_size=34)\n",
   "            yes=self.button(self.tr('business'),self.start_business,True,font_size=34)\n",
   '            stack.add_widget(no)\n',
   '            stack.add_widget(yes)\n',
   '            def layout(*_):\n',
   '                stack.height=max(1,min(dp(338),host.height))\n',
   '                # Normal-size kiosk uses 160dp per choice; the stack\n',
   '                # can shrink on shorter viewports without covering navigation.\n',
   '                font=34 if stack.height>=dp(260) else 28\n',
   '                no.font_size=sp(font)\n',
   '                yes.font_size=sp(font)\n',
   '            host.bind(height=layout)\n',
   '            layout()\n',
   '            host.add_widget(stack)\n',
   '            self.body.add_widget(host)\n']),
 (472,
  477,
  ["                self.title('question')\n",
   '                self.body.add_widget(Widget())\n',
   '                '
   "self.body.add_widget(self.button(self.tr('private'),lambda:self.complete(True),height=100))\n",
   "                self.body.add_widget(self.button(self.tr('business'),self.start_business,True,100))\n",
   '                self.body.add_widget(Widget())\n'],
  ['                self.choice()\n']),
 (538,
  539,
  ['                '
   "self.row((self.tr('back'),self.back_company,False),(self.tr('skip'),lambda:self.review(True),False),\n"],
  ["                self.row((self.tr('skip'),lambda:self.review(True),False),\n"]),
 (547,
  548,
  ["            self.row((self.tr('cancel'),self.cancel,False),height=48)\n"],
  ['            self.navigation()\n',
   "            binding=getattr(self,'_keyboard_height_binding',None)\n",
   '            if binding is not None:\n',
   '                binding()\n'])]

def b2b_patch(source):
    lines=source.splitlines(keepends=True)
    for start,end,old,new in reversed(B2B_HUNKS):
        need(lines[start:end]==old,'B2B V3 anchor mismatch')
        lines[start:end]=new
    return ''.join(lines)

def atomic(path,data,mode):
    fd,name=tempfile.mkstemp(prefix='.visual-ui-v3-2-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def read_source(root,name):
    p=root/name
    need(p.is_file() and not p.is_symlink() and p.resolve().parent==root,
         'Unsafe or missing UI path: '+name)
    return p.read_bytes()

def backup_dir(root):
    # Store backup outside kiosk root, restrict to owner. Root identity in
    # manifest prevents accidental cross-machine restoring.
    return Path.home()/'.local/share/tropicarium-private'/BACKUP_NAME

def prepare(root):
    need(root.is_dir(),'Kiosk root does not exist')
    result={}
    for name,fn in [('Panel.py',panel_patch),
                    ('Panel_backend_merged.py',backend_patch),
                    ('wa_b2b_checkout_ui.py',b2b_patch)]:
        old=read_source(root,name)
        need(sha(old)==HASHES[name], 'Source fingerprint changed: '+name+
             '\nRefusing to overwrite potentially newer fixes.')
        revised=fn(old.decode('utf-8')).encode('utf-8')
        need(revised!=old,'No visual change generated: '+name)
        compile(revised,str(root/name),'exec')
        result[name]=(old,revised)
        print('PASS: exact source fingerprint, compiled candidate:',name)
    # B2B self-test runs isolated and opens no display, no real payments,
    # registry, fiscal service or data store.
    with tempfile.TemporaryDirectory(prefix='wa-visual-check-') as d:
        path=Path(d)/'wa_b2b_checkout_ui.py'
        path.write_bytes(result[path.name][1])
        subprocess.run([sys.executable,str(path),'--self-test'],check=True)
    # Display only relevant badge geometry so it can be checked before apply.
    lines=result['Panel.py'][1].decode().splitlines()
    print('\n=== PRICE BADGE LAYOUT (candidate) ===')
    for n in range(1435,1484):
        print(f'{n}: {lines[n-1]}')
    print('\nPASS: menu + instructions in SI/EN/DE/HR; customer badges 42sp; dark badge text.')
    print('PASS: native Back/Home and adaptive 160dp / 34sp B2B choices.')
    print('NOTE: native screen rendering and badge fit must be verified on the kiosk.')
    return result

def require_stopped():
    need(os.geteuid()!=0,'Run as pi, not sudo.')
    state=subprocess.run(['systemctl','--user','show',SERVICE,'--property=ActiveState','--value'],
                         check=True,capture_output=True,text=True).stdout.strip()
    need(state in ('inactive','failed'),'Stop '+SERVICE+' during an idle maintenance window first.')

def apply(root):
    require_stopped()
    files=prepare(root)
    folder=backup_dir(root)
    need(not folder.exists(),'Backup already exists; inspect --status or --rollback.')
    folder.mkdir(parents=True,mode=0o700,exist_ok=False)
    manifest={'root':str(root),'files':{}}
    changed=[]
    try:
        for name,(old,new) in files.items():
            path=root/name
            mode=stat.S_IMODE(path.stat().st_mode)
            atomic(folder/name,old,0o600)
            manifest['files'][name]={'old':sha(old),'new':sha(new),'mode':mode}
        atomic(folder/'manifest.json',json.dumps(manifest,indent=2).encode(),0o600)
        for name,(old,new) in files.items():
            need(read_source(root,name)==old,'Source changed during installation: '+name)
            atomic(root/name,new,manifest['files'][name]['mode'])
            changed.append(name)
        for name in files:
            need(sha(read_source(root,name))==manifest['files'][name]['new'],'Installation verify failed: '+name)
    except BaseException:
        for name in reversed(changed):
            if read_source(root,name)==files[name][1]:
                atomic(root/name,files[name][0],manifest['files'][name]['mode'])
        raise
    print('APPLIED Visual UI V3.2. Backup:',folder)
    print('Start kiosk separately. Invoice recovery and payment files untouched.')

def load_manifest(root):
    folder=backup_dir(root)
    m=json.loads((folder/'manifest.json').read_text())
    need(m['root']==str(root) and set(m['files'])==set(HASHES),'Unexpected backup manifest')
    for n,f in m['files'].items():
        need(f['old']==HASHES[n],'Unexpected original backup identity')
    return folder,m['files']

def rollback(root):
    require_stopped()
    folder,records=load_manifest(root)
    for name,record in records.items():
        need(sha(read_source(root,name))==record['new'],
             'UI source changed after V3.2; rollback refused: '+name)
        need(not (folder/name).is_symlink() and sha((folder/name).read_bytes())==record['old'],
             'Backup integrity failure: '+name)
    for name,record in records.items():
        atomic(root/name,(folder/name).read_bytes(),record['mode'])
        need(sha(read_source(root,name))==record['old'],'Rollback failed: '+name)
    print('ROLLBACK: exact pre-V3.2 UI files restored; backup retained.')

def status(root):
    folder=backup_dir(root)
    records={}
    if (folder/'manifest.json').is_file():_,records=load_manifest(root)
    for name,original in HASHES.items():
        actual=sha(read_source(root,name))
        state='ORIGINAL' if actual==original else ('V3.2' if name in records and actual==records[name]['new'] else 'UNKNOWN')
        print(name,state,actual)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    for mode in ('check','apply','rollback','status'):
        group.add_argument('--'+mode,action='store_true')
    parser.add_argument('--root',type=Path,default=ROOT)
    args=parser.parse_args()
    root=args.root.resolve()
    try:
        if args.check:
            prepare(root)
            print('DRY RUN ONLY: no production file modified.')
        elif args.apply:apply(root)
        elif args.rollback:rollback(root)
        else:status(root)
    except Exception as e:
        print('STOP:',e,file=sys.stderr)
        raise SystemExit(1)

if __name__=='__main__':main()
