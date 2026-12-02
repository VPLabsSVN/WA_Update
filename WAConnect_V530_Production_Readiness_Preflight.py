#!/usr/bin/env python3
"""Read-only WAC V5.3.0 production readiness preflight. NEVER deploys."""
import ast, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, urllib.request
from pathlib import Path
OLD=Path('/opt/wac/backend/waconnect_backend_v5_2_9')
NEW=Path('/opt/wac/backend/waconnect_backend_v5_3_0_rebased_candidate')
PATCH=Path('/home/waadmin/WAConnect_V5_3_0_Safe_Rebase_Preflight/REBASE_HUNKS.json')
ENV=Path('/etc/wac-backend-v5_2_9.env')
OLD_SHA='929ab1ba6068687675c3760445e395a9d5a3a475b8fcdf51f36b51bd18c3c3b7'
NEW_SHA='28d3314ffb0b3d116968a1e6f4eaf3c77574ca0057cbb8ad5b18e7af8ede9983'
HEALTH_SHA_OLD='cb9c6fae4d8bfe03ae873d88cb233ba8a40e9982b813f6cb5e74da53207fcf50'
HEALTH_SHA_NEW='28305e83e2278560d5f34e59212e5b0bef4372d6fa122886130510a73ce9a548'
R3_SHA={'r3_v81_alerts.py':'5ed2abded03b73ec571e709ff22c8c42a6e71be0bb3139003fa4bb0fa40ab9f5','r3_v81_wa_alert_catalog.json':'5dabc74c4af3d03ec4663e4a943d44fbd9da04bcffaf7782c31d59a9b6992418'}

def req(c,why):
 if not c:raise RuntimeError('STOP: '+why)
def sha(f):return hashlib.sha256(f.read_bytes()).hexdigest()
def run(*args):
 r=subprocess.run(args,capture_output=True,text=True,timeout=20)
 req(r.returncode==0,f'{args[0]} returned {r.returncode}')
 return r.stdout.strip()
def props(unit):
 v=run('systemctl','show',unit,'--property=ActiveState,LoadState,WorkingDirectory,EnvironmentFiles,DropInPaths,FragmentPath','--no-pager')
 return dict(line.split('=',1) for line in v.splitlines() if '=' in line)
def envdata(file):
 out={}
 for line in file.read_text().splitlines():
  line=line.strip().removeprefix('export ')
  if not line or line.startswith('#') or '=' not in line:continue
  k,v=line.split('=',1);k=k.strip();v=v.strip()
  if v.startswith(('"',"'")) and len(v)>1 and v[0]==v[-1]:v=v[1:-1]
  out[k]=v
 return out
def check():
 req(os.geteuid()==0,'run with sudo')
 for folder in (OLD,NEW):req(folder.is_dir() and not folder.is_symlink(),'unexpected source path '+str(folder))
 req(sha(OLD/'app/main.py')==OLD_SHA,'V5.2.9 main.py changed')
 req(sha(NEW/'app/main.py')==NEW_SHA,'V5.3.0 main.py fingerprint unexpected')
 req(sha(OLD/'app/module_health_ext.py')==HEALTH_SHA_OLD,'old module-health fingerprint changed')
 req(sha(NEW/'app/module_health_ext.py')==HEALTH_SHA_NEW,'new module-health fingerprint changed')
 for name,expected in R3_SHA.items():
  req(sha(OLD/'app'/name)==expected and sha(NEW/'app'/name)==expected,'R3 engine/catalog changed: '+name)
 patches=json.loads(PATCH.read_text())
 for name in ('main.py','module_health_ext.py'):
  old=(OLD/'app'/name).read_text()
  for h in patches[name]:
   req(old.count(h['old'])==1,name+' patch context drifted')
   old=old.replace(h['old'],h['new'],1)
  req(old.encode()==(NEW/'app'/name).read_bytes(),name+' contains unapproved changes')
 for name in ('main.py','module_health_ext.py','r3_v81_alerts.py'):
  ast.parse((NEW/'app'/name).read_text())
 print('PASS: approved V5.3.0 rebased sources and R3 safety files')
 p=props('wac-backend-v5_2_9.service')
 q=props('wac-backend-v5_3_0.service')
 req(p.get('ActiveState')=='active' and p.get('LoadState')=='loaded','V5.2.9 not active')
 req(q.get('ActiveState')!='active','V5.3.0 unexpectedly active')
 req(not p.get('DropInPaths'),'unreviewed production service override')
 req(Path(p.get('WorkingDirectory','')).resolve()==OLD,'unexpected WorkingDirectory')
 envs=re.findall(r'(/\S+)\s+\(ignore_errors=(?:yes|no)\)',p.get('EnvironmentFiles',''))
 req(envs==[str(ENV)],'unexpected EnvironmentFile')
 req(ENV.is_file(),'production env file absent')
 unit=Path(p.get('FragmentPath',''))
 req(unit.is_file() and not unit.is_symlink(),'production unit file absent')
 text=unit.read_text()
 req(str(OLD) in text and str(ENV) in text and '--port 8000' in text and '127.0.0.1' in text,'unknown production unit binding')
 req((OLD/'.venv/bin/python').exists(),'production Python runtime unavailable')
 cfg=envdata(ENV)
 req(cfg.get('APP_ENV')=='production','APP_ENV unexpected')
 for key in ('WA_MODULE_REMOTE_RECOVERY_ENABLED','WA_MOBILE_RECOVERY_TRANSPORT_VERIFIED'):
  req(cfg.get(key,'0').lower() in ('0','false','no','off'),key+' is enabled: manual review')
 req(cfg.get('PUSH_ENABLED','false').lower() in ('0','false','no','off'),'push state differs from verified baseline')
 req(cfg.get('WAC_GRID_ESTIMATE_PANELS','Majoska').lower()=='majoska','energy allowlist differs')
 print('PASS: V5.2.9 active, V5.3.0 inactive, systemd/env/recovery settings verified')
 with urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=5) as response:
  data=json.load(response)
 req(data.get('ok') is True and data.get('env')=='production','production /health unhealthy')
 url=cfg.get('DATABASE_URL','')
 m=re.fullmatch(r'sqlite(?:\+pysqlite)?:///(\/[^?]+)(?:\?.*)?',url)
 req(m is not None,'unknown production DB URL')
 dbfile=Path(m.group(1)).resolve()
 req(dbfile.is_file() and not dbfile.is_symlink(),'SQLite DB absent or unsafe')
 db=sqlite3.connect('file:'+str(dbfile)+'?mode=ro',uri=True,timeout=30)
 try:
  db.execute('PRAGMA query_only=ON')
  req(db.execute('PRAGMA quick_check').fetchone()[0]=='ok','SQLite quick_check failed')
 finally:db.close()
 uploads=Path(cfg.get('UPLOADS_DIR','')).resolve()
 req(uploads.is_dir() and not uploads.is_symlink(),'uploads folder unavailable')
 def size(folder):return sum(f.stat().st_size for f in folder.rglob('*') if f.is_file() and not f.is_symlink())
 backup=Path('/var/backups/waconnect')
 req(backup.is_dir() and not backup.is_symlink(),'existing backup directory absent/unsafe')
 need=dbfile.stat().st_size+size(uploads)
 free=shutil.disk_usage(backup).free
 req(free>int(need*1.5)+256*1024*1024,'insufficient disk space for full backup')
 print('PASS: production /health, SQLite quick_check, uploads and backup space')
 print('PASS: READ-ONLY PREDEPLOYMENT CHECK COMPLETE. No production changes.')
 print('NEXT: inactive service preparation, then separately approved guarded cutover.')
if __name__=='__main__':
 try:check()
 except Exception as e:print('FAIL:',e,file=sys.stderr);sys.exit(1)
