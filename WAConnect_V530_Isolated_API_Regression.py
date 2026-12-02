#!/usr/bin/env python3
"""Guarded, in-process API regression test for the staged WA Connect V5.3.0 candidate.

Runs no HTTP listener and sends no network or physical commands. The child process has
an explicit minimal environment, a new disposable SQLite DB, and a disposable uploads
folder. Never imports the candidate into the parent process or reads production .env.

Usage on WAC: sudo python3 /home/waadmin/WAConnect_V530_Isolated_API_Regression.py
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

LIVE = Path('/opt/wac/backend/waconnect_backend_v5_2_9')
CAND = Path('/opt/wac/backend/waconnect_backend_v5_3_0_rebased_candidate')
EXPECTED_LIVE = '929ab1ba6068687675c3760445e395a9d5a3a475b8fcdf51f36b51bd18c3c3b7'
EXPECTED_CAND = '28d3314ffb0b3d116968a1e6f4eaf3c77574ca0057cbb8ad5b18e7af8ede9983'


def require(ok: bool, message: str):
    if not ok:
        raise RuntimeError('STOP: ' + message)


def hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def child_tests():
    # The parent started us with a stripped environment and in a new temp cwd.
    from fastapi.testclient import TestClient
    from app.main import app, hash_password, settings
    from app.db import engine

    tmp = Path(os.environ['WAC_V530_TEST_ROOT']).resolve()
    db_file = tmp / 'test_v530.sqlite3'
    expected_url = f'sqlite:///{db_file}'
    require(settings.database_url == expected_url, 'database URL is not the disposable test database')
    require(str(engine.url) == expected_url, 'SQLAlchemy engine is not bound to the disposable test database')
    require(Path(settings.uploads_dir).resolve() == (tmp / 'uploads').resolve(), 'uploads path is not isolated')
    require(settings.app_env == 'test', 'test environment was not selected')
    require(not settings.push_enabled, 'push notifications are not disabled')
    require(settings.strict_panel_auth and settings.strict_admin_auth, 'strict test authorization was not selected')

    def expect(r, status, label):
        require(r.status_code == status, f'{label}: got HTTP {r.status_code} instead of {status}; body={r.text[:250]}')
        print(f'PASS: {label} (HTTP {status})', flush=True)

    payload = {
        'panel_id': 'SYNTH_V530_E2_TEST', 'panel_name': 'Synthetic V530 E2 test',
        'panel_type': 'A', 'position': 0, 'module_group': 'SYNTH_V530_E2_TEST',
        'module_types': {'2': 'E2', '3': 'E', '4': 'G'},
    }
    key = {'X-Panel-Key': os.environ['PANEL_SHARED_KEY']}
    # TestClient dispatches in memory; no socket or local server is opened.
    with TestClient(app, base_url='http://testserver') as client:
        r = client.get('/health')
        expect(r, 200, 'candidate /health')
        require(r.json().get('ok') is True, 'health JSON differs from expected')
        expect(client.post('/api/panels/register', json=payload), 401, 'unauthenticated panel registration rejected')
        r = client.post('/api/panels/register', json=payload, headers=key)
        expect(r, 200, 'synthetic E2/E/G module registration')
        require(r.json().get('ok') is True, 'registration did not succeed')

        bad_type = dict(payload, panel_id='SYNTH_BAD_TYPE', module_types={'2':'E3'})
        expect(client.post('/api/panels/register', json=bad_type, headers=key), 422,
               'unknown module type rejected')

        def item(slot):
            return {'panel_position':2, 'item_id':slot, 'label':f'TEST ITEM {slot}',
                    'price':1.23, 'tax_pct':22.0, 'enabled':True}
        sync = '/api/panels/SYNTH_V530_E2_TEST/items/sync'
        expect(client.post(sync, json={'items':[item(10)], 'replace_missing':False}, headers=key), 422,
               'E2 slot 10 rejected')
        expect(client.post(sync, json={'items':[item(0)], 'replace_missing':False}, headers=key), 422,
               'E2 slot 0 rejected')
        r = client.post(sync, json={'items':[item(i) for i in range(1,10)], 'replace_missing':False}, headers=key)
        expect(r, 200, 'E2 slots 1 through 9 accepted on disposable database')
        require(r.json().get('ok') is True, 'item sync did not succeed')

        r = client.get('/api/panels/SYNTH_V530_E2_TEST/config', headers=key)
        expect(r, 200, 'synthetic panel configuration API read')
        require(r.json().get('panel_id') == 'SYNTH_V530_E2_TEST', 'config returned wrong panel')
        expect(client.get('/api/admin/panels/SYNTH_V530_E2_TEST/overview'), 401,
               'unauthenticated admin overview rejected')

        # Never use an existing password. The demo hash is generated for this disposable run.
        synthetic_password = 'SYNTHETIC-DEMO-ONLY-DO-NOT-USE'
        os.environ['WA_DEMO_ACCESS_PASSWORD_HASH'] = hash_password(synthetic_password)
        login = {'username':'waadmin', 'password':synthetic_password}
        expect(client.post('/api/admin/demo-access', json=login), 403,
               'demo access refused over HTTP')
        with TestClient(app, base_url='https://testserver') as tls_client:
            expect(tls_client.post('/api/admin/demo-access', json={**login, 'password':'wrong-synthetic-password'}),
                   401, 'invalid synthetic demo password rejected over HTTPS')
            r = tls_client.post('/api/admin/demo-access', json=login)
            expect(r, 200, 'authorized synthetic demo password accepted over HTTPS')
            require(r.json() == {'ok':True}, 'demo endpoint returned unexpected additional privileges')
    require(db_file.is_file(), 'disposable SQLite database was not created')
    print('PASS: isolated in-process FastAPI regression completed; no real machine, DB, or port used',flush=True)


def parent():
    require(CAND.is_dir() and LIVE.is_dir(), 'expected V5.2.9 and rebased V5.3.0 directories not found')
    require(hash_file(LIVE / 'app/main.py') == EXPECTED_LIVE, 'live source changed since approved preflight')
    require(hash_file(CAND / 'app/main.py') == EXPECTED_CAND, 'candidate source differs from staged fingerprint')
    require((CAND/'app/config.py').exists() and (CAND/'app/db.py').exists(), 'candidate missing application dependencies')
    interpreters = [LIVE/'.venv/bin/python', LIVE/'venv/bin/python']
    interpreter = next((p for p in interpreters if p.exists()), None)
    require(interpreter is not None, 'production virtualenv not found; do not use system Python or production environment')
    print('PASS: live and candidate source hashes verified', flush=True)
    with tempfile.TemporaryDirectory(prefix='wac-v530-inprocess-') as name:
        tmp = Path(name).resolve()
        (tmp/'uploads').mkdir()
        env = {
            'PATH':'/usr/bin:/bin',
            'HOME':str(tmp),
            'PYTHONPATH':str(CAND),
            'PYTHONNOUSERSITE':'1',
            'APP_ENV':'test',
            'DATABASE_URL':f'sqlite:///{tmp / "test_v530.sqlite3"}',
            'UPLOADS_DIR':str(tmp/'uploads'),
            'PANEL_SHARED_KEY':'SYNTHETIC-PANEL-KEY',
            'STRICT_PANEL_AUTH':'true',
            'STRICT_ADMIN_AUTH':'true',
            'ADMIN_SHARED_KEY':'SYNTHETIC-ADMIN-KEY',
            'TOKEN_SECRET':'SYNTHETIC-TEST-SECRET-DO-NOT-USE',
            'PUSH_ENABLED':'false',
            'ENABLE_DEBUG_ROUTES':'false',
            'WA_MODULE_REMOTE_RECOVERY_ENABLED':'0',
            'WA_MOBILE_RECOVERY_TRANSPORT_VERIFIED':'0',
            'WA_DEMO_ACCESS_USERNAME':'waadmin',
            'WAC_V530_TEST_ROOT':str(tmp),
        }
        proc = subprocess.run([str(interpreter),str(Path(__file__).resolve()),'--isolated-child'],
                              cwd=tmp,env=env,capture_output=True,text=True,timeout=90,check=False)
        if proc.stdout:print(proc.stdout,end='')
        if proc.stderr:print('TEST STDERR:',proc.stderr[-1800:],file=sys.stderr)
        require(proc.returncode == 0, f'isolated FastAPI test failed (exit {proc.returncode}); no live files were modified')
    print('PASS: temporary database and uploads deleted after tests', flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--isolated-child']:
            require(os.environ.get('WAC_V530_TEST_ROOT') and os.getcwd()==os.environ['WAC_V530_TEST_ROOT'],
                    'child was not started in disposable work directory')
            child_tests()
        elif len(sys.argv)==1:
            parent()
        else:
            raise RuntimeError('unexpected arguments')
    except Exception as exc:
        print('FAIL:',type(exc).__name__,str(exc),flush=True)
        raise SystemExit(1)
