#!/usr/bin/env python3
"""Read-only WAC V5.3.0 source and synthetic temperature audit. No DB/API/hardware calls."""
import ast,hashlib,json
from pathlib import Path
from datetime import datetime,timezone,timedelta
from typing import Any
L=Path('/opt/wac/backend/waconnect_backend_v5_2_9/app')
C=Path('/opt/wac/backend/waconnect_backend_v5_3_0_rebased_candidate/app')
P=Path('/home/waadmin/WAConnect_V5_3_0_Safe_Rebase_Preflight/REBASE_HUNKS.json')
M=Path('/home/waadmin/WAConnect_Backend_V5_3_0_E2_Temperature_DemoAccess_STAGING/PATCHED_V530_SHA256.json')
def require(c,msg):
 if not c:raise RuntimeError('STOP: '+msg)
def digest(b):return hashlib.sha256(b).hexdigest()
def audit():
 patches=json.loads(P.read_text()); manifest=json.loads(M.read_text())
 live=(L/'main.py').read_bytes(); candidate=(C/'main.py').read_bytes()
 require(digest(live)=='929ab1ba6068687675c3760445e395a9d5a3a475b8fcdf51f36b51bd18c3c3b7','live main.py changed; stop and review')
 require(digest(candidate)=='28d3314ffb0b3d116968a1e6f4eaf3c77574ca0057cbb8ad5b18e7af8ede9983','staged main.py changed; stop and review')
 for name in ('main.py','module_health_ext.py'):
  old=(L/name).read_text(); new=(C/name).read_text()
  for h in patches[name]:
   require(old.count(h['old'])==1,name+' patch context conflict')
   old=old.replace(h['old'],h['new'],1)
  require(old==new,name+' contains unexpected changes')
  ast.parse(new)
  print('PASS:',name,'exact approved changes:',len(patches[name]))
 for name in ('r3_v81_alerts.py','r3_v81_wa_alert_catalog.json'):
  raw=(C/name).read_bytes()
  require(raw==(L/name).read_bytes() and digest(raw)==manifest[name],name+' mismatch')
  print('PASS: unchanged R3',name)
 require(candidate.count(b'/api/admin/demo-access')==1,'demo endpoint duplicate or missing')
 for guard in (b'WA_DEMO_ACCESS_PASSWORD_HASH',b'_check_login_rate_limit',b'_reject_login',b'request.url.scheme != "https"'):
  require(guard in candidate,'demo login guard missing')
 require(b'"E2": 9' in candidate and b'"E2"' in candidate,'E2 capacity missing')
 print('PASS: E2 capacity; guarded demo access markers')
 tree=ast.parse((C/'module_health_ext.py').read_bytes())
 names={'_clean_str','_number','_parse_utc','enrich_module_health'}
 selected=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
 require({n.name for n in selected}==names,'temperature functions missing')
 prefix=ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)
 ns={'Any':Any,'datetime':datetime,'timezone':timezone,'STALE_AFTER_SECONDS':120,
     'present_r3_v81':lambda *a,**k:{},'recovery_enabled':lambda:False,'SAFE_R3_ACTIONS':frozenset()}
 code=ast.fix_missing_locations(ast.Module(body=[prefix]+selected,type_ignores=[]))
 exec(compile(code,'<synthetic-temperature-test>','exec'),ns)
 now=datetime.now(timezone.utc)
 def alerts(temp,age=0):
  data={'module_health':{'1':{'reported_at':(now-timedelta(seconds=age)).isoformat(),
       'temperature_c':temp,'humidity_rh':50,'sensors_online':1,'issues':[]}}}
  result=ns['enrich_module_health'](data,now=now,panel_id='Synthetic')
  return {x['code'] for x in result['module_health']['1']['issues']}
 for temp,expected in [(0.9,'TEMPERATURE_LOW'),(1.0,None),(20.0,None),(20.1,'TEMPERATURE_HIGH'),(None,None)]:
  codes=alerts(temp);both={'TEMPERATURE_LOW','TEMPERATURE_HIGH'}
  require(expected in codes if expected else not (codes & both),'temperature boundary failed: '+str(temp))
 require('TELEMETRY_STALE' in alerts(0.5,200) and 'TEMPERATURE_LOW' not in alerts(0.5,200),'stale temperature error')
 print('PASS: 1–20 C inclusive, precise low/high warning, stale data excluded')
 print('PASS: READ-ONLY AUDIT COMPLETE — no database, service or hardware changes')
if __name__=='__main__':
 try:audit()
 except Exception as e:print('FAIL:',e);raise SystemExit(1)
