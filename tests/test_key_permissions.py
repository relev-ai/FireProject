from fastapi.testclient import TestClient
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry

ADMIN = {'Authorization': 'Bearer admin-secret'}
YAML = 'id: sample\nsteps:\n  - id: hello\n    run: python\n    args: ["-c", "print(123)"]\n'


def test_integration_key_limited_to_pipeline_read_run_and_job_reads(tmp_path):
    root = tmp_path / 'root'; root.mkdir()
    reg = ProjectRegistry(root, tmp_path / 'state', {'python'})
    with TestClient(create_management_app(reg, 'admin-secret')) as client:
        assert client.post('/admin/api/v1/projects', headers=ADMIN, json={'id':'alpha','name':'P','path':'alpha','create_directory':True}).status_code == 201
        perms = ['pipelines:list', 'pipelines:read', 'pipelines:run', 'jobs:read']
        issue = client.post('/admin/api/v1/projects/alpha/keys', headers=ADMIN, json={'name':'integration', 'permissions':perms})
        assert issue.status_code == 201, issue.text
        token = {'Authorization': 'Bearer '+issue.json()['api_key']}
        assert issue.json()['permissions'] == sorted(perms)
        assert client.post('/admin/api/v1/projects/alpha/pipelines', headers=ADMIN, json={'yaml':YAML}).status_code == 201
        assert client.get('/api/v1/pipelines', headers=token).status_code == 200
        assert client.get('/api/v1/pipelines/sample', headers=token).status_code == 200
        assert client.post('/api/v1/pipelines', headers=token, json={'yaml':YAML}).status_code == 403
        assert client.put('/api/v1/pipelines', headers=token, json={'yaml':YAML}).status_code == 403
        assert client.delete('/api/v1/pipelines/sample', headers=token).status_code == 403
        job = client.post('/api/v1/pipelines/sample/runs', headers=token, json={'inputs':{}})
        assert job.status_code == 202, job.text
        jid = job.json()['id']
        assert client.get('/api/v1/jobs', headers=token).status_code == 200
        assert client.get(f'/api/v1/jobs/{jid}/wait', headers=token).status_code == 200
        assert client.post(f'/api/v1/jobs/{jid}/cancel', headers=token).status_code == 403
        assert client.delete(f'/api/v1/jobs/{jid}', headers=token).status_code == 403
        listed = client.get('/admin/api/v1/projects/alpha/keys', headers=ADMIN).json()['keys']
        assert listed[0]['permissions'] == sorted(perms)
        assert client.get('/admin/api/v1/projects', headers=token).status_code == 401


def test_scopes_empty_and_invalid_rejected_and_legacy_kept(tmp_path):
    root = tmp_path / 'root'; root.mkdir()
    reg = ProjectRegistry(root, tmp_path / 'state', {'python'})
    with TestClient(create_management_app(reg, 'admin-secret')) as client:
        client.post('/admin/api/v1/projects', headers=ADMIN, json={'id':'alpha','name':'P','path':'alpha','create_directory':True})
        deny = client.post('/admin/api/v1/projects/alpha/keys', headers=ADMIN, json={'name':'empty', 'permissions':[]})
        assert deny.status_code == 201
        token = {'Authorization':'Bearer '+deny.json()['api_key']}
        assert client.get('/api/v1/pipelines', headers=token).status_code == 403
        assert client.get('/api/v1/jobs', headers=token).status_code == 403
        assert client.get('/api/v1/project', headers=token).status_code == 200
        assert client.post('/admin/api/v1/projects/alpha/keys', headers=ADMIN, json={'name':'bad','permissions':['pipelines:admin']}).status_code == 400
        legacy = client.post('/admin/api/v1/projects/alpha/keys', headers=ADMIN, json={'name':'legacy'})
        assert legacy.json()['permissions'] is None
        legacy_auth = {'Authorization': 'Bearer '+legacy.json()['api_key']}
        assert client.post('/api/v1/pipelines', headers=legacy_auth, json={'yaml':YAML}).status_code == 201
        assert client.get('/api/v1/pipelines', headers=legacy_auth).status_code == 200
