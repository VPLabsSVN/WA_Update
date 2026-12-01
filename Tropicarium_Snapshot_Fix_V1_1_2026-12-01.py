#!/usr/bin/env python3
"""Safely patch the *toolkit* snapshot collector on Orhideja (not the live kiosk).

The V1 collector attempted to read historical files like
Fiscalisation.py.before_orhideja_ids_YYYYMMDD_HHMMSS and stopped on EACCES.
V1.1 excludes these old backup artifacts while retaining required active files.

Does not modify the live application, its payment/fiscal configuration, or services.
"""
from pathlib import Path
import os
import socket
import sys

TARGET = Path('/home/pi/tropicarium_kit_work/01_snapshot_from_orhideja.py')
ANCHOR = 'def allowed(path):\n    if path.is_symlink():return False\n'
REPLACEMENT = (
    'def allowed(path):\n'
    '    if path.is_symlink():return False\n'
    '    # Ignore historical code backups, never the active Python source file.\n'
    '    n = path.name.lower()\n'
    "    if '.before_' in n or '.backup_' in n or n.endswith(('.orig', '.old', '.backup')):\n"
    '        return False\n'
)


def main():
    if os.geteuid() == 0:
        sys.exit('STOP: run as pi, not sudo')
    if socket.gethostname() != 'wa-third':
        sys.exit('STOP: execute only on Orhideja host wa-third')
    if TARGET.is_symlink() or not TARGET.is_file():
        sys.exit('STOP: original toolkit script is missing or is a symlink')
    old = TARGET.read_text(encoding='utf-8')
    if REPLACEMENT in old:
        print('ALREADY PATCHED: no change')
        return
    if old.count(ANCHOR) != 1:
        sys.exit('STOP: unexpected collector version; no changes')
    updated = old.replace(ANCHOR, REPLACEMENT, 1)
    compile(updated, str(TARGET), 'exec')
    backup = TARGET.with_name('01_snapshot_from_orhideja.py.before_v1_1.bak')
    if backup.exists():
        sys.exit('STOP: backup already exists; inspect before continuing')
    mode = TARGET.stat().st_mode & 0o777
    # Exclusive backup so an existing copy is never overwritten.
    with backup.open('x', encoding='utf-8') as out:
        out.write(old)
    os.chmod(backup, 0o600)
    temp = TARGET.with_name(TARGET.name + '.v1_1_tmp')
    try:
        with temp.open('x', encoding='utf-8') as out:
            out.write(updated)
        os.chmod(temp, mode)
        os.replace(temp, TARGET)
    finally:
        if temp.exists():
            temp.unlink()
    print('PATCHED:', TARGET)
    print('BACKUP:', backup)
    print('Old .before_* and .backup_* source backups will now be skipped.')
    print('No services restarted or modified. Orhideja remains running.')
    print('NEXT: python3 /home/pi/tropicarium_kit_work/01_snapshot_from_orhideja.py')
    print('PRIVATE archive output must NOT be uploaded to public GitHub.')


if __name__ == '__main__':
    main()
