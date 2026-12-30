"""Composition, shell scripts, visibility and job snapshots."""
import sys
import pytest
from fastapi.testclient import TestClient
from fireproject import ProjectService, create_app
from fireproject.errors import Forbidden, InvalidOperation
from fireproject.pipelines import validate_pipeline

@pytest.fixture
def svc(tmp_path):
    root = tmp_path/'project'; root.mkdir()
    return ProjectService(root, tmp_path/'state.sqlite3', {sys.executable, 'bash', 'python'})

@pytest.mark.asyncio
async def test_bash_multiline_and_inputs(svc):
    svc.create_pipeline('''id: shell
steps:
  - id: bash
    script: |
      set -euo pipefail
      square() { printf '%s\\n' "$(( $1 * $1 ))"; }
      for i in 2 3; do square "$i"; done
      echo "${{ inputs.message }}" | tr '[:lower:]' '[:upper:]'
''')
    run = svc.run_pipeline('shell', {'message':'hello'})
    finished = await svc.wait_job(run['id'])
    assert finished['status']=='succeeded', finished
    assert '4\n9\nHELLO' in finished['steps']['bash']['stdout']

@pytest.mark.asyncio
async def test_inline_subpipeline_outputs_and_history_snapshot(svc):
    svc.create_pipeline('''id: child
visibility: internal
steps:
  - id: hello
    script: |
      echo "child ${{ inputs.who }}"
''')
    svc.create_pipeline('''id: parent
steps:
  - id: call
    pipeline: child
    inputs:
      who: "${{ inputs.user }}"
  - id: after
    run: python
    args: ['-c', 'import sys; print(sys.argv[1])', '${{ steps.call.stdout }}']
    depends_on: [call]
''')
    run=svc.run_pipeline('parent', {'user':'Jane'})
    done=await svc.wait_job(run['id'])
    assert done['status']=='succeeded', done
    assert done['steps']['call']['steps']['hello']['stdout'].strip()=='child Jane'
    assert 'child Jane' in done['steps']['after']['stdout']
    assert done['definition']['steps'][0]['_resolved_pipeline']['id']=='child'
    svc.upsert_pipeline('''id: child
visibility: internal
steps:
  - id: hello
    script: 'echo changed'
''')
    old=svc.get_job(run['id'])
    assert 'child ${{ inputs.who }}' in old['definition']['steps'][0]['_resolved_pipeline']['steps'][0]['script']

@pytest.mark.asyncio
async def test_failure_propagates_with_nested_output(svc):
    svc.create_pipeline('''id: broken
visibility: internal
steps:
  - id: fail
    script: 'echo trouble; exit 7'
''')
    svc.create_pipeline('''id: outer
steps:
  - id: child
    pipeline: broken
  - id: after
    script: echo should-not-run
    depends_on: [child]
''')
    done=await svc.wait_job(svc.run_pipeline('outer')['id'])
    assert done['status']=='failed', done
    assert done['steps']['child']['returncode']!=0
    assert 'trouble' in done['steps']['child']['steps']['fail']['stdout']
    assert 'after' not in done['steps']

@pytest.mark.asyncio
async def test_failure_continues_when_requested(svc):
    svc.create_pipeline('''id: broken
visibility: internal
steps:
  - id: fail
    script: 'exit 2'
''')
    svc.create_pipeline('''id: outer
steps:
  - id: child
    pipeline: broken
    continue_on_error: true
  - id: after
    script: echo continued
    depends_on: [child]
''')
    done=await svc.wait_job(svc.run_pipeline('outer')['id'])
    assert done['status']=='succeeded', done
    assert done['steps']['child']['returncode']!=0
    assert 'continued' in done['steps']['after']['stdout']

def test_visibility_admin_listing_and_api(svc):
    svc.create_pipeline('''id: hidden
visibility: internal
steps:
  - id: secret
    run: python
    args: ['--version']
''')
    svc.create_pipeline('''id: publicone
steps:
  - id: x
    run: python
    args: ['--version']
''')
    assert {x['id'] for x in svc.list_pipelines()['pipelines']}=={'hidden','publicone'}
    with pytest.raises(Forbidden):
        svc.run_pipeline('hidden')
    with TestClient(create_app(svc)) as client:
        listing=client.get('/api/v1/pipelines')
        assert listing.status_code==200, listing.text
        assert [x['id'] for x in listing.json()['pipelines']]==['publicone']

def test_cycles_missing_subpipelines_and_invalid_schema(svc):
    for data in ['''id: t
steps:
  - id: a
    run: python
    script: echo no
''', '''id: t
steps:
  - id: a
    pipeline: not.exists
''', '''id: t
visibility: secret
steps:
  - id: a
    run: python
''']:
        with pytest.raises(InvalidOperation):
            validate_pipeline(data)
    svc.create_pipeline('''id: a
steps:
  - id: x
    pipeline: b
''')
    svc.create_pipeline('''id: b
steps:
  - id: x
    pipeline: a
''')
    with pytest.raises(InvalidOperation, match='Recursive'):
        svc.run_pipeline('a')
    svc.create_pipeline('''id: orphan
steps:
  - id: x
    pipeline: nonexistent
''')
    with pytest.raises(Exception, match='not found'):
        svc.run_pipeline('orphan')

@pytest.mark.asyncio
async def test_bash_cancel_kills_child_group(svc):
    svc.create_pipeline('''id: sleeping
steps:
  - id: wait
    script: sleep 12
''')
    job=svc.run_pipeline('sleeping')
    import asyncio
    await asyncio.sleep(.12)
    await svc.cancel_job(job['id'])
    done=await svc.wait_job(job['id'],5)
    assert done['status']=='cancelled'

@pytest.mark.asyncio
async def test_subpipeline_inherits_environment_and_cwd(svc):
    sub=svc.files.root/'subdir';sub.mkdir()
    svc.create_pipeline('''id: envchild
visibility: internal
steps:
  - id: inspect
    script: 'pwd; echo "$GREETING"'
''')
    svc.create_pipeline('''id: envparent
steps:
  - id: call
    pipeline: envchild
    cwd: subdir
    env:
      GREETING: hello
''')
    done=await svc.wait_job(svc.run_pipeline('envparent')['id'])
    assert done['status']=='succeeded', done
    assert str(sub) in done['steps']['call']['steps']['inspect']['stdout']
    assert 'hello' in done['steps']['call']['steps']['inspect']['stdout']
