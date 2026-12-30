"""Public application facade. HTTP is just one adapter calling these methods."""
from pathlib import Path
from .filesystem import VersionedFilesystem
from .pipelines import PipelineEngine
from .storage import Store

class ProjectService:
    """Transport-neutral entry point for all filesystem, pipeline and job operations."""
    def __init__(self, root: str | Path, db_path: str | Path, allowed_executables: set[str] | None = None, max_job_history: int = 200):
        self.store = Store(db_path)
        self.files = VersionedFilesystem(root, self.store)
        self.pipelines = PipelineEngine(self.files.root, self.store, allowed_executables, max_job_history)

    def project(self):
        return {'root': str(self.files.root), 'name': self.files.root.name}

    def list_files(self, path='', recursive=False):
        return self.files.list_dir(path, recursive)

    def tree(self):
        return self.files.list_dir('', True)

    def scan(self):
        return self.files.scan()

    def file_metadata(self, path):
        return self.files.metadata(path)

    def read_file(self, path, version=None, start=None, end=None):
        return self.files.read(path, version, start, end)

    def write_file(self, path, expected_version, content=None, operation='replace', start_line=None, end_line=None):
        return self.files.write(path, expected_version, content, operation, start_line, end_line)

    def create_directory(self, path):
        return self.files.create_directory(path)

    def delete_directory(self, path, recursive=False):
        return self.files.delete_directory(path, recursive)

    def copy_path(self, source, destination):
        return self.files.copy_path(source, destination)

    def move_path(self, source, destination):
        return self.files.move_path(source, destination)

    def list_protections(self):
        return self.files.list_protections()

    def set_protection(self, path, read_only, recursive=False):
        return self.files.set_protection(path, read_only, recursive)

    def restore_file(self, path, version, expected_version):
        return self.files.restore(path, version, expected_version)

    def upload_file(self, path, expected_version, data):
        return self.files.put_bytes(path, expected_version, data)

    def read_binary(self, path):
        return self.files.read_bytes(path)

    def search_files(self, query, regex=False, limit=100):
        return self.files.search_content(query, regex, limit)

    def file_history(self, path, since_version=0, limit=100):
        return self.files.history(path, since_version, limit)

    def file_diff(self, path, from_version, to_version):
        return self.files.diff(path, from_version, to_version)

    def changes(self, since_id=0, limit=100):
        return self.files.changes(since_id, limit)

    def create_pipeline(self, yaml_text):
        return self.pipelines.put(yaml_text, create_only=True)

    def upsert_pipeline(self, yaml_text):
        return self.pipelines.put(yaml_text)

    def list_pipelines(self, include_internal=True):
        return self.pipelines.list(include_internal)

    def get_pipeline(self, pipeline_id):
        return self.pipelines.get(pipeline_id)

    def delete_pipeline(self, pipeline_id):
        return self.pipelines.delete(pipeline_id)

    def run_pipeline(self, pipeline_id, inputs=None, target_step=None, allow_internal=False):
        return self.pipelines.start(pipeline_id, inputs, target_step, allow_internal)

    def get_job(self, job_id):
        return self.pipelines.job(job_id)

    def list_jobs(self, limit=200):
        return self.pipelines.list_jobs(limit)

    async def cancel_job(self, job_id):
        return await self.pipelines.cancel(job_id)

    async def wait_job(self, job_id, timeout_seconds=60):
        return await self.pipelines.wait(job_id, timeout_seconds)

    def delete_job(self, job_id):
        return self.pipelines.delete_job(job_id)
