#!/usr/bin/env python3
"""Read-only live checks and isolated recovery rehearsal. Never writes to Docker."""
import argparse, ast, hashlib, json, os, pathlib, subprocess, tarfile, tempfile
ROOT=pathlib.Path(__file__).resolve().parent
M=json.loads((ROOT/'recovery_manifest.json').read_text())
def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def sha(b): return hashlib.sha256(b).hexdigest()
def digest(v): return sha(json.dumps(v,sort_keys=True).encode())
def docker(*args): return subprocess.check_output(['sudo','-n','docker',*args],timeout=90)
def inspect(*args): return json.loads(docker(*args))[0]
def select(obj, keys): return {k:obj.get(k) for k in keys}
def bundle(path):
    require(sha(path.read_bytes())==M['archive_sha256'],'DP03 archive hash mismatch')
    with tarfile.open(path,'r:gz') as t:
        files={}
        for m in t:
            if not m.isfile(): continue
            key=m.name.split('/',1)[1]
            require(key not in files,'duplicate archive member')
            files[key]=t.extractfile(m).read()
    listed=set()
    for line in files['SHA256SUMS'].decode().splitlines():
        h,p=line.split(None,1);p=p.removeprefix('./');require(sha(files[p])==h,'manifest mismatch: '+p);listed.add(p)
    require(listed==set(files)-{'SHA256SUMS'},'manifest coverage mismatch')
    require(len(M['files'])==12,'allowlist count')
    for r in M['files']:
        p=r['bundle_path'];require(sha(files[p])==r['sha256'],'source mismatch: '+p);ast.parse(files[p])
    print('BUNDLE_INTEGRITY=PASS 12/12',flush=True)
    return files

def live(files):
    for n,e in M['runtime'].items():
        o=inspect('inspect',n);c=o['Config'];h=o['HostConfig']
        actual={'container_id':o['Id'],'image_id':o['Image'],'image_ref':c['Image'],'working_dir':c.get('WorkingDir'),'user':c.get('User'),'running':o['State']['Running'],'entrypoint_sha256':digest(c.get('Entrypoint')),'cmd_sha256':digest(c.get('Cmd')),'healthcheck_sha256':digest(c.get('Healthcheck')),'environment_names':sorted(v.split('=',1)[0] for v in c.get('Env',[])),'mounts':[select(m,['Type','Source','Destination','RW','Propagation']) for m in o['Mounts']],'network_names':sorted(o['NetworkSettings']['Networks']),'host_config':select(h,e['host_config']),'security_options_sha256':digest(h.get('SecurityOpt')),'logging_driver':h.get('LogConfig',{}).get('Type')}
        for k,v in e.items():
            if k=='mounts': require(sorted(actual[k],key=lambda x:x['Destination'])==sorted(v,key=lambda x:x['Destination']),n+' mount drift')
            else: require(actual[k]==v,n+' configuration drift: '+k)
        print('CONFIG_MATCH='+n,flush=True)
    for image in M['images']:
        require(inspect('image','inspect',image)['Id']==image,'image missing')
    for name,e in M['networks'].items():
        require(select(inspect('network','inspect',name),e)==e,'network drift: '+name)
    for r in M['files']:
        n,p=r['container'],r['destination'];require(docker('exec',n,'sha256sum',p).decode().split()[0]==r['sha256'],'source drift: '+p)
        require(docker('exec',n,'stat','-c','%a %u %g',p).decode().strip()==f"{r['mode']} {r['uid']} {r['gid']}",'metadata drift: '+p)
    for n in ['landslidemon-frontend','landslidemon-frontend-gnss-staging']:
        expected=files['inventory/05_'+n+'_assets.sha256'].decode().splitlines()
        actual=docker('exec',n,'sh','-c','cd /usr/share/nginx/html && find . -type f -exec sha256sum {} +').decode().splitlines()
        require(sorted(actual)==sorted(expected),'frontend drift: '+n)
    require(docker('exec','landslidemon-api','stat','-c','%a %u %g','/run/secrets/wu_api_key').decode().strip()=='400 0 0','WU container secret metadata drift')
    host=subprocess.check_output(['sudo','-n','stat','-c','%a %u %g','/etc/landslidemon/secrets/wu_api_key'],timeout=30).decode().strip()
    require(host=='600 0 0','WU host secret metadata drift')
    print('LIVE_READONLY_VERIFICATION=PASS',flush=True)

def rehearsal(files):
    # Only a fresh temporary directory; no arbitrary target path is accepted.
    with tempfile.TemporaryDirectory(prefix='magris-rehearsal-') as temp:
        root=pathlib.Path(temp); before={}
        for i,r in enumerate(M['files']):
            p=root/r['bundle_path'];p.parent.mkdir(parents=True,exist_ok=True)
            if i%2==0:
                p.write_bytes(b'previous fixture\n');p.chmod(0o640);before[p]=(p.read_bytes(),0o640)
            else: before[p]=None
        for r in M['files']:
            p=root/r['bundle_path'];p.write_bytes(files[r['bundle_path']]);p.chmod(int(r['mode'],8))
            require(sha(p.read_bytes())==r['sha256'],'recovery rehearsal hash');require(p.stat().st_mode&0o777==int(r['mode'],8),'mode rehearsal')
        print('ISOLATED_SOURCE_RESTORE=PASS 12/12')
        for p,old in before.items():
            if old is None:p.unlink()
            else:p.write_bytes(old[0]);p.chmod(old[1])
        for p,old in before.items():
            require(not p.exists() if old is None else p.read_bytes()==old[0] and p.stat().st_mode&0o777==old[1],'rollback rehearsal')
        print('ISOLATED_ROLLBACK=PASS 12/12')
    print('REHEARSAL_SCOPE=FILESYSTEM_ONLY; UID_GID_AND_CONTAINER_RESTORE_NOT_TESTED')

def main():
    p=argparse.ArgumentParser();p.add_argument('--archive',type=pathlib.Path,default=pathlib.Path.home()/M['archive']);p.add_argument('--live',action='store_true');p.add_argument('--rehearse',action='store_true');a=p.parse_args()
    files=bundle(a.archive)
    if a.live:live(files)
    if a.rehearse:rehearsal(files)
    print('PRODUCTION_MODIFIED=NO')
if __name__=='__main__':
    try:main()
    except Exception as e:raise SystemExit('FAIL: '+str(e))
