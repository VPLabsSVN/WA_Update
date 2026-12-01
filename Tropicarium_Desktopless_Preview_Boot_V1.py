#!/usr/bin/env python3
"""Install optional desktop-free OFFLINE Tropicarium E/F preview boot for Raspberry Pi OS.

NO systemd service is changed. NO kiosk/ESP/POS/backend/FURS application is started.
The user must separately configure Raspberry Pi OS to boot to CONSOLE, with console
own autologin; see raspi-config System Options > Boot and Auto Login.

Commands:
  python3 Tropicarium_Desktopless_Preview_Boot_V1.py --check
  python3 Tropicarium_Desktopless_Preview_Boot_V1.py --install
  python3 Tropicarium_Desktopless_Preview_Boot_V1.py --disable
"""
import argparse
import ast
import datetime
import os
from pathlib import Path
import pwd
import shutil

HOME=Path('/home/pi')
CONFIG=HOME/'.config'/'tropicarium'
PREVIEW=HOME/'Tropicarium_Offline_EF_Touchscreen_Preview_V1.py'
APP=Path('/home/wa_stopshop_mb/WA/Main_program/Fis/Panel.py')
XSESSION=CONFIG/'preview-xsession.sh'
MARKER=CONFIG/'preview-boot-enabled'
BEGIN='# >>> TROPICARIUM PREVIEW KIOSK BOOT V1 >>>'
END='# <<< TROPICARIUM PREVIEW KIOSK BOOT V1 <<<'
PROFILE_BLOCK=f'''
{BEGIN}
# Runs ONLY during an auto-login on the local physical tty1.
# Preview is offline: no backend/ESP32/POS/FURS is imported or used.
if [ -z "$(printenv DISPLAY 2>/dev/null)" ] && [ -z "$(printenv SSH_CONNECTION 2>/dev/null)" ] && [ "$(tty 2>/dev/null)" = "/dev/tty1" ] && [ -f "/home/pi/.config/tropicarium/preview-boot-enabled" ]; then
    startx /home/pi/.config/tropicarium/preview-xsession.sh -- :0 vt1 -nolisten tcp
fi
{END}
'''
XSESSION_CONTENT='''#!/bin/sh
# Dedicated graphical session: Xorg + offline E/F preview; NO desktop shell.
set -u
xset s off 2>/dev/null || true
xset -dpms 2>/dev/null || true
xset s noblank 2>/dev/null || true
exec /usr/bin/python3 /home/pi/Tropicarium_Offline_EF_Touchscreen_Preview_V1.py
'''

def stop(message):
    raise SystemExit('STOP: '+message)

def require(condition,message):
    if not condition: stop(message)

def profile_path():
    for name in ('.bash_profile','.bash_login','.profile'):
        p=HOME/name
        if p.exists():
            require(p.is_file() and not p.is_symlink(),'unsafe login profile: '+str(p))
            return p
    return HOME/'.profile'

def safety():
    require(os.geteuid()!=0,'run as pi, not sudo')
    require(os.getuid()==pwd.getpwnam('pi').pw_uid,'run as the local pi account')
    require(pwd.getpwnam('pi').pw_shell.endswith('/bash'),'login shell is not bash; special setup required')
    require(HOME.is_dir(),'pi home missing')
    require(PREVIEW.is_file() and not PREVIEW.is_symlink(),'offline preview not downloaded')
    require(APP.is_file() and not APP.is_symlink(),'Tropicarium app not installed at standard path')
    require(shutil.which('startx') is not None,'startx missing: sudo apt install -y xserver-xorg xinit x11-xserver-utils')
    require(shutil.which('Xorg') is not None or Path('/usr/lib/xorg/Xorg').exists(),
            'Xorg missing: sudo apt install -y xserver-xorg xinit x11-xserver-utils')
    compile(PREVIEW.read_text(encoding='utf-8'),str(PREVIEW),'exec')
    # Verify actual installed module E/F without importing Kivy/network code.
    tree=ast.parse(APP.read_text(encoding='utf-8'))
    d={}
    for n in tree.body:
        if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('PANEL_TYPE','PANEL_TYPE_CONFIGS','PAYMENT_ENABLED'):
            d[n.targets[0].id]=ast.literal_eval(n.value)
    require(d.get('PANEL_TYPE')=='F','main panel type must be F')
    conf=d.get('PANEL_TYPE_CONFIGS',{})
    require(conf.get('E',{}).get('visible_items')==9 and conf.get('F',{}).get('visible_items')==10,
            'E/F module definitions missing')
    require(d.get('PAYMENT_ENABLED') is False,'POS is not disabled in installed app')
    require(not Path('/etc/wa-tropicarium-ready').exists(),'production readiness marker exists; do not activate preview')

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--install',action='store_true')
    parser.add_argument('--disable',action='store_true')
    args=parser.parse_args()
    require(sum((args.check,args.install,args.disable))==1,'choose one of --check --install --disable')
    if args.disable:
        require(os.geteuid()!=0,'run as pi not sudo')
        if MARKER.exists():
            require(MARKER.is_file() and not MARKER.is_symlink(),'unsafe marker, abort')
            MARKER.unlink()
        print('PREVIEW BOOT DISABLED. No reboot initiated.')
        print('For desktop boot: sudo raspi-config -> System Options -> Boot -> Desktop')
        return
    safety()
    p=profile_path()
    current=p.read_text(encoding='utf-8') if p.exists() else ''
    if BEGIN in current or END in current:
        require(current.count(BEGIN)==1 and current.count(END)==1 and current.index(BEGIN)<current.index(END),
                'profile contains a damaged/duplicate Tropicarium block')
        installed=True
    else:
        installed=False
    require(not (XSESSION.exists() and XSESSION.is_symlink()),'unsafe existing xsession file')
    require(not (MARKER.exists() and MARKER.is_symlink()),'unsafe existing marker')
    print('PASS: E/F F-main module and offline preview are available')
    print('PASS: Xorg/startx is installed; no desktop required')
    print('LOGIN PROFILE:',p)
    print('PROFILE ALREADY CONFIGURED:',installed)
    print('PREVIEW BOOT MARKER:',MARKER.exists())
    if args.check:
        print('DRY RUN ONLY. No changes.')
        return
    require(not installed,'already installed: --check or --disable instead')
    require(not XSESSION.exists(),'existing xsession script must be manually inspected')
    CONFIG.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(CONFIG.is_dir() and not CONFIG.is_symlink(),'unsafe config directory')
    backup = CONFIG/('profile-before-preview-v1-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d_%H%M%SZ')+'.bak')
    require(not backup.exists(),'backup path already exists')
    if p.exists():
        shutil.copy2(p,backup)
    else:
        backup.write_text('',encoding='utf-8')
    try:
        # Preserve the login profile's original contents (including shell setup).
        with p.open('a',encoding='utf-8') as file:
            if current and not current.endswith('\n'): file.write('\n')
            file.write(PROFILE_BLOCK)
        with XSESSION.open('x',encoding='utf-8') as file:
            file.write(XSESSION_CONTENT)
        XSESSION.chmod(0o700)
        MARKER.write_text('OFFLINE PREVIEW only, NOT full kiosk commissioning\n',encoding='utf-8')
        MARKER.chmod(0o600)
    except BaseException:
        if p.exists() and backup.exists():
            shutil.copy2(backup,p)
        if XSESSION.exists(): XSESSION.unlink()
        if MARKER.exists(): MARKER.unlink()
        raise
    print('INSTALLED: offline preview autostart during console tty1 login')
    print('BACKUP PROFILE:',backup)
    print('NEXT: sudo raspi-config -> System Options -> Boot -> Console')
    print('NEXT: System Options -> Auto Login -> Console Yes, Desktop No')
    print('NEXT: reboot. Expected result: fullscreen offline preview, NO desktop.')
    print('RECOVERY SSH: python3 /home/pi/Tropicarium_Desktopless_Preview_Boot_V1.py --disable; sudo raspi-config (Boot->Desktop)')
    print('NO systemd services created/started. NO actual kiosk launched.')

if __name__=='__main__':
    main()
