import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from fireproject import ProjectService
from fireproject.errors import InvalidOperation
from fireproject.pipelines import validate_pipeline
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry


def test_graph_validation_and_cycles():
    yaml_text = '''id: graph
steps:
  - id: last
    run: python
    args: [--version]
    depends_on: [first]
  - id: first
    run: python
    args: [--version]
    depends_on: []
'''
    assert [x['id'] for x in validate_pipeline(yaml_text)['steps']] == ['first', 'last']
    with pytest.raises(InvalidOperation, match='Circular'):
        validate_pipeline(yaml_text.replace('depends_on: []', 'depends_on: [last]'))


@pytest.mark.asyncio
async def test_target_run_executes_only_dependencies(tmp_path):
    root = tmp_path / 'project';root.mkdir()
    service=ProjectService(root,tmp_path/'history.sqlite')
    service.create_pipeline('''id: targets
steps:
  - id: unrelated
    run: python
    args: ["-c", "print('other')"]
    depends_on: []
  - id: first
    run: python
    args: ["-c", "print('first')"]
    depends_on: []
  - id: second
    run: python
    args: ["-c", "print('second')"]
    depends_on: [first]
''')
    job = service.run_pipeline('targets',target_step='second')
    done = await service.wait_job(job['id'])
    assert done['status'] == 'succeeded', done
    assert set(done['steps']) == {'first','second'}
    meta=service.list_pipelines()['pipelines'][0]
    assert meta['step_count'] == 3 and meta['last_accessed_at']


def test_admin_version_and_terminal_flag(tmp_path,monkeypatch):
    monkeypatch.delenv('FIREPROJECT_ENABLE_TERMINAL',raising=False)
    root=tmp_path/'projects';root.mkdir()
    app=create_management_app(ProjectRegistry(root,tmp_path/'state'), 'test-admin')
    with TestClient(app) as client:
        headers={'Authorization':'Bearer test-admin'}
        info=client.get('/admin/api/v1/server',headers=headers)
        assert info.status_code==200
        assert info.json()['name']=='FireProject'
        assert info.json()['terminal_enabled'] is False
        assert client.get('/admin/studio.js').status_code==200
        assert client.get('/admin').status_code==200
        assert client.get('/admin/api/v1/server').status_code==401

@pytest.mark.asyncio
async def test_current_step_and_history_migration(tmp_path):
    import sqlite3
    project=tmp_path/'source'; project.mkdir()
    database=tmp_path/'older.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE pipelines(id TEXT PRIMARY KEY,yaml TEXT,created_at TEXT,updated_at TEXT)')
        db.execute('CREATE TABLE jobs(id TEXT PRIMARY KEY,pipeline_id TEXT,pipeline_yaml TEXT,status TEXT,inputs_json TEXT,results_json TEXT,error TEXT,created_at TEXT,started_at TEXT,finished_at TEXT)')
    svc=ProjectService(project,database)
    with sqlite3.connect(database) as db:
        assert 'last_accessed_at' in [row[1] for row in db.execute('PRAGMA table_info(pipelines)')]
        assert 'current_step' in [row[1] for row in db.execute('PRAGMA table_info(jobs)')]
    svc.create_pipeline('id: okay\nsteps:\n  - id: one\n    run: python\n    args: ["--version"]\n')
    started=svc.run_pipeline('okay')
    final=await svc.wait_job(started['id'])
    assert final['current_step'] is None and final['status']=='succeeded'
