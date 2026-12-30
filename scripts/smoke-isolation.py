#!/usr/bin/env python3
"""Exercise two actual Firecracker VMs. Run only on an installed test host."""
import argparse
import json
import os
import urllib.request
import uuid

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--url',default='http://127.0.0.1:8202')
parser.add_argument('--packages', action='store_true', help='Install FFmpeg via APT and xz via conda-forge, then reboot')
args=parser.parse_args()
if not __debug__:
    parser.error('Do not disable assertions for this smoke test')
token=os.environ.get('FIREPROJECT_ADMIN_TOKEN')
if not token:
    parser.error('Set FIREPROJECT_ADMIN_TOKEN')
prefix='/admin/api/v1'
created=[]

def req(method,path,body=None):
    data=json.dumps(body).encode() if body is not None else None
    headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}
    with urllib.request.urlopen(urllib.request.Request(args.url.rstrip('/')+prefix+path,
            data=data,headers=headers,method=method),timeout=1900) as res:
        return json.load(res)

def install(project, template, inputs):
    job = req('POST', '/projects/'+project+'/pipelines/'+template+'/runs',
              {'inputs': inputs, 'wait_timeout_seconds': 1820})
    assert job['status']=='succeeded', job
    print(template, 'completed')

def run(project,script):
    path='/projects/'+project
    yaml='id: smoke\nsteps:\n  - id: check\n    run: python\n    args: ["-c", '+json.dumps(script)+']\n'
    req('PUT',path+'/pipelines',{'yaml':yaml})
    job=req('POST',path+'/pipelines/smoke/runs',{'inputs':{},'wait_timeout_seconds':60})
    assert job['status']=='succeeded',job
    return job['steps']['check']['stdout']

try:
    assert req('GET','/server')['runtime']=='firecracker','Not running isolated mode'
    for i in range(2):
        pid='smoke-'+uuid.uuid4().hex[:12]
        req('POST','/projects',{'id':pid,'name':pid,'path':pid,'create_directory':True,
            'network':'internet' if args.packages and i==0 else 'offline',
            'templates':['micromamba','ffmpeg'] if args.packages and i==0 else []})
        created.append(pid)
        result=req('POST','/projects/'+pid+'/vm/start')
        assert result['backend']=='firecracker' and result['state']=='running',result
    a,b=created
    sentinel=uuid.uuid4().hex
    run(a,"from pathlib import Path; Path('sentinel').write_text("+repr(sentinel)+"); print('written')")
    observed=run(b,"import os; from pathlib import Path; print(Path('sentinel').exists()); print(sorted(os.listdir('/sys/class/net')))")
    assert 'False' in observed and "['lo']" in observed,observed
    assert run(b,"import subprocess; print(subprocess.check_output(['micromamba','--version']).decode())").strip()
    if args.packages:
        install(a,'micromamba',{'entorno':'prueba','paquetes':'xz'})
        install(a,'ffmpeg',{})
        assert 'False' in run(b, "from pathlib import Path; print(Path('/usr/bin/ffmpeg').exists())")
    req('POST','/projects/'+a+'/vm/stop')
    if args.packages:
        req('PATCH','/projects/'+a,{'network':'offline'})
    req('POST','/projects/'+a+'/vm/start')
    observed=run(a,"from pathlib import Path; print(Path('sentinel').read_text())")
    assert sentinel in observed,observed
    if args.packages:
        run(a, "import os,subprocess; assert os.listdir('/sys/class/net') == ['lo']; subprocess.run(['/usr/bin/ffmpeg','-version'],check=True); subprocess.run(['micromamba','run','-n','prueba','xz','--version'],check=True)")
        print('APT and Micromamba installations persisted after disconnecting the network.')
    print('Verified separate disks, offline network and persistence across stop/start.')
finally:
    for pid in created:
        try: req('POST','/projects/'+pid+'/vm/stop')
        except Exception as exc: print('Could not stop',pid,type(exc).__name__)
    if created: print('Test projects and disks preserved for inspection:',', '.join(created))
