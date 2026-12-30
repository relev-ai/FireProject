from pathlib import Path
import subprocess
import pytest
from fastapi.testclient import TestClient
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry
from fireproject.service import ProjectService

ADMIN={'Authorization':'Bearer admin-secret'}

def test_project_description_migration_and_overview(tmp_path):
    root=tmp_path/'projects';root.mkdir()
    state=tmp_path/'state'
    reg=ProjectRegistry(root,state)
    p=reg.create_project('alpha','Alpha','alpha',True,description='Servicio de pruebas')
    assert p['description']=='Servicio de pruebas'
    folder=root/'alpha';(folder/'src').mkdir();(folder/'src'/'a.py').write_text('print(1)\n')
    (folder/'.git').mkdir();(folder/'.git'/'fake').write_bytes(b'abc')
    overview=reg.project_overview('alpha')
    assert overview['files']['file_count']==1
    assert overview['files']['directory_count']==1
    assert overview['files']['total_bytes']==9
    assert overview['files']['last_modified_at']
    assert not overview['git']['is_repository']
    reg.update_project('alpha', description='Nuevo propósito')
    assert ProjectRegistry(root,state).get_project('alpha')['description']=='Nuevo propósito'
    with TestClient(create_management_app(reg,'admin-secret')) as c:
        assert c.get('/admin/api/v1/projects/alpha/overview').status_code==401
        assert c.get('/admin/api/v1/projects/alpha/overview',headers=ADMIN).json()['files']['file_count']==1
        assert c.post('/admin/api/v1/projects/alpha/git/refresh',headers=ADMIN).status_code==400
        schema=c.get('/openapi.json').json()
        assert '/admin/api/v1/projects/{project_id}/overview' in schema['paths']

def test_description_migration_existing_database(tmp_path):
    import sqlite3
    root=tmp_path/'projects';root.mkdir();state=tmp_path/'state';state.mkdir()
    with sqlite3.connect(state/'registry.sqlite3') as db:
        db.execute('CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, relative_path TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)')
        db.execute("INSERT INTO projects VALUES ('alpha','Old','alpha',1,'now','now')")
    (root/'alpha').mkdir()
    reg=ProjectRegistry(root,state)
    assert reg.get_project('alpha')['description']==''
    assert reg.update_project('alpha',description='Migrado')['description']=='Migrado'

def test_git_tracking_local_and_remote_opt_in(tmp_path):
    root=tmp_path/'projects';root.mkdir();r=root/'alpha';r.mkdir()
    state=tmp_path/'state';reg=ProjectRegistry(root,state)
    reg.create_project('alpha','Alpha','alpha')
    def git(*args):
        return subprocess.run(['git','-C',str(r),*args],capture_output=True,check=True)
    git('init','-q');git('config','user.email','test@example.com');git('config','user.name','test')
    (r/'README.md').write_text('test')
    git('add','README.md');git('commit','-qm','first')
    g=reg.project_overview('alpha')['git']
    assert g['is_repository'] and g['remote_checked'] is False
    assert g['sync_status']=='unknown'
    assert not g['has_origin']

@pytest.mark.asyncio
async def test_retention_keeps_latest_terminal_and_active(tmp_path):
    project=tmp_path/'project';project.mkdir()
    svc=ProjectService(project,tmp_path/'state.sqlite3',{'python'},max_job_history=2)
    svc.create_pipeline('id: one\nsteps:\n  - id: echo\n    run: python\n    args: ["-c", "print(1)"]\n')
    for i in range(5):
        job=svc.run_pipeline('one')
        await svc.wait_job(job['id'],10)
    finished=svc.list_jobs(100)['jobs']
    assert len(finished)==5
    assert all(j['status']=='succeeded' for j in finished)
    assert len(ProjectService(project,tmp_path/'state.sqlite3',{'python'},max_job_history=2).list_jobs()['jobs'])==5
