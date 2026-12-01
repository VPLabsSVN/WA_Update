#!/usr/bin/env python3
"""Update ONLY the Tropicarium snapshot toolkit on Orhideja.

Excludes old FURS registration drafts and common private registration artifacts;
unreadable optional files are reported and skipped, while the active kiosk
entry points are mandatory. Never edits the running application or services.
"""
from pathlib import Path
import os
import socket
import sys

TARGET = Path('/home/pi/tropicarium_kit_work/01_snapshot_from_orhideja.py')
OLD_FILTER = "'invoice_report','fiscal_certificate','backup_','token.json')"
NEW_FILTER = ("'invoice_report','fiscal_certificate','backup_','token.json',\n"
              "                   'furs_registration','fiscal_registration',\n"
              "                   'business_premise_registration','registration_draft')")
OLD_ERROR = ("    except PermissionError as e:\n"
             "        raise SystemExit('STOP: cannot read source file: '+str(e))")
NEW_ERROR = ("    except PermissionError as e:\n"
             "        # Keep the new machine's mandatory active source intact.\n"
             "        try:\n"
             "            rel = src.relative_to(SOURCE).as_posix()\n"
             "        except ValueError:\n"
             "            rel = str(src)\n"
             "        if rel in ('Fis/Panel.py','Fis/Panel_backend_merged.py',\n"
             "                   'Fis/Fiscalisation.py','Fis/bouquetmat_launcher.py'):\n"
             "            raise SystemExit('STOP: required active file unreadable: '+str(e))\n"
             "        print('SKIPPED UNREADABLE OPTIONAL FILE: '+rel, file=sys.stderr)\n"
             "        return False")


def main():
    if os.geteuid() == 0:
        sys.exit('STOP: run as pi without sudo')
    if socket.gethostname() != 'wa-third':
        sys.exit('STOP: expected Orhideja host wa-third')
    if TARGET.is_symlink() or not TARGET.is_file():
        sys.exit('STOP: expected toolkit collector missing')
    old = TARGET.read_text(encoding='utf-8')
    if NEW_FILTER in old and NEW_ERROR in old:
        print('ALREADY PATCHED V1.2')
        return
    if old.count(OLD_FILTER) != 1 or old.count(OLD_ERROR) != 1:
        sys.exit('STOP: toolkit version differs; no changes made')
    updated = old.replace(OLD_FILTER, NEW_FILTER, 1).replace(OLD_ERROR, NEW_ERROR, 1)
    compile(updated, str(TARGET), 'exec')
    backup = TARGET.with_name('01_snapshot_from_orhideja.py.before_v1_2.bak')
    if backup.exists():
        sys.exit('STOP: V1.2 backup exists; inspect before overwriting')
    with backup.open('x', encoding='utf-8') as f:
        f.write(old)
    os.chmod(backup, 0o600)
    temp = TARGET.with_name(TARGET.name + '.v1_2_tmp')
    try:
        with temp.open('x', encoding='utf-8') as f:
            f.write(updated)
        os.chmod(temp, TARGET.stat().st_mode & 0o777)
        os.replace(temp, TARGET)
    finally:
        if temp.exists():
            temp.unlink()
    print('PATCHED V1.2:', TARGET)
    print('Private FURS registration drafts skipped; unreadable optional files logged.')
    print('NO LIVE SYSTEM MODIFIED. DO NOT publish snapshot to a public repository.')
    print('NEXT: python3 /home/pi/tropicarium_kit_work/01_snapshot_from_orhideja.py')

if __name__ == '__main__':
    main()
