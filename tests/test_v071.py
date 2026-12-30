"""Regression tests for unrestricted commands and cycle prevention."""
import sys
import pytest
from fireproject.registry import ProjectRegistry
from fireproject.pipelines import validate_pipeline
from fireproject.errors import InvalidOperation

@pytest.mark.asyncio
async def test_registry_accepts_installed_executables_without_allowlist(tmp_path):
    projects = tmp_path / 'projects'
    projects.mkdir()
    reg = ProjectRegistry(projects, tmp_path / 'state')
    reg.create_project('demo', 'Demo', 'demo', create_directory=True)
    service = reg.project_service('demo')
    assert service.pipelines.allowed_executables is None
    service.create_pipeline('id: check\nsteps:\n  - id: python\n    run: "'+sys.executable+'"\n    args: ["--version"]\n')
    job = service.run_pipeline('check')
    result = await service.wait_job(job['id'])
    assert result['status'] == 'succeeded', result

def test_cycles_rejected_in_backend():
    with pytest.raises(InvalidOperation, match='Circular'):
        validate_pipeline('id: cyc\nsteps:\n  - id: a\n    run: python\n    depends_on: [b]\n  - id: b\n    run: python\n    depends_on: [a]\n')
