"""Regression tests for optional whole-argument input placeholders."""
import json
import sys
import pytest
from fireproject import ProjectService

@pytest.fixture
def service(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    return ProjectService(project, tmp_path / 'state.sqlite', {sys.executable})

@pytest.mark.asyncio
@pytest.mark.parametrize(('input_value', 'expected'), [
    ({}, ['start', 'end']),
    ({'flag': ''}, ['start', 'end']),
    ({'flag': None}, ['start', 'end']),
    ({'flag': '--short'}, ['start', '--short', 'end']),
    ({'flag': 0}, ['start', '0', 'end']),
    ({'flag': False}, ['start', 'False', 'end']),
])
async def test_optional_arg_is_omitted_without_shifting_other_args(service, input_value, expected):
    service.create_pipeline(f'''id: optional
steps:
  - id: check
    run: "{sys.executable}"
    args: ["-c", "import sys,json; print(json.dumps(sys.argv[1:]))", "start", "${{{{ inputs.flag }}}}", "end"]
''')
    job = service.run_pipeline('optional', input_value)
    result = await service.wait_job(job['id'], 10)
    assert result['status'] == 'succeeded', result
    assert json.loads(result['steps']['check']['stdout']) == expected

@pytest.mark.asyncio
async def test_missing_input_inside_larger_arg_still_fails(service):
    service.create_pipeline(f'''id: embedded
steps:
  - id: check
    run: "{sys.executable}"
    args: ["-c", "print('hello')", "--flag=${{{{ inputs.flag }}}}"]
''')
    job = service.run_pipeline('embedded')
    result = await service.wait_job(job['id'], 10)
    assert result['status'] == 'failed'
    assert 'Missing input: flag' in result['error']

@pytest.mark.asyncio
async def test_literal_empty_arg_kept(service):
    service.create_pipeline(f'''id: empty
steps:
  - id: check
    run: "{sys.executable}"
    args: ["-c", "import sys,json; print(json.dumps(sys.argv[1:]))", "", "end"]
''')
    job = service.run_pipeline('empty')
    result = await service.wait_job(job['id'], 10)
    assert result['status'] == 'succeeded', result
    assert json.loads(result['steps']['check']['stdout']) == ['', 'end']
