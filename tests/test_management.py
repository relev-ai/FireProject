from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry

@pytest.fixture
def client(tmp_path):
    base=tmp_path/'projects';base.mkdir()
    registry=ProjectRegistry(base,tmp_path/'state', {'python'})
    with TestClient(create_management_app(registry,'admin-secret')) as http:
        yield http

ADMIN={'Authorization':'Bearer admin-secret'}
def create(client,id='alpha',path='alpha'):
    return client.post('/admin/api/v1/projects', headers=ADMIN,json={'id':id,'name':id,'path':path,'create_directory':True})

def new_key(client,id):
    r=client.post(f'/admin/api/v1/projects/{id}/keys', headers=ADMIN,json={'name':'node-a'})
    assert r.status_code==201,r.text
    return r.json()['api_key']

def test_admin_scope_and_file_isolation(client):
    assert client.get('/admin/api/v1/projects').status_code==401
    assert client.post('/admin/api/v1/projects',json={'id':'alpha','name':'A','path':'alpha'}).status_code==401
    assert create(client).status_code==201
    assert create(client,'beta','beta').status_code==201
    a=new_key(client,'alpha');b=new_key(client,'beta')
    ra=client.patch('/api/v1/files/content',headers={'Authorization':'Bearer '+a},json={'path':'file.py','expected_version':0,'content':'alpha'})
    assert ra.status_code==200,ra.text
    rb=client.get('/api/v1/files/content',headers={'Authorization':'Bearer '+b},params={'path':'file.py'})
    assert rb.status_code==404,rb.text
    assert client.get('/api/v1/files/content',params={'path':'file.py'}).status_code==401
    assert client.get('/api/v1/project',headers={'Authorization':'Bearer '+b}).json()['name']=='beta'
    assert client.get('/admin/api/v1/projects',headers={'Authorization':'Bearer '+a}).status_code==401
    keys=client.get('/admin/api/v1/projects/alpha/keys',headers=ADMIN).json()['keys']
    assert a not in str(keys)
    assert client.delete('/admin/api/v1/projects/alpha/keys/'+keys[0]['id'],headers=ADMIN).status_code==200
    assert client.get('/api/v1/project',headers={'Authorization':'Bearer '+a}).status_code==401
    assert client.get('/api/v1/project',headers={'Authorization':'Bearer '+b}).status_code==200


def test_projects_disabled_and_paths(client):
    assert client.post('/admin/api/v1/projects',headers=ADMIN,json={'id':'oops','name':'oops','path':'../escape','create_directory':True}).status_code==400
    assert create(client).status_code==201
    assert create(client,'beta','alpha/other').status_code==409
    key=new_key(client,'alpha')
    assert client.patch('/admin/api/v1/projects/alpha',headers=ADMIN,json={'enabled':False}).status_code==200
    assert client.get('/api/v1/tree',headers={'Authorization':'Bearer '+key}).status_code==401
    assert client.patch('/admin/api/v1/projects/alpha',headers=ADMIN,json={'enabled':True}).status_code==200
    assert client.get('/api/v1/tree',headers={'Authorization':'Bearer '+key}).status_code==200
    assert client.delete('/admin/api/v1/projects/alpha',headers=ADMIN).json()['files_preserved']
    assert client.get('/api/v1/tree',headers={'Authorization':'Bearer '+key}).status_code==401


def test_openapi_and_frontend(client):
    schema=client.get('/openapi.json').json()
    assert len(schema['paths'])>=20
    assert 'ProjectBearer' in schema['components']['securitySchemes']
    assert schema['paths']['/api/v1/files/content']['patch']['security']==[{'ProjectBearer':[]}]
    assert schema['paths']['/admin/api/v1/projects']['get']['security']==[{'AdminBearer':[]}]
    assert client.get('/admin').status_code==200
    assert client.get('/admin/app.js').status_code==200
    assert client.get('/admin/app.css').status_code==200


def test_project_pipeline_job_isolation(client):
    create(client);create(client,'beta','beta')
    a=new_key(client,'alpha');b=new_key(client,'beta')
    y='id: test\nsteps:\n  - id: one\n    run: python\n    args: ["-c", "print(42)"]\n'
    assert client.post('/api/v1/pipelines',headers={'Authorization':'Bearer '+a},json={'yaml':y}).status_code==201
    assert client.get('/api/v1/pipelines/test',headers={'Authorization':'Bearer '+b}).status_code==404
    r=client.post('/api/v1/pipelines/test/runs',headers={'Authorization':'Bearer '+a},json={'inputs':{}})
    assert r.status_code==202,r.text
    jobid=r.json()['id']
    assert client.get(f'/api/v1/jobs/{jobid}',headers={'Authorization':'Bearer '+b}).status_code==404
    r=client.get(f'/api/v1/jobs/{jobid}/wait',headers={'Authorization':'Bearer '+a},params={'timeout_seconds':10})
    assert r.status_code==200,r.text
    assert r.json()['status']=='succeeded',r.text


def test_legacy_header_rejected_and_credentials_scoped(client):
    assert create(client).status_code == 201
    key = new_key(client, 'alpha')
    assert client.get('/api/v1/project', headers={'X-API-Key': key}).status_code == 401
    assert client.get('/api/v1/project', headers={'Authorization': 'Bearer admin-secret'}).status_code == 401
    assert client.get('/admin/api/v1/projects', headers={'Authorization': 'Bearer '+key}).status_code == 401
    assert client.get('/api/v1/project', headers={'Authorization': 'Bearer '+key}).status_code == 200
    schema = client.get('/openapi.json').json()
    assert schema['components']['securitySchemes']['ProjectBearer']['scheme'] == 'bearer'
    assert schema['paths']['/api/v1/project']['get']['security'] == [{'ProjectBearer': []}]


def test_admin_jobs_websocket_requires_admin_and_streams_changes(client):
    assert create(client).status_code == 201
    with client.websocket_connect('/admin/ws/jobs/alpha') as ws:
        ws.send_json({'token': 'wrong'})
        # Unauthorized sockets are closed by the server.
        try:
            ws.receive_json()
            assert False, 'unauthorized websocket should close'
        except Exception:
            pass
    with client.websocket_connect('/admin/ws/jobs/alpha') as ws:
        ws.send_json({'token': 'admin-secret'})
        event = ws.receive_json()
        assert event['type'] == 'jobs.changed'
        assert event['jobs'] == []
