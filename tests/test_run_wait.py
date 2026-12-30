"""Optional bounded waiting on pipeline launch endpoints."""
import sys

from fastapi.testclient import TestClient

from fireproject import ProjectService, create_app
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry


def _pipeline(pipeline_id: str, seconds: float = 0):
    return f'''id: {pipeline_id}
steps:
  - id: work
    run: {sys.executable}
    args: ["-c", "import time; time.sleep({seconds}); print('finished')"]
'''


def test_run_wait_returns_final_result_when_finished(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    service = ProjectService(root, tmp_path / 'state.sqlite3', {sys.executable})
    service.create_pipeline(_pipeline('quick', 0.05))

    with TestClient(create_app(service)) as client:
        response = client.post(
            '/api/v1/pipelines/quick/runs',
            json={'wait_timeout_seconds': 5},
        )
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'
        assert response.json()['steps']['work']['stdout'].strip() == 'finished'


def test_run_wait_timeout_returns_accepted_job_that_keeps_running(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    service = ProjectService(root, tmp_path / 'state.sqlite3', {sys.executable})
    service.create_pipeline(_pipeline('slow', 0.5))

    with TestClient(create_app(service)) as client:
        response = client.post(
            '/api/v1/pipelines/slow/runs',
            json={'wait_timeout_seconds': 0.05},
        )
        assert response.status_code == 202, response.text
        job_id = response.json()['id']
        assert response.json()['status'] in ('queued', 'running')

        final = client.get(
            f'/api/v1/jobs/{job_id}/wait',
            params={'timeout_seconds': 5},
        )
        assert final.status_code == 200, final.text
        assert final.json()['status'] == 'succeeded'


def test_run_wait_default_preserves_async_202(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    service = ProjectService(root, tmp_path / 'state.sqlite3', {sys.executable})
    service.create_pipeline(_pipeline('default', 0.1))

    with TestClient(create_app(service)) as client:
        response = client.post('/api/v1/pipelines/default/runs', json={})
        assert response.status_code == 202, response.text
        assert response.json()['id']


def test_run_wait_rejects_timeout_out_of_range(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    service = ProjectService(root, tmp_path / 'state.sqlite3', {sys.executable})
    service.create_pipeline(_pipeline('bounded'))

    with TestClient(create_app(service)) as client:
        assert client.post(
            '/api/v1/pipelines/bounded/runs',
            json={'wait_timeout_seconds': -1},
        ).status_code == 422
        assert client.post(
            '/api/v1/pipelines/bounded/runs',
            json={'wait_timeout_seconds': 3601},
        ).status_code == 422


def test_admin_console_run_supports_bounded_wait(tmp_path):
    projects = tmp_path / 'projects'
    projects.mkdir()
    registry = ProjectRegistry(projects, tmp_path / 'state', {sys.executable})
    registry.create_project('alpha', 'Alpha', 'alpha', create_directory=True)
    service = registry.project_service('alpha')
    service.create_pipeline(_pipeline('console_quick', 0.05))

    with TestClient(create_management_app(registry, 'admin-secret')) as client:
        response = client.post(
            '/admin/api/v1/projects/alpha/pipelines/console_quick/runs',
            headers={'Authorization': 'Bearer admin-secret'},
            json={'wait_timeout_seconds': 5},
        )
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'succeeded'
