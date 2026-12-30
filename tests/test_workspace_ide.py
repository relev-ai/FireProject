from pathlib import Path
from fastapi.testclient import TestClient
from fireproject import ProjectService, create_app, ProjectRegistry, create_management_app


def test_workspace_directory_move_and_protections(tmp_path):
    root = tmp_path / 'code'
    root.mkdir()
    svc = ProjectService(root, tmp_path / 'state' / 'project.sqlite3')
    assert svc.create_directory('src')['created']
    assert svc.write_file('src/a.py', 0, 'print(1)')['version'] == 1
    assert svc.move_path('src/a.py', 'src/b.py')['moved']
    assert svc.read_file('src/b.py')['content'] == 'print(1)'
    assert svc.file_history('src/a.py')['changes'][-1]['operation'] == 'observed_delete'
    assert svc.copy_path('src/b.py', 'src/c.py')['copied']
    assert svc.read_file('src/c.py')['content'] == 'print(1)'
    svc.set_protection('src', True)
    assert svc.list_protections()['rules'][0]['recursive'] is True
    from fireproject.errors import Forbidden
    import pytest
    with pytest.raises(Forbidden):
        svc.write_file('src/b.py', 1, 'x')
    with pytest.raises(Forbidden):
        svc.delete_directory('src', recursive=True)
    with pytest.raises(Forbidden):
        svc.create_directory('src/new')
    svc.set_protection('src', False)
    svc.delete_directory('src', recursive=True)
    assert not (root/'src').exists()
    assert svc.file_history('src/b.py')['changes'][-1]['operation'] == 'observed_delete'


def test_workspace_admin_api_scoping_and_migration(tmp_path):
    root = tmp_path / 'projects'; root.mkdir()
    registry = ProjectRegistry(root, tmp_path / 'state')
    headers = {'Authorization':'Bearer admin'}
    with TestClient(create_management_app(registry, 'admin')) as client:
        for id in ('alpha','beta'):
            assert client.post('/admin/api/v1/projects', headers=headers, json={'id':id,'name':id,'path':id,'create_directory':True}).status_code==201
        a = '/admin/api/v1/projects/alpha'
        b = '/admin/api/v1/projects/beta'
        assert client.get(a+'/files').status_code==401
        assert client.post(a+'/directories',headers=headers,json={'path':'src'}).status_code==201
        assert client.patch(a+'/files/content',headers=headers,json={'path':'src/a.py','expected_version':0,'content':'hello'}).status_code==200
        assert client.get(a+'/files/content',headers=headers,params={'path':'src/a.py'}).json()['content']=='hello'
        assert client.get(b+'/files',headers=headers,params={'recursive':True}).json()['entries']==[]
        assert client.put(a+'/files/protections',headers=headers,json={'path':'src','read_only':True}).status_code==200
        assert client.patch(a+'/files/content',headers=headers,json={'path':'src/a.py','expected_version':1,'content':'bye'}).status_code==403
        assert client.get('/admin/workspace.js').status_code==200
        assert client.get('/openapi.json').status_code==200
    service = registry.project_service('alpha')
    assert service.files.is_protected('src/a.py')


def test_workspace_project_api_paths(tmp_path):
    root=tmp_path/'work';root.mkdir()
    app=create_app(ProjectService(root,tmp_path/'db.sqlite3'))
    with TestClient(app) as client:
        assert client.post('/api/v1/directories',json={'path':'foo'}).status_code==201
        assert client.post('/api/v1/files/move',json={'source':'foo','destination':'bar'}).status_code==200
        assert client.put('/api/v1/files/protections',json={'path':'bar','read_only':True}).status_code==200
        assert client.delete('/api/v1/directories',params={'path':'bar'}).status_code==403
        assert client.put('/api/v1/files/protections',json={'path':'bar','read_only':False}).status_code==200
        assert client.delete('/api/v1/directories',params={'path':'bar'}).status_code==200
