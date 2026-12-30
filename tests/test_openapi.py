"""Ensure the HTTP contract remains self-contained and matches real responses."""
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from fireproject import ProjectService, create_app


def test_every_endpoint_has_documentation_and_models():
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        (base / 'project').mkdir()
        app = create_app(ProjectService(base / 'project', base / 'state.sqlite3', {'python'}))
        schema = app.openapi()
        assert 'File versions and optimistic concurrency' in schema['info']['description']
        for path, methods in schema['paths'].items():
            for method, operation in methods.items():
                assert operation['summary'], (method, path)
                assert len(operation['description']) > 70, (method, path)
                assert '200' in operation['responses'] or '201' in operation['responses'] or '202' in operation['responses']
                success_code = next(code for code in ('200', '201', '202') if code in operation['responses'])
                assert 'schema' in operation['responses'][success_code]['content']['application/json']
        assert len(schema['paths']) >= 20


def test_responses_validate_against_documented_contract():
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        (base / 'project').mkdir()
        client = TestClient(create_app(ProjectService(base / 'project', base / 'db.sqlite3', {'python'})))
        assert client.get('/api/v1/project').status_code == 200
        assert client.get('/api/v1/tree').status_code == 200
        r = client.patch('/api/v1/files/content', json={'path':'app.py','expected_version':0,'content':'print(1)\n'})
        assert r.status_code == 200, r.text
        assert r.json()['version'] == 1
        assert client.get('/api/v1/files/content',params={'path':'app.py'}).status_code == 200
        assert client.get('/api/v1/files/metadata',params={'path':'app.py'}).status_code == 200
        assert client.get('/api/v1/files/history',params={'path':'app.py'}).status_code == 200
        assert client.get('/api/v1/changes').status_code == 200
        assert client.get('/api/v1/files/diff',params={'path':'app.py','from_version':1,'to_version':1}).status_code == 200
        conflict = client.patch('/api/v1/files/content', json={'path':'app.py','expected_version':0,'content':'nope'})
        assert conflict.status_code == 409
        assert conflict.json()['current_version'] == 1
        yaml = 'id: example\nsteps:\n  - id: first\n    run: python\n    args: ["-c", "print(42)"]\n'
        assert client.post('/api/v1/pipelines',json={'yaml':yaml}).status_code == 201
        assert client.get('/api/v1/pipelines').status_code == 200
        assert client.get('/api/v1/pipelines/example').status_code == 200
        with client:
            response=client.post('/api/v1/pipelines/example/runs',json={'inputs':{}})
            assert response.status_code == 202, response.text
            job_id=response.json()['id']
            result=client.get(f'/api/v1/jobs/{job_id}/wait',params={'timeout_seconds':10})
            assert result.status_code == 200, result.text
            assert result.json()['status'] == 'succeeded'
            assert client.get('/api/v1/jobs').status_code == 200
            assert client.delete(f'/api/v1/jobs/{job_id}').status_code == 403
