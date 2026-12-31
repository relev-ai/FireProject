from fastapi.testclient import TestClient
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry

ADMIN = {'Authorization': 'Bearer admin-secret'}
YAML = '''id: smoke
steps:
  - id: check
    run: python
    args: ['-c', 'print(123)']
'''


def test_console_end_to_end(tmp_path):
    root = tmp_path / 'projects'
    root.mkdir()
    registry = ProjectRegistry(root, tmp_path / 'state', {'python'})
    with TestClient(create_management_app(registry, 'admin-secret')) as client:
        for pid in ('alpha', 'beta'):
            response = client.post('/admin/api/v1/projects', headers=ADMIN,
                json={'id': pid, 'name': pid, 'path': pid, 'create_directory': True})
            assert response.status_code == 201, response.text

        path = '/admin/api/v1/projects/alpha'
        assert client.get(path + '/pipelines').status_code == 401
        assert client.get(path + '/pipelines', headers=ADMIN).json() == {'pipelines': []}
        assert client.post(path + '/pipelines', headers=ADMIN, json={'yaml': YAML}).status_code == 201
        assert client.get(path + '/pipelines/smoke', headers=ADMIN).json()['yaml'] == YAML
        assert client.get('/admin/api/v1/projects/beta/pipelines/smoke', headers=ADMIN).status_code == 404
        assert client.put(path + '/pipelines', headers=ADMIN, json={'yaml': YAML}).status_code == 200

        launched = client.post(path + '/pipelines/smoke/runs', headers=ADMIN, json={'inputs': {}})
        assert launched.status_code == 202, launched.text
        job_id = launched.json()['id']
        assert client.get('/admin/api/v1/projects/beta/jobs/' + job_id, headers=ADMIN).status_code == 404
        waited = client.get(path + '/jobs/' + job_id + '/wait', headers=ADMIN, params={'timeout_seconds': 10})
        assert waited.status_code == 200, waited.text
        assert waited.json()['status'] == 'succeeded', waited.text
        assert '123' in waited.json()['steps']['check']['stdout']
        assert client.get(path + '/jobs', headers=ADMIN).json()['jobs'][0]['id'] == job_id
        assert client.delete(path + '/jobs/' + job_id, headers=ADMIN).status_code == 403
        assert client.delete(path + '/pipelines/smoke', headers=ADMIN).status_code == 200
        assert client.get(path + '/pipelines/smoke', headers=ADMIN).status_code == 404

        schema = client.get('/openapi.json').json()
        assert schema['paths']['/admin/api/v1/projects/{project_id}/pipelines']['put']['security'] == [{'AdminBearer': []}]
        assert 'Runs' in client.get('/admin').text and 'pipeline-modal' in client.get('/admin').text
        script = client.get('/admin/app.js').text
        assert 'loadJobs' in script and 'loadPipelines' in script


def test_console_cancel(tmp_path):
    root = tmp_path / 'projects'; root.mkdir()
    registry = ProjectRegistry(root, tmp_path / 'state', {'python'})
    with TestClient(create_management_app(registry, 'admin-secret')) as client:
        client.post('/admin/api/v1/projects', headers=ADMIN,
                    json={'id':'alpha','name':'Alpha','path':'alpha','create_directory':True})
        base='/admin/api/v1/projects/alpha'
        client.post(base+'/pipelines', headers=ADMIN, json={'yaml': '''id: slow
steps:
  - id: sleep
    run: python
    args: ['-c', 'import time; time.sleep(10)']
'''})
        r=client.post(base+'/pipelines/slow/runs',headers=ADMIN,json={'inputs':{}})
        assert r.status_code == 202, r.text
        jobid=r.json()['id']
        r=client.post(base+'/jobs/'+jobid+'/cancel', headers=ADMIN)
        assert r.status_code == 200,r.text
        waited=client.get(base+'/jobs/'+jobid+'/wait', headers=ADMIN, params={'timeout_seconds': 5})
        assert waited.status_code == 200
        assert waited.json()['status'] == 'cancelled', waited.text


def test_visual_builder_validation_endpoint(tmp_path):
    root=tmp_path/'projects';root.mkdir()
    registry=ProjectRegistry(root,tmp_path/'state',{'python'})
    with TestClient(create_management_app(registry,'admin-secret')) as client:
        client.post('/admin/api/v1/projects', headers=ADMIN, json={'id':'alpha','name':'Alpha','path':'alpha','create_directory':True})
        endpoint='/admin/api/v1/projects/alpha/pipelines/validate'
        assert client.post(endpoint,json={'yaml':YAML}).status_code==401
        result=client.post(endpoint,headers=ADMIN,json={'yaml':YAML})
        assert result.status_code==200,result.text
        assert result.json()['definition']['steps'][0]['id']=='check'
        assert client.get('/admin/api/v1/projects/alpha/pipelines',headers=ADMIN).json()['pipelines']==[]
        bad=client.post(endpoint,headers=ADMIN,json={'yaml':'id: test\nsteps: []\n'})
        assert bad.status_code==400,bad.text
        page=client.get('/admin').text
        assert 'CONSTRUCTOR DE PIPELINES' in page and 'builder-steps' in page


def test_terminal_frontend_streams_keystrokes_and_supports_clipboard_shortcuts():
    from pathlib import Path

    static = Path(__file__).parents[1] / 'fireproject' / 'static'
    studio = (static / 'studio.js').read_text()
    html = (static / 'admin.html').read_text()

    # Characters are streamed into Bash as typed, so completion applies to
    # the current command line instead of an empty prompt.
    assert "addEventListener('input',e=>{const value=e.target.value;if(value){terminalSend(value);e.target.value='';}})" in studio
    assert "terminalSend('\\t')" in studio
    assert "terminalSend('\\x03')" in studio
    assert 'terminalCopySelection()' in studio
    assert "document.execCommand('copy')" in studio
    assert 'aria-label="Terminal output.' in html


def test_ui_strings_are_english():
    import pathlib, re
    root = pathlib.Path(__file__).resolve().parents[1] / "fireproject" / "static"
    es = re.compile(r"[áéíóúüñ¿¡]")
    html = (root / "admin.html").read_text(encoding="utf-8")
    assert '<html lang="en">' in html
    for name in ("admin.html", "admin.js", "studio.js", "workspace.js"):
        assert not es.search((root / name).read_text(encoding="utf-8")), name

