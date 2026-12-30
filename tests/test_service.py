import asyncio
import sys
import pytest
from fastapi.testclient import TestClient
from fireproject import ProjectService, create_app
from fireproject.errors import VersionConflict, InvalidOperation, Forbidden

@pytest.fixture
def svc(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    return ProjectService(root, tmp_path / 'state.sqlite', {sys.executable})

def test_create_edit_conflict_history(svc):
    a = svc.write_file('a.py', 0, 'one\ntwo\n')
    assert a['version'] == 1
    b = svc.write_file('a.py', 1, 'TWO\n', 'replace_lines', 2, 2)
    assert b['version'] == 2
    assert svc.read_file('a.py', start=2, end=2)['content'] == 'TWO\n'
    with pytest.raises(VersionConflict) as exc:
        svc.write_file('a.py', 1, 'stale')
    assert exc.value.details['current_version'] == 2
    hist = svc.file_history('a.py', since_version=1)
    assert hist['changes'][0]['version'] == 2
    assert '-two' in svc.file_diff('a.py', 1, 2)['diff']
    assert svc.file_metadata('a.py')['line_count'] == 2
    assert svc.tree()['entries'][0]['version'] == 2

def test_external_edits_and_delete(svc):
    p = svc.files.root / 'external.txt'
    p.write_text('old\n')
    assert svc.read_file('external.txt')['version'] == 1
    p.write_text('new\n')
    with pytest.raises(VersionConflict):
        svc.write_file('external.txt', 1, 'stale\n')
    assert svc.read_file('external.txt')['version'] == 2
    svc.write_file('external.txt', 2, operation='delete')
    assert svc.file_history('external.txt')['current_version'] == 3
    assert svc.write_file('external.txt', 3, 'reborn\n')['version'] == 4

def test_safe_paths(svc):
    for path in ('../escape', '/tmp/absolute', 'dir/../../escape'):
        with pytest.raises(InvalidOperation):
            svc.read_file(path)
    (svc.files.root / 'link').symlink_to(svc.files.root.parent)
    with pytest.raises(Forbidden):
        svc.read_file('link/state.sqlite')

def test_http_adapter(svc):
    with TestClient(create_app(svc)) as client:
        res = client.patch('/api/v1/files/content', json={'path': 'main.py', 'expected_version': 0, 'content': 'hi\n'})
        assert res.status_code == 200
        assert res.json()['version'] == 1
        res = client.patch('/api/v1/files/content', json={'path':'main.py', 'expected_version':0, 'content':'bad'})
        assert res.status_code == 409
        assert res.json()['current_version'] == 1
        assert client.get('/api/v1/files/content', params={'path':'main.py', 'start':1, 'end':1}).json()['content'] == 'hi\n'
        assert client.get('/api/v1/changes').json()['changes']

@pytest.mark.asyncio
async def test_pipeline_execution_outputs(svc):
    yaml_doc = f'''
id: unit
steps:
  - id: first
    run: {sys.executable}
    args: ["-c", "print('hello')"]
  - id: second
    run: {sys.executable}
    env:
      WORD: "${{{{ steps.first.stdout }}}}"
      USER: "${{{{ inputs.user }}}}"
    args: ["-c", "import os; print(os.environ['USER'], os.environ['WORD'].strip())"]
'''
    svc.create_pipeline(yaml_doc)
    j = svc.run_pipeline('unit', {'user': 'FIREPROJECT'})
    end = await svc.wait_job(j['id'], 10)
    assert end['status'] == 'succeeded', end
    assert 'FIREPROJECT hello' in end['steps']['second']['stdout']
    from fireproject.errors import Forbidden
    with pytest.raises(Forbidden): svc.delete_job(j['id'])
    svc.delete_pipeline('unit')

@pytest.mark.asyncio
async def test_pipeline_cancel(svc):
    svc.create_pipeline(f'''id: sleep
steps:
 - id: a
   run: {sys.executable}
   args: ["-c", "import time; time.sleep(10)"]
''')
    job = svc.run_pipeline('sleep')
    await asyncio.sleep(.15)
    await svc.cancel_job(job['id'])
    end = await svc.wait_job(job['id'], 5)
    assert end['status'] == 'cancelled'
