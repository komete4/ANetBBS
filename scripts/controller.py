"""Sequential unprivileged migration/AV phases in this one synthetic owned lab."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time

root=Path(sys.argv[1]).resolve()
planfile=Path(sys.argv[2]).resolve()
assert root.parent==Path('/var/tmp') and re.fullmatch(r'gks-pr55-av-[0-9a-f]{8}',root.name)
assert planfile.parent==root/'lab'
plan=json.loads(planfile.read_text(encoding='utf-8'))
assert plan['scratch']==str(root) and plan['prefix']==root.name
assert re.fullmatch(r'attempt-[0-9a-f]{8}',plan['attempt'])
attempt=root/'execution'/plan['attempt']
out=attempt/'out'
evidence=out/'evidence'
states=attempt/'states'
original=states/'original'
clone=states/'clone'
dock=['docker','--host=unix:///var/run/docker.sock']
image=plan['image']
assert re.fullmatch(r'sha256:[0-9a-f]{64}',image)
assert plan['runtime_memory_bytes']==3*1024**3
results=[]
os.umask(0o077)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(name,value):
    (out/name).write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')


def verify(label):
    report={'source':{},'stock_databases':{}}
    for kind in ['base','candidate']:
        expected=json.loads((root/'lab'/(kind+'-manifest.json')).read_text(encoding='utf-8'))
        source=root/'source'/kind
        actual={path.relative_to(source).as_posix():sha(path) for path in source.rglob('*') if path.is_file()}
        assert actual==expected['files'],kind
        report['source'][kind]={'revision':expected['revision'],'files':len(actual),'actual':actual}
    signature_dir=root/'signatures'
    expected=plan['stock_databases']
    names={path.name for path in signature_dir.iterdir() if path.name!='freshclam.dat'}
    assert names==set(expected),names
    for name,value in expected.items():
        path=signature_dir/name
        assert not path.is_symlink() and path.is_file()
        assert sha(path)==value['sha256'] and path.stat().st_size==value['bytes']
        report['stock_databases'][name]={'sha256':sha(path),'bytes':path.stat().st_size}
    for name,value in plan['scripts'].items():
        assert sha(root/'lab'/name)==value,name
    write('guards-'+label+'.json',report)


def inventory(directory):
    result={}
    for path in [directory,*sorted(directory.rglob('*'))]:
        info=path.lstat()
        assert stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode),str(path)
        name=path.relative_to(directory).as_posix()
        value={'kind':'dir' if path.is_dir() else 'file','uid':info.st_uid,'gid':info.st_gid,
               'mode':oct(stat.S_IMODE(info.st_mode)),'inode':info.st_ino,'device':info.st_dev}
        if path.is_file():value.update(bytes=info.st_size,sha256=sha(path))
        result[name]=value
    return result


def logical(tree):
    return {name:{key:value for key,value in row.items() if key not in ('inode','device')}
            for name,row in tree.items()}


def inspect(name):
    return json.loads(subprocess.check_output(dock+['inspect',name],text=True))[0]


def owned(value):
    assert value['Config']['Labels']['gks.pr55.execution']==plan['attempt']
    assert value['Config']['Labels']['gks.pr55.environment']==root.name


def audit(value,state):
    owned(value)
    host=value['HostConfig']
    assert value['Image']==image and value['Config']['User']=='1000:1000'
    assert host['NetworkMode']=='none' and host['ReadonlyRootfs'] is True
    assert host['Memory']==3*1024**3 and host['MemorySwap']==host['Memory']
    assert host['NanoCpus']==10**9 and host['PidsLimit']==128
    assert host['CapDrop']==['ALL'] and not host['CapAdd']
    assert 'no-new-privileges' in host['SecurityOpt'] and host['Privileged'] is False
    assert not host['PortBindings'] and not host['PublishAllPorts']
    assert host['Tmpfs']=={'/tmp':'rw,noexec,nosuid,size=128m,uid=1000,gid=1000'}
    assert {m['Destination']:(m['Source'],m['RW']) for m in value['Mounts']}=={
        '/source':(str(root/'source'),False),'/lab':(str(root/'lab'),False),
        '/var/lib/clamav':(str(root/'signatures'),False),'/out':(str(out),True),'/state':(str(state),True)}


def capacity(label):
    meminfo=Path('/proc/meminfo').read_text(encoding='utf-8')
    total=int(re.search(r'^MemTotal:\s+(\d+)',meminfo,re.M)[1])*1024
    available=int(re.search(r'^MemAvailable:\s+(\d+)',meminfo,re.M)[1])*1024
    free=shutil.disk_usage(root).free
    write('capacity-'+label+'.json',{'meminfo':meminfo,'memory_total_bytes':total,
          'memory_available_bytes':available,'runtime_cap_bytes':3*1024**3,
          'minimum_reserve_bytes':1024**3,'disk_free':free})
    assert total>=6*1024**3 and available>4*1024**3 and free>2*1024**3


def phase(label,kind,state,arguments,timeout):
    capacity(label)
    verify('before-'+label)
    name=root.name+'-'+plan['attempt']+'-'+label
    command=dock+['run','-d','--name',name,
        '--label','gks.pr55.environment='+root.name,'--label','gks.pr55.execution='+plan['attempt'],
        '--user','1000:1000','--network','none','--read-only','--memory','3g','--memory-swap','3g',
        '--cpus','1','--pids-limit','128','--cap-drop','ALL','--security-opt','no-new-privileges',
        '--tmpfs','/tmp:rw,noexec,nosuid,size=128m,uid=1000,gid=1000',
        '--mount',f'type=bind,src={root}/source,dst=/source,readonly',
        '--mount',f'type=bind,src={root}/lab,dst=/lab,readonly',
        '--mount',f'type=bind,src={root}/signatures,dst=/var/lib/clamav,readonly',
        '--mount',f'type=bind,src={out},dst=/out',
        '--mount',f'type=bind,src={state},dst=/state',
        '-w','/source/'+kind,'-e','PYTHONPATH=/source/'+kind,'-e','PYTHONDONTWRITEBYTECODE=1',
        '-e','FLASK_ENV=testing','-e','ANETBBS_TEST_RUNTIME_DIR=/state/runtime',
        '-e','CLAMSCAN_PATH=/usr/bin/clamscan','--entrypoint','python',image,*arguments]
    print(json.dumps({'event':'PHASE_START','phase':label,'state':str(state),'command':command}),flush=True)
    started=time.monotonic()
    timed_out=False
    created=False
    try:
        subprocess.run(command,check=True,capture_output=True,text=True,timeout=30)
        created=True
        initial=inspect(name)
        audit(initial,state)
        write(label+'-initial-inspect.json',initial)
        try:
            waited=subprocess.run(dock+['wait',name],capture_output=True,text=True,timeout=timeout,check=True)
            code=int(waited.stdout.strip())
        except subprocess.TimeoutExpired:
            timed_out=True
            owned(inspect(name))
            subprocess.run(dock+['kill','--signal','KILL',name],capture_output=True,check=True)
            code=int(subprocess.check_output(dock+['wait',name],text=True).strip())
        final=inspect(name)
        audit(final,state)
        write(label+'-final-inspect.json',final)
        with (out/(label+'.log')).open('wb') as stream:
            subprocess.run(dock+['logs',name],stdout=stream,stderr=subprocess.STDOUT,check=True)
        result=dict(phase=label,command=command,state_directory=str(state),exit_code=code,timeout=timed_out,
                    initial_state=initial['State'],final_state=final['State'],seconds=time.monotonic()-started)
        results.append(result)
        write('phase-results.json',results)
        print(json.dumps({'event':'PHASE_DONE','phase':label,'exit':code,'timeout':timed_out,
                          'oom':final['State']['OOMKilled'],'seconds':result['seconds']}),flush=True)
        assert code==0 and not timed_out and not final['State']['OOMKilled'],label
        assert final['State']['Status']=='exited' and final['State']['Pid']==0 and not final['State']['Running']
        verify('after-'+label)
    finally:
        query=subprocess.run(dock+['inspect',name],capture_output=True,text=True)
        if query.returncode==0:
            current=json.loads(query.stdout)[0]
            owned(current)
            if current['State']['Running']:
                subprocess.run(dock+['kill','--signal','KILL',name],check=True,capture_output=True)
                subprocess.run(dock+['wait',name],check=True,capture_output=True,timeout=30)
            if not (out/(label+'-final-inspect.json')).exists():
                write(label+'-aborted-inspect.json',inspect(name))
            if not (out/(label+'.log')).exists():
                with (out/(label+'.log')).open('wb') as stream:
                    subprocess.run(dock+['logs',name],stdout=stream,stderr=subprocess.STDOUT,check=True)
            subprocess.run(dock+['rm',name],check=True,capture_output=True)


assert stat.S_IMODE(root.stat().st_mode)==0o700 and root.stat().st_uid==0
attempt.mkdir(parents=True)
out.mkdir()
evidence.mkdir()
states.mkdir()
original.mkdir()
for path in [out,evidence,original]:
    os.chown(path,1000,1000)
    path.chmod(0o700)
for directory in [root/'source',root/'lab',root/'signatures']:
    directory.chmod(0o755)
    for path in directory.rglob('*'):
        assert not path.is_symlink(),str(path)
        if path.is_dir():path.chmod(0o755)
        elif path.is_file():path.chmod(0o755 if path.stat().st_mode&0o111 else 0o644)
success=False
failure=None
try:
    meminfo=Path('/proc/meminfo').read_text(encoding='utf-8')
    available=int(re.search(r'^MemAvailable:\s+(\d+)',meminfo,re.M)[1])*1024
    disk=shutil.disk_usage(root).free
    write('capacity-before.json',{'meminfo':meminfo,'disk_free':disk})
    assert available>4*1024**3 and disk>2*1024**3
    assert int(re.search(r'^MemTotal:\s+(\d+)',meminfo,re.M)[1])*1024>=6*1024**3
    verify('initial')
    phase('seed','base',original,['/lab/app_phase.py','seed','--source','/source/base',
        '--manifest','/lab/base-manifest.json','--state','/state','--evidence','/out/evidence'],180)
    phase('capture-original','base',original,['/lab/migration_phase.py','capture',
        '--state','/state','--evidence','/out/evidence'],90)
    frozen=inventory(original)
    write('original-stopped-inventory.json',frozen)
    clone.mkdir()
    subprocess.run(['cp','-a','--',str(original)+'/.',str(clone)],check=True)
    copied=inventory(clone)
    assert logical(copied)==logical(frozen)
    assert all(copied[name]['inode']!=row['inode'] or copied[name]['device']!=row['device']
               for name,row in frozen.items() if row['kind']=='file')
    write('cold-copy-proof.json',{'original':str(original),'clone':str(clone),'method':'cp -a original/. clone',
        'seed_exit_zero_before_copy':results[0]['exit_code']==0,'capture_exit_zero_before_copy':results[1]['exit_code']==0,
        'same_contents_ownership_modes':True,'all_file_inodes_separate':True,
        'original_inventory':frozen,'clone_inventory':copied})
    phase('migrate-clone','candidate',clone,['/lab/migration_phase.py','migrate','--source','/source/candidate',
        '--manifest','/lab/candidate-manifest.json','--state','/state','--evidence','/out/evidence'],180)
    phase('accept-clone','candidate',clone,['/lab/app_phase.py','accept','--source','/source/candidate',
        '--manifest','/lab/candidate-manifest.json','--state','/state','--evidence','/out/evidence',
        '--scanner','/usr/bin/clamscan','--scan-timeout','180'],1100)
    after=inventory(original)
    assert frozen==after,'Original state changed after clone phases'
    write('original-after-clone-phases.json',after)
    for name in ['seed-result.json','migration-result.json','acceptance-result.json']:
        assert json.loads((evidence/name).read_text(encoding='utf-8'))['status']=='PASS',name
    verify('final')
    success=True
except Exception as error:
    failure={'type':type(error).__name__,'message':str(error)}
    print(json.dumps({'event':'EXECUTION_FAILED','error':failure}),flush=True)
finally:
    remaining=subprocess.check_output(dock+['ps','-a','--filter','label=gks.pr55.execution='+plan['attempt'],
                                         '--format','{{.Names}}'],text=True).strip()
    assert not remaining,remaining
    write('execution-receipt.json',{'result':'PASS' if success else 'FAIL','plan':plan,'phases':results,
        'error':failure,'remaining_owned_containers':[],'production_contacted':False,
        'original_state':str(original),'clone_state':str(clone),'samples_exported':False,
        'same_guest_state_mount':'/state','original_never_mounted_in_candidate':True})
    with tarfile.open(attempt/'execution-evidence.tar.gz','w:gz') as stream:
        for path in sorted(out.rglob('*')):
            if path.is_file() and 'private' not in path.relative_to(out).parts:
                stream.add(path,arcname=path.relative_to(out).as_posix())
print(json.dumps({'event':'EXECUTION_COMPLETE','result':'PASS' if success else 'FAIL',
                  'archive':str(attempt/'execution-evidence.tar.gz')}),flush=True)
raise SystemExit(0 if success else 1)
