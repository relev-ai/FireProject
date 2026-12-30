"""v0.10: parallel DAG and typed data transfer regression tests."""
import sys
import time
import pytest
from fireproject import ProjectService
from fireproject.errors import InvalidOperation

@pytest.fixture
def svc(tmp_path):
    root=tmp_path/'project';root.mkdir()
    return ProjectService(root,tmp_path/'state.sqlite3',{sys.executable,'bash','python'})

@pytest.mark.asyncio
async def test_parallel_fanout_join(svc):
    svc.create_pipeline('''id: fanout
max_parallel_steps: 2
outputs:
  total:
    type: integer
    from: "${{ steps.join.outputs.total }}"
steps:
  - id: a
    script: |
      date +%s%N
      sleep 0.5
      echo '{"amount": 8}' > "$FIREPROJECT_OUTPUT_FILE"
    outputs:
      amount: {type: integer}
    depends_on: []
  - id: b
    script: |
      date +%s%N
      sleep 0.5
      echo '{"amount": 5}' > "$FIREPROJECT_OUTPUT_FILE"
    outputs:
      amount: {type: integer}
    depends_on: []
  - id: join
    run: python
    args:
      - -c
      - "import sys,json,os;open(os.environ['FIREPROJECT_OUTPUT_FILE'],'w').write(json.dumps({'total':int(sys.argv[1])+int(sys.argv[2])}))"
      - "${{ steps.a.outputs.amount }}"
      - "${{ steps.b.outputs.amount }}"
    depends_on: [a,b]
    outputs:
      total: {type: integer}
''')
    t=time.monotonic()
    job=await svc.wait_job(svc.run_pipeline('fanout')['id'],10)
    elapsed=time.monotonic()-t
    assert job['status']=='succeeded',job
    assert job['outputs']=={'total':13}
    assert job['steps']['join']['outputs']=={'total':13}
    a_start=int(job['steps']['a']['stdout'].strip())
    b_start=int(job['steps']['b']['stdout'].strip())
    assert abs(a_start-b_start) < 350_000_000, (a_start,b_start,elapsed)

@pytest.mark.asyncio
async def test_serial_by_default(svc):
    svc.create_pipeline('''id: serial
steps:
  - id: first
    script: sleep 0.35
    depends_on: []
  - id: second
    script: sleep 0.35
    depends_on: []
''')
    t=time.monotonic()
    job=await svc.wait_job(svc.run_pipeline('serial')['id'],10)
    assert job['status']=='succeeded',job
    assert time.monotonic()-t >= .65

@pytest.mark.asyncio
async def test_typed_inputs_defaults_and_child_outputs(svc):
    svc.create_pipeline('''id: childtyped
visibility: internal
inputs:
  who: {type: string, required: true}
outputs:
  value: {type: string, from: "${{ steps.echo.outputs.value }}"}
steps:
  - id: echo
    script: 'printf "{\\"value\\": \\"%s\\"}" "$WHO" > "$FIREPROJECT_OUTPUT_FILE"'
    env:
      WHO: "${{ inputs.who }}"
    outputs:
      value: {type: string}
''')
    svc.create_pipeline('''id: parenttyped
inputs:
  name: {type: string, default: Alice}
outputs:
  greeting: {type: string, from: "${{ steps.child.outputs.value }}"}
steps:
  - id: child
    pipeline: childtyped
    inputs:
      who: "${{ inputs.name }}"
''')
    job=await svc.wait_job(svc.run_pipeline('parenttyped')['id'],10)
    assert job['status']=='succeeded',job
    assert job['outputs']=={'greeting':'Alice'}
    assert job['steps']['child']['outputs']=={'value':'Alice'}

@pytest.mark.asyncio
async def test_output_type_failure(svc):
    svc.create_pipeline('''id: wrong
steps:
  - id: x
    script: echo '{"answer":"bad"}' > "$FIREPROJECT_OUTPUT_FILE"
    outputs:
      answer: {type: integer}
''')
    job=await svc.wait_job(svc.run_pipeline('wrong')['id'],10)
    assert job['status']=='failed'
    assert 'Invalid output type' in job['error']

@pytest.mark.asyncio
async def test_input_validation(svc):
    svc.create_pipeline('''id: typed
inputs:
  count: {type: integer, required: true}
steps:
  - id: x
    script: echo hello
''')
    with pytest.raises(InvalidOperation,match='required input'):
        svc.run_pipeline('typed')
    with pytest.raises(InvalidOperation,match='Invalid type'):
        svc.run_pipeline('typed',{'count':'3'})

@pytest.mark.asyncio
async def test_cancel_parallel_branches(svc):
    svc.create_pipeline('''id: cancelparallel
max_parallel_steps: 3
steps:
  - id: one
    script: sleep 20
    depends_on: []
  - id: two
    script: sleep 20
    depends_on: []
''')
    import asyncio
    job=svc.run_pipeline('cancelparallel')
    await asyncio.sleep(.15)
    await svc.cancel_job(job['id'])
    finished=await svc.wait_job(job['id'],6)
    assert finished['status']=='cancelled',finished

@pytest.mark.asyncio
async def test_http_job_exposes_typed_and_nested_outputs(svc):
    from fastapi.testclient import TestClient
    from fireproject import create_app
    svc.create_pipeline('''id: httpchild
visibility: internal
outputs:
  total: {type: integer, from: "${{ steps.emit.outputs.total }}"}
steps:
  - id: emit
    script: echo '{"total":12}' > "$FIREPROJECT_OUTPUT_FILE"
    outputs:
      total: {type: integer}
''')
    svc.create_pipeline('''id: httpparent
outputs:
  total: {type: integer, from: "${{ steps.nested.outputs.total }}"}
steps:
  - id: nested
    pipeline: httpchild
''')
    job=svc.run_pipeline('httpparent')
    await svc.wait_job(job['id'],10)
    with TestClient(create_app(svc)) as client:
        response=client.get(f"/api/v1/jobs/{job['id']}")
    assert response.status_code==200,response.text
    data=response.json()
    assert data['outputs']=={'total':12}
    assert data['steps']['nested']['outputs']=={'total':12}
    assert data['steps']['nested']['steps']['emit']['outputs']=={'total':12}
    assert data['definition']['id']=='httpparent'
