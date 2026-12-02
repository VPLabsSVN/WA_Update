#!/usr/bin/env python3
"""WA Connect V5.3.0: guarded inactive service preparation ONLY.

--check:  verify source/env/service and optional already-prepared files (read-only)
--prepare: create inactive v5_3_0 runtime, env and systemd service (no start)

NO production cutover, DB writes, Pi/ESP commands, payments or login tests.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

OLD = Path('/opt/wac/backend/waconnect_backend_v5_2_9')
CAND = Path('/opt/wac/backend/waconnect_backend_v5_3_0_rebased_candidate')
NEW = Path('/opt/wac/backend/waconnect_backend_v5_3_0')
OLD_ENV = Path('/etc/wac-backend-v5_2_9.env')
NEW_ENV = Path('/etc/wac-backend-v5_3_0.env')
OLD_UNIT = Path('/etc/systemd/system/wac-backend-v5_2_9.service')
NEW_UNIT = Path('/etc/systemd/system/wac-backend-v5_3_0.service')
NEW_SERVICE = 'wac-backend-v5_3_0.service'
OLD_SERVICE = 'wac-backend-v5_2_9.service'
CHECK_SCRIPT = Path('/home/waadmin/WAConnect_V530_Production_Readiness_Preflight.py')
MERGE_SCRIPT = Path('/home/waadmin/WAConnect_V5_3_0_Safe_Rebase_Preflight/safe_v530_rebase.py')
CHECK_SCRIPT_SHA = 'aa56fb75e2471b6f1bee0a877148456070f1c7ad4fedc4cb06db87dbb689caa8'
OLD_MAIN_SHA = '929ab1ba6068687675c3760445e395a9d5a3a475b8fcdf51f36b51bd18c3c3b7'
NEW_MAIN_SHA = '28d3314ffb0b3d116968a1e6f4eaf3c77574ca0057cbb8ad5b18e7af8ede9983'
NEW_HEALTH_SHA = '28305e83e2278560d5f34e59212e5b0bef4372d6fa122886130510a73ce9a548'


def require(condition, reason):
    if not condition:
        raise RuntimeError('STOP: ' + reason)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cmd(*args, timeout=60, check=True):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError('STOP: command failed: ' + ' '.join(args) + '\n' + result.stderr[-400:])
    return result


def service_state(name):
    return cmd('systemctl', 'is-active', name, check=False).stdout.strip()


def proposed_unit():
    require(OLD_UNIT.is_file() and not OLD_UNIT.is_symlink(), 'old unit missing or symlinked')
    original = OLD_UNIT.read_text()
    require(str(OLD) in original and str(OLD_ENV) in original, 'unexpected old systemd unit paths')
    require('127.0.0.1' in original and '--port 8000' in original, 'unknown old listener configuration')
    require('User=root' not in original, 'root service user rejected')
    changed = original.replace(str(OLD), str(NEW)).replace(str(OLD_ENV), str(NEW_ENV))
    changed = changed.replace('V5.2.9', 'V5.3.0')
    require(str(OLD) not in changed and str(OLD_ENV) not in changed, 'old unit references remain')
    require(str(NEW) in changed and str(NEW_ENV) in changed, 'unit not redirected to new paths')
    return changed


def assert_prepared():
    require(NEW.is_dir() and not NEW.is_symlink(), 'prepared runtime missing')
    require(NEW_ENV.is_file() and not NEW_ENV.is_symlink(), 'prepared environment missing')
    require(NEW_UNIT.is_file() and not NEW_UNIT.is_symlink(), 'prepared service unit missing')
    require(NEW_ENV.read_bytes() == OLD_ENV.read_bytes(), 'prepared env differs from live env')
    require(NEW_UNIT.read_text() == proposed_unit(), 'prepared unit differs from expected')
    require((NEW / '.venv').is_symlink() and (NEW / '.venv').resolve() == (OLD / '.venv').resolve(),
            'prepared venv link is not the existing runtime')
    require((NEW / '.venv/bin/python').exists(), 'prepared Python runtime missing')
    require(sha(NEW / 'app/main.py') == NEW_MAIN_SHA, 'prepared main.py mismatch')
    require(sha(NEW / 'app/module_health_ext.py') == NEW_HEALTH_SHA, 'prepared module_health_ext.py mismatch')
    require(service_state(NEW_SERVICE) != 'active', 'new service is already running')
    props = cmd('systemctl', 'show', NEW_SERVICE,
                '--property=LoadState,WorkingDirectory,EnvironmentFiles,DropInPaths', '--no-pager').stdout
    require('LoadState=loaded' in props, 'prepared unit is not loaded')
    require('DropInPaths=\n' in props, 'unexpected systemd unit override')
    require('WorkingDirectory=' + str(NEW) in props, 'prepared WorkingDirectory differs')
    require(str(NEW_ENV) in props, 'prepared EnvironmentFile differs')
    cmd('systemd-analyze', 'verify', str(NEW_UNIT), timeout=30)
    print('PASS: independent V5.3.0 runtime/env and inactive service verified')


def verify_base():
    require(os.geteuid() == 0, 'use sudo')
    require(CHECK_SCRIPT.is_file() and sha(CHECK_SCRIPT) == CHECK_SCRIPT_SHA,
            'previously approved readiness check changed or missing')
    require(MERGE_SCRIPT.is_file(), 'safe-rebase script missing')
    require(OLD.is_dir() and CAND.is_dir() and OLD_ENV.is_file(), 'missing source or production env')
    require(sha(OLD / 'app/main.py') == OLD_MAIN_SHA, 'old main.py changed')
    require(sha(CAND / 'app/main.py') == NEW_MAIN_SHA, 'staged V5.3.0 main.py changed')
    require(sha(CAND / 'app/module_health_ext.py') == NEW_HEALTH_SHA, 'staged module health changed')
    require((OLD / '.venv/bin/python').is_file(), 'existing production Python runtime missing')
    require(service_state(OLD_SERVICE) == 'active', 'production V5.2.9 not active')
    require(service_state(NEW_SERVICE) != 'active', 'V5.3.0 unexpectedly active')
    cmd(sys.executable, str(CHECK_SCRIPT), timeout=90)
    cmd(sys.executable, str(MERGE_SCRIPT), '--check', timeout=60)
    print('PASS: prior readiness + exact safe-rebase checks re-run successfully')
    _ = proposed_unit()
    exist = [p.exists() or p.is_symlink() for p in (NEW, NEW_ENV, NEW_UNIT)]
    if any(exist):
        require(all(exist), 'partial preparation found; manual review required')
        assert_prepared()
        return True
    print('PASS: V5.3.0 preparation destinations are unused')
    return False


def prepare():
    require(not verify_base(), 'already prepared; not overwriting')
    unit_text = proposed_unit()
    print('PREPARE: copy candidate, link current runtime and install inactive unit only', flush=True)
    try:
        shutil.copytree(CAND, NEW, symlinks=True, ignore=shutil.ignore_patterns(
            '.git', '__pycache__', '*.pyc', '.pytest_cache', '.venv', 'venv', '.env',
            'uploads', 'certs', '*.db', '*.sqlite', '*.sqlite3', '*.pem', '*.p12', '*.key'))
        os.symlink(str(OLD / '.venv'), str(NEW / '.venv'), target_is_directory=True)
        shutil.copy2(OLD_ENV, NEW_ENV)
        os.chown(NEW_ENV, 0, OLD_ENV.stat().st_gid)
        os.chmod(NEW_ENV, 0o640)
        with NEW_UNIT.open('x') as out:
            out.write(unit_text)
        NEW_UNIT.chmod(0o644)
        cmd('systemd-analyze', 'verify', str(NEW_UNIT), timeout=30)
        cmd('systemctl', 'daemon-reload', timeout=35)
        assert_prepared()
    except BaseException:
        print('STOP: preparation incomplete; DO NOT delete/overwrite files without review.', file=sys.stderr)
        print('V5.2.9 was not stopped or restarted.', file=sys.stderr)
        raise
    print('SUCCESS: V5.3.0 prepared INACTIVE; V5.2.9 still serving port 8000.')
    print('No database writes, systemd start/stop, or Pi/ESP commands performed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--check', action='store_true')
    choice.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            found = verify_base()
            print('CHECK ONLY: already prepared' if found else 'CHECK ONLY: ready for inactive preparation')
        else:
            prepare()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
