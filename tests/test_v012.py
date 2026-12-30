"""Workspace v0.12 regression coverage: audit immutability and IDE file operations."""
import base64
import sys
import pytest
from fastapi.testclient import TestClient
from fireproject import ProjectService, ProjectRegistry, create_management_app, create_app
from fireproject.errors import Forbidden, VersionConflict


def test_ide_upload_restore_search_and_protection(tmp_path):
    path = tmp_path / 'repo'; path.mkdir()
    svc = ProjectService(path, tmp_path / 's.db')
    assert svc.write_file('a.py',0,'print("old")\n')['version'] == 1
    assert svc.write_file('a.py',1,'print("new")\n')['version'] == 2
    assert svc.restore_file('a.py',1,2)['version'] == 3
    assert svc.read_file('a.py')['content'] == 'print("old")\n'
    assert svc.file_history('a.py')['current_version'] == 3
    assert svc.search_files('print')['matches'][0]['line'] == 1
    assert svc.search_files('print\\(',regex=True)['matches']
    assert svc.upload_file('image.png',0,b'\x89PNG\x00')['version'] == 1
    assert base64.b64decode(svc.read_binary('image.png')['base64']) == b'\x89PNG\x00'
    with pytest.raises(VersionConflict): svc.restore_file('a.py',1,1)
    svc.set_protection('a.py',True)
    with pytest.raises(Forbidden): svc.restore_file('a.py',1,3)
    with pytest.raises(Forbidden): svc.upload_file('a.py',3,b'no')


def test_admin_ide_endpoints_and_logo(tmp_path):
    root=tmp_path/'projects';root.mkdir()
    reg=ProjectRegistry(root,tmp_path/'state')
    with TestClient(create_management_app(reg,'secret')) as client:
        headers={'Authorization':'Bearer secret'}
        r=client.post('/admin/api/v1/projects',json={'id':'aa','name':'A','path':'aa','create_directory':True},headers=headers)
        assert r.status_code==201,r.text
        base='/admin/api/v1/projects/aa'
        assert client.get('/admin/mark.svg').status_code==200
        assert client.get(base+'/files/search',params={'q':'hello'},headers=headers).status_code==200
        payload=base64.b64encode(b'hello world').decode()
        up=client.post(base+'/files/upload',json={'path':'note.txt','base64':payload,'expected_version':0},headers=headers)
        assert up.status_code==200,up.text
        assert client.get(base+'/files/search',params={'q':'hello'},headers=headers).json()['matches'][0]['path']=='note.txt'
        assert client.post(base+'/files/restore',json={'path':'note.txt','version':1,'expected_version':1},headers=headers).status_code==200
        assert client.get(base+'/files/binary',params={'path':'note.txt'},headers=headers).json()['base64']==payload
        assert client.post(base+'/files/upload',json={'path':'big.bin','expected_version':0,'base64':'A'*(9*1024*1024)},headers=headers).status_code==400
        assert client.get(base+'/files/binary',params={'path':'note.txt'}).status_code==401
        assert client.get('/openapi.json').status_code==200


@pytest.mark.asyncio
async def test_audit_invocation_and_no_delete(tmp_path):
    root=tmp_path/'repo';root.mkdir()
    svc=ProjectService(root,tmp_path/'db.sqlite3',max_job_history=1)
    svc.create_pipeline(f'''id: audit
steps:
  - id: first
    run: {sys.executable}
    args: ["-c", "print('ok')"]
''')
    ids=[]
    for i in range(3):
        job=svc.run_pipeline('audit')
        done=await svc.wait_job(job['id'],10)
        assert done['status']=='succeeded', done
        call=done['steps']['first']['invocation']
        assert call['kind']=='executable'
        assert call['argv'][0]==sys.executable
        assert "print('ok')" in call['argv']
        ids.append(job['id'])
    assert len(svc.list_jobs(200)['jobs'])==3
    for id in ids:
        assert svc.get_job(id)['status']=='succeeded'
        with pytest.raises(Forbidden): svc.delete_job(id)
    with TestClient(create_app(svc)) as client:
        assert client.delete(f'/api/v1/jobs/{ids[0]}').status_code==403
        result=client.get(f'/api/v1/jobs/{ids[0]}')
        assert result.status_code==200
        assert result.json()['steps']['first']['invocation']['argv'][0]==sys.executable
