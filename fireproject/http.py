"""HTTP adapter and self-contained OpenAPI contract for FIREPROJECT.

All business logic resides in ProjectService. This module documents the
existing operations without changing their behavior or binding them to HTTP.
"""
from typing import Any, Literal

from fastapi import FastAPI, Path as PathParam, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .errors import ServiceError
from .service import ProjectService


DESCRIPTION = """
# FIREPROJECT — Versioned Project Filesystem and Pipeline Runner

FIREPROJECT exposes **one existing project directory** through a versioned filesystem
API and a declarative YAML pipeline runner. It is intended for autonomous
clients (including Integración nodes), development tools and automation. The
**transport-independent** `ProjectService` class implements all operations;
HTTP/FastAPI is only an adapter.

## Project root and paths

The server is launched with `python -m fireproject --root /absolute/project/path`.
**Every filesystem path in this API is relative to that root** (for example,
`src/app.py`), never an absolute path. Directory listings and trees report
relative paths. Traversal (`..`) and symbolic links are rejected. FIREPROJECT does not
create the project directory: it must exist when the server starts.

## File versions and optimistic concurrency

Each path has its own monotonically increasing integer version. The initial
version of an existing file is registered when it is first observed. To create
a previously untracked and absent file, submit `expected_version: 0`.
**Every write must carry `expected_version`** matching the last observed
version of that path. A stale write fails with HTTP **409 `VERSION_CONFLICT`**;
FIREPROJECT does **not** merge concurrent edits. Successful changes increment the
version, while a no-op write returns the same version with `unchanged: true`.
Deleted files remain in history: recreating a previously tracked deleted file
requires its **latest tombstone version**, not zero.

Before reading or writing an individual file, FIREPROJECT checks its actual bytes for
out-of-band changes and records an `external` revision if needed. To discover
changes across the **whole tree**, call `POST /api/v1/scan`; otherwise the
`GET /api/v1/changes` feed reflects changes already observed by FIREPROJECT.
Version history is stored in SQLite outside the project directory, as full
content snapshots and textual unified diffs. File versions are **not Git commits**.

## Line operations

Text reads and line edits require **UTF-8** content. Line numbers are **1-based**.
Read and replace/delete ranges use **inclusive** endpoints: `start_line=3`,
`end_line=5` means lines 3 through 5. `insert_lines` inserts **before**
`start_line`, including `line_count + 1` to append. `replace` overwrites the
entire file. `delete` removes the file (leaving its version history intact).
For insert/replace edits, include the intended newline characters in `content`.

## Pipelines

Pipeline definitions are stored as **YAML strings** and executed
in dependency order (`depends_on`). Legacy sequential pipelines without declared
dependencies remain sequential. Each step declares an executable (`run`), arguments (`args`),
optional environment variables (`env`), working directory (`cwd`), timeout
(`timeout_seconds`) and `continue_on_error`. Example:

```yaml
id: check
steps:
  - id: compile
    run: python
    args: ["-m", "compileall", "src"]
    timeout_seconds: 120
  - id: summarize
    run: python
    args: ["-c", "import sys; print(sys.argv[1])", "${{ steps.compile.returncode }}"]
    env:
      MODE: "${{ inputs.mode }}"
```

Supported template expressions inside `run`, arguments and environment values
are `${{ inputs.NAME }}` and `${{ steps.STEP_ID.stdout }}`,
`.stderr`, `.returncode`, `.json`. A step may refer only to its declared **ancestors** in the dependency graph.
`.json` parses the preceding step's `stdout` as JSON and interpolates its
serialized value; this engine does **not** currently provide JSON-field access or
parallel execution. A `depends_on` list defines graph dependencies;
steps are topologically sorted, cycles are rejected, and `target_step` executes
a selected node plus its prerequisite closure. Executables are determined
by the executables available in the container or host environment. **No shell interpreter**
is inserted by FireProject. An optional embedding-level allowlist can be passed to the Python service.

## Jobs

`POST /pipelines/{pipeline_id}/runs` responds **202** with an immediately
queryable `job_id` by default. Set `wait_timeout_seconds` to a positive value
to wait for a bounded interval: if the job finishes in time, the response is
**200** with its final `JobInfo` (including failed jobs); if the interval expires,
the response is **202** with the current job and execution continues in the
background. Timeout never cancels a job. States include `queued`, `running`,
`cancelling`, `succeeded`, `failed`, `cancelled`, `interrupted`. Poll the job
endpoint, request cancellation or call `/jobs/{job_id}/wait` to wait again.
Deleting a job deletes its stored record, not a project artifact.
In this initial implementation, jobs run as tasks **in the server process**;
on restart unfinished jobs become `interrupted` and cannot resume automatically.
Captured stdout/stderr are limited to **1 MiB per stream per step**.

## Security and operational boundaries

This initial version has **no built-in API authentication or sandbox**. Do not
expose it to untrusted networks or execute untrusted pipeline definitions.
Child processes run with the server's OS privileges and can modify project
files; any such modifications are recorded as external changes when observed.
Using `--host 0.0.0.0` exposes the service on network interfaces: protect it
with a trusted reverse proxy / network controls. SQLite state should reside
outside the managed project root.

## Typical client flow

1. `GET /api/v1/files/content?path=src/app.py` → note `version`.
2. `PATCH /api/v1/files/content` with the same `expected_version`.
3. On `409`, call `/api/v1/files/history?path=src/app.py&since_version=N`
   or `/api/v1/files/diff` to catch up, then retry with the latest version.
4. Define a pipeline and start a run; use its `job_id` to inspect the results.
"""


class WriteRequest(BaseModel):
    """A version-checked file mutation; `operation` selects the edit semantics."""
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"path": "src/app.py", "expected_version": 4, "operation": "replace_lines", "start_line": 3, "end_line": 5, "content": "print('updated')\n"},
        {"path": "src/new.py", "expected_version": 0, "operation": "replace", "content": "print('created')\n"},
        {"path": "src/app.py", "expected_version": 5, "operation": "insert_lines", "start_line": 1, "content": "# Header\n"},
    ]})
    path: str = Field(description="Project-relative file path (no absolute paths, '..' or symlinks).", examples=["src/app.py"])
    expected_version: int = Field(ge=0, description="Last version known to the caller; 0 only for a never-seen absent file. A mismatch yields HTTP 409.", examples=[4])
    content: str | None = Field(default=None, description="Replacement/inserted UTF-8 text. Required for every operation except `delete`; for `delete_lines` supply an empty string. Preserve intended newline characters.", examples=["print('updated')\n"])
    operation: Literal['replace', 'replace_lines', 'insert_lines', 'delete_lines', 'delete'] = Field(default='replace', description="`replace`: entire file; `replace_lines`: inclusive line range; `insert_lines`: insert before start_line; `delete_lines`: inclusive range; `delete`: remove file.")
    start_line: int | None = Field(default=None, ge=1, description="1-based starting line. Required for insert_lines, replace_lines and delete_lines. For insertion accepts line_count+1.")
    end_line: int | None = Field(default=None, ge=1, description="Inclusive end line; required for replace_lines and delete_lines.")


class PipelineRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"yaml": "id: check\nsteps:\n  - id: syntax\n    run: python\n    args: ['-m', 'compileall', 'src']\n    timeout_seconds: 120\n"}]})
    yaml: str = Field(description="Full YAML pipeline document; steps require one of `run`, `script` or `pipeline`. Optional: max_parallel_steps, typed inputs, step outputs and pipeline outputs.")


class RunRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"inputs": {"mode": "ci", "target": "src"}, "wait_timeout_seconds": 15}]})
    inputs: dict[str, Any] = Field(default_factory=dict, description="Named job inputs for `${{ inputs.NAME }}` interpolation. Input values are converted to strings when interpolated into commands or env vars.")
    target_step: str | None = Field(default=None, description="Optional step to run with its prerequisite closure.")
    wait_timeout_seconds: float = Field(default=0, ge=0, le=3600, description="Optional bounded wait for completion. Zero (default) returns immediately; a positive value waits up to that many seconds. If it expires, the job continues running. Maximum 3600 seconds.")


class ErrorResponse(BaseModel):
    error: str = Field(description="Machine-readable error identifier.", examples=["VERSION_CONFLICT"])
    message: str = Field(description="Human-readable explanation.", examples=["File version is stale"])
    model_config = ConfigDict(extra='allow', json_schema_extra={"examples": [{"error": "VERSION_CONFLICT", "message": "File version is stale", "path": "src/app.py", "expected_version": 2, "current_version": 3}]})


class ProjectInfo(BaseModel):
    root: str = Field(description="Resolved absolute server-side project root.", examples=["/workspace/my-app"])
    name: str = Field(description="Basename of the project root.", examples=["my-app"])


class FileEntry(BaseModel):
    path: str = Field(description="Project-relative path.")
    type: Literal['file', 'directory']
    version: int | None = Field(default=None, description="Current observed version, for files only.")
    size: int | None = Field(default=None, description="Current byte size, for files only.")
    read_only: bool | None = Field(default=None, description="Read-only through the FIREPROJECT API, not shell or pipelines.")


class FileList(BaseModel):
    root: str
    path: str
    entries: list[FileEntry]


class FileMetadata(BaseModel):
    path: str
    version: int
    sha256: str = Field(description="SHA-256 of the observed file bytes.")
    size: int = Field(description="Size in bytes.")
    line_count: int | None = Field(description="Number of text lines, or null for non-UTF-8 files.")


class FileContent(BaseModel):
    path: str
    version: int
    content: str
    sha256: str | None = Field(default=None, description="SHA-256 for whole-file reads (omitted for line-range reads).")
    start_line: int | None = Field(default=None, description="Effective 1-based starting line for a line-range read.")
    end_line: int | None = Field(default=None, description="Effective inclusive ending line for a line-range read.")
    total_lines: int | None = Field(default=None, description="Total number of lines in the requested file version.")


class WriteResult(BaseModel):
    path: str
    version: int = Field(description="Resulting file version (unchanged for no-op edits).")
    sha256: str | None = Field(default=None, description="Hash after a non-delete operation, if applicable.")
    unchanged: bool | None = Field(default=None, description="True if supplied content was identical.")
    deleted: bool | None = Field(default=None, description="True when the file was removed.")


class HistoryChange(BaseModel):
    version: int
    operation: str = Field(description="API edit or observed external change type.")
    origin: str = Field(description="`api` or `external`.")
    created_at: str
    diff: str = Field(description="Unified diff from the previous recorded version.")
    start_line: int | None = None
    end_line: int | None = None


class FileHistory(BaseModel):
    path: str
    current_version: int
    since_version: int
    changes: list[HistoryChange]
    has_more: bool = Field(description="Whether a further history page is available; advance since_version to the last returned change version.")


class FileDiff(BaseModel):
    path: str
    from_version: int
    to_version: int
    diff: str = Field(description="Unified diff between the two requested snapshots.")


class ChangeEvent(BaseModel):
    rowid: int = Field(description="Monotonically increasing global cursor for *observed* file changes.")
    path: str
    version: int
    operation: str
    origin: str
    created_at: str


class ChangeFeed(BaseModel):
    changes: list[ChangeEvent]
    next_cursor: int = Field(description="Pass this as `since_id` for the next page/poll.")


class PipelineSaved(BaseModel):
    id: str
    definition: dict[str, Any] = Field(description="Validated parsed YAML definition.")


class PipelineInfo(BaseModel):
    id: str
    yaml: str
    definition: dict[str, Any]
    created_at: str
    updated_at: str
    visibility: Literal["public", "internal"] = "public"


class PipelineSummary(BaseModel):
    id: str
    created_at: str
    updated_at: str
    step_count: int = Field(default=0, description="Number of defined steps.")
    description: str = Field(default="", description="Human-readable pipeline objective.")
    last_accessed_at: str | None = Field(default=None, description="Last definition read or run, in UTC.")
    visibility: Literal["public", "internal"] = "public"


class PipelineList(BaseModel):
    pipelines: list[PipelineSummary]


class DeletedResult(BaseModel):
    deleted: bool
    id: str


class StepResult(BaseModel):
    returncode: int = Field(description="Process exit code.")
    stdout: str = Field(description="Captured UTF-8-decoded standard output (replacement decoding on errors).")
    stderr: str = Field(description="Captured standard error.")
    stdout_truncated: bool = Field(description="True if output exceeded the 1 MiB capture limit.")
    stderr_truncated: bool
    outputs: dict[str, Any] = Field(default_factory=dict, description='Typed outputs emitted by the step via FIREPROJECT_OUTPUT_FILE.')
    pipeline: str | None = None
    invocation: dict[str, Any] | None = Field(default=None, description="Resolved invocation: argv, script or called pipeline and cwd. May contain sensitive inputs; restrict job read access.")
    started_at: str | None = None
    finished_at: str | None = None
    steps: dict[str, 'StepResult'] | None = None


class JobInfo(BaseModel):
    id: str = Field(description="Unique UUID job_id; use it to poll, wait and cancel.")
    pipeline_id: str
    status: Literal['queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'interrupted']
    inputs: dict[str, Any]
    steps: dict[str, StepResult] = Field(description="Completed step results keyed by step ID; can be empty while running.")
    outputs: dict[str, Any] = Field(default_factory=dict, description='Typed outputs of the completed pipeline.')
    active_steps: list[str] = Field(default_factory=list, description='Currently executing step IDs, including nested paths.')
    definition: dict[str, Any] | None = Field(default=None, description='Frozen pipeline definition for reproducible job inspection.')
    current_step: str | None = Field(default=None, description="ID of the step currently being executed, if any.")
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class JobList(BaseModel):
    jobs: list[JobInfo]


class ScanResult(BaseModel):
    files_scanned: int = Field(description="Number of regular project files visited; symlinks are skipped. Recorded changes are available via history/feed.")


ERRORS = {
    400: {"model": ErrorResponse, "description": "Invalid operation, unsupported path or malformed pipeline/YAML. Returns `INVALID_OPERATION` or `SERVICE_ERROR`."},
    403: {"model": ErrorResponse, "description": "Forbidden filesystem path or executable not allowed by server configuration (`FORBIDDEN`)."},
    404: {"model": ErrorResponse, "description": "Requested file, version, pipeline or job does not exist (`NOT_FOUND`)."},
    409: {"model": ErrorResponse, "description": "Version mismatch or conflicting pipeline/job operation (`VERSION_CONFLICT` or `CONFLICT`).", "content": {"application/json": {"example": {"error": "VERSION_CONFLICT", "message": "File version is stale", "path": "src/app.py", "expected_version": 2, "current_version": 3}}}},
}


class DirectoryRequest(BaseModel):
    path: str

class MovePathRequest(BaseModel):
    source: str
    destination: str

class FileProtectionRequest(BaseModel):
    path: str
    read_only: bool
    recursive: bool = False

def create_app(service: ProjectService) -> FastAPI:
    """Build the documented HTTP adapter around a transport-neutral service."""
    app = FastAPI(
        title='FireProject',
        version='0.16.0',
        summary='Versioned project files, YAML pipelines and asynchronous jobs',
        description=DESCRIPTION,
        openapi_tags=[
            {"name": "Project", "description": "Identify the configured project root and reconcile external changes."},
            {"name": "Filesystem", "description": "Explore paths and read, edit or compare per-file versions. All paths are project-relative."},
            {"name": "Changes", "description": "Consume the monotonic global feed of changes already registered by FIREPROJECT."},
            {"name": "Pipelines", "description": "Create, inspect, update, delete and execute ordered YAML pipelines."},
            {"name": "Jobs", "description": "Inspect, wait for, cancel and clean up asynchronous pipeline executions."},
        ],
    )
    app.state.service = service

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError):
        return JSONResponse(status_code=exc.status_code, content={'error': exc.code, 'message': exc.message, **exc.details})

    @app.get('/api/v1/project', tags=['Project'], summary='Get project information', response_model=ProjectInfo,
             description='Returns the server-side resolved absolute root and the project name. One FIREPROJECT instance exposes one project root; it does not change on a per-request basis.', responses=ERRORS)
    def project():
        return service.project()

    @app.get('/api/v1/files', tags=['Filesystem'], summary='List a project directory', response_model=FileList,
             description='Lists immediate children of `path`, or all descendants when `recursive=true`. Empty `path` lists the project root. Each regular file includes its currently observed version and byte size; symlinks are omitted. Listing observes files it encounters and can register external edits.', responses=ERRORS)
    def files(path: str = Query(default='', description='Project-relative directory path; empty string means the root.', examples=['src']),
              recursive: bool = Query(default=False, description='Include files and directories in all descendant subfolders.')):
        return service.list_files(path, recursive)

    @app.get('/api/v1/tree', tags=['Filesystem'], summary='Get the complete project tree', response_model=FileList,
             description='Convenience equivalent of recursively listing the project root. Returns a flat collection of entries with relative paths rather than a nested JSON tree. Large projects can return a large response. Symlinks are skipped.', responses=ERRORS)
    def tree():
        return service.tree()

    @app.post('/api/v1/scan', tags=['Project'], summary='Reconcile external filesystem edits', response_model=ScanResult,
              description='Walks the project directory and compares file contents to the latest recorded snapshots. Registers newly discovered files, out-of-band modifications and deletions as `external` versions. Use this before reading the global change feed if files may have changed outside FIREPROJECT. Does not return the changes themselves; read `/changes` or `/files/history` afterward.', responses=ERRORS)
    def scan():
        return service.scan()

    @app.get('/api/v1/files/metadata', tags=['Filesystem'], summary='Get file version, hash and line count', response_model=FileMetadata,
             description='Reads metadata for a single existing file and first reconciles any change on disk. `line_count` is null for non-UTF-8 content; size is in bytes and `sha256` hashes the exact file bytes.', responses=ERRORS)
    def metadata(path: str = Query(description='Project-relative file path.', examples=['src/app.py'])):
        return service.file_metadata(path)

    @app.get('/api/v1/files/content', tags=['Filesystem'], summary='Read full file or selected lines', response_model=FileContent,
             description='Returns UTF-8 text and the version read. Omit `version` for latest, or supply a historical version. Optionally set `start`/`end` for 1-based inclusive line slicing; the response then includes the effective interval and total line count. Whole-file reads include a SHA-256 hash. Historical reads do not change historical content; current on-disk changes are reconciled first.', responses=ERRORS)
    def read(path: str = Query(description='Project-relative file path.', examples=['src/app.py']),
             version: int | None = Query(default=None, ge=1, description='Specific historical version; omitted for latest.'),
             start: int | None = Query(default=None, ge=1, description='First line, 1-based; omit for first line.'),
             end: int | None = Query(default=None, ge=0, description='Last line, inclusive; omit for last line.')):
        return service.read_file(path, version, start, end)

    @app.patch('/api/v1/files/content', tags=['Filesystem'], summary='Write a file with optimistic version checking', response_model=WriteResult,
               description='Creates, replaces, inserts or deletes text/file content after verifying that `expected_version` equals the file’s latest recorded version. `replace` replaces the entire file and can create a never-seen absent file using expected_version=0; `insert_lines` inserts before start_line; `replace_lines` and `delete_lines` use a 1-based inclusive range; `delete` removes the file. **HTTP 409** guarantees no edit when the supplied version is stale. Changes increment the per-file version; unchanged writes do not. For `delete_lines`, set `content` to an empty string.', responses=ERRORS)
    def write(req: WriteRequest):
        return service.write_file(**req.model_dump())

    @app.post('/api/v1/directories', tags=['Filesystem'], status_code=201, responses=ERRORS, response_model=dict[str, Any], summary='Create an empty project directory', description='Creates one new directory beneath an existing parent inside the current project. Rejects absolute paths, traversal, symlinks, existing destinations and read-only protected paths.')
    def mkdir(req: DirectoryRequest):
        return service.create_directory(req.path)

    @app.delete('/api/v1/directories', tags=['Filesystem'], responses=ERRORS, response_model=dict[str, Any], summary='Delete a project directory', description='Deletes an empty project directory by default. Set recursive=true to remove all its contents, recording deleted files in version history and refusing protected paths or symbolic links.')
    def rmdir(path: str, recursive: bool = False):
        return service.delete_directory(path, recursive)

    @app.post('/api/v1/files/copy', tags=['Filesystem'], responses=ERRORS, response_model=dict[str, Any], summary='Copy a file or directory', description='Copies one file or a complete directory tree beneath an existing parent. Rejects collisions, path traversal, symbolic links and read-only destination paths, registering new files in version history.')
    def copy(req: MovePathRequest):
        return service.copy_path(req.source, req.destination)

    @app.post('/api/v1/files/move', tags=['Filesystem'], responses=ERRORS, response_model=dict[str, Any], summary='Move or rename a file or directory', description='Moves one file or whole directory to an existing parent path. Rejects collisions, path traversal, protected paths and self-nesting, while recording file changes in version history.')
    def move(req: MovePathRequest):
        return service.move_path(req.source, req.destination)

    @app.get('/api/v1/files/protections', tags=['Filesystem'], responses=ERRORS, response_model=dict[str, Any], summary='List API read-only protections', description='Returns stored per-project read-only rules for individual files or entire directories. Protection applies to API writes and structural operations, not to Bash scripts or shell access.')
    def list_protections():
        return service.list_protections()

    @app.put('/api/v1/files/protections', tags=['Filesystem'], responses=ERRORS, response_model=dict[str, Any], summary='Set an API read-only protection', description='Enables or disables a persistent protection rule for the specified file or directory. Directory rules automatically cover descendants; direct shell and pipeline file modifications bypass these checks.')
    def set_protection(req: FileProtectionRequest):
        return service.set_protection(req.path, req.read_only, req.recursive)

    @app.get('/api/v1/files/history', tags=['Filesystem'], summary='Read file revisions since a known version', response_model=FileHistory,
             description='Returns recorded revisions with `version > since_version`, in ascending order. Each entry includes operation, origin (`api` or `external`), timestamp and unified diff. Use this after a version conflict to catch up with edits made since the client’s stored version. Page using `limit` and send the last returned `version` as the next `since_version`; `has_more` indicates remaining revisions.', responses=ERRORS)
    def history(path: str = Query(description='Project-relative file path.'),
                since_version: int = Query(default=0, ge=0, description='Return only revisions strictly newer than this number.'),
                limit: int = Query(default=100, ge=1, le=1000, description='Maximum revision entries returned.')):
        return service.file_history(path, since_version, limit)

    @app.get('/api/v1/files/diff', tags=['Filesystem'], summary='Compare two recorded file versions', response_model=FileDiff,
             description='Computes a unified textual diff between two stored snapshots of the same file. Versions can be nonconsecutive. Binary data is decoded with replacement characters for diff output. A missing snapshot/version returns 404.', responses=ERRORS)
    def diff(path: str = Query(description='Project-relative file path.'),
             from_version: int = Query(ge=1, description='Starting revision.'),
             to_version: int = Query(ge=1, description='Comparison revision.')):
        return service.file_diff(path, from_version, to_version)

    @app.get('/api/v1/changes', tags=['Changes'], summary='Poll observed changes across all project files', response_model=ChangeFeed,
             description='Returns change events ordered by their increasing SQLite row ID, not grouped per file. Pass `next_cursor` as the next request’s `since_id` to incrementally consume the feed. **This is not a real-time file watcher**: changes performed outside the API become visible only after a file is accessed or `/scan` is called.', responses=ERRORS)
    def changes(since_id: int = Query(default=0, ge=0, description='Exclusive change cursor; 0 reads from the beginning.'),
                limit: int = Query(default=100, ge=1, le=1000, description='Maximum number of events.')):
        return service.changes(since_id, limit)

    @app.post('/api/v1/pipelines', status_code=201, tags=['Pipelines'], summary='Create a YAML pipeline', response_model=PipelineSaved,
              description='Validates and stores a new pipeline definition from the `yaml` field. Requires a unique pipeline `id` and at least one step with unique `id` and `run`. Optional step properties: `args`, `env`, `cwd`, `timeout_seconds` (default 60), `continue_on_error`. Step references may only point backward. Returns 409 if the pipeline already exists. Saving does not execute it.', responses=ERRORS)
    def create_pipeline(req: PipelineRequest):
        return service.create_pipeline(req.yaml)

    @app.put('/api/v1/pipelines', tags=['Pipelines'], summary='Create or replace a YAML pipeline', response_model=PipelineSaved,
             description='Upserts the pipeline identified by the `id` embedded in the YAML document. Replaces the whole stored definition, not individual steps. Existing jobs retain a snapshot of the YAML from their creation time, so updates do not change jobs already started.', responses=ERRORS)
    def put_pipeline(req: PipelineRequest):
        return service.upsert_pipeline(req.yaml)

    @app.get('/api/v1/pipelines', tags=['Pipelines'], summary='List stored pipelines', response_model=PipelineList,
             description='Returns the identifiers and creation/update timestamps of all registered pipeline definitions. To fetch YAML and parsed steps, request `/pipelines/{pipeline_id}`.', responses=ERRORS)
    def list_pipelines():
        return service.list_pipelines(include_internal=False)

    @app.get('/api/v1/pipelines/{pipeline_id}', tags=['Pipelines'], summary='Read a pipeline definition', response_model=PipelineInfo,
             description='Returns the stored YAML, its parsed representation and timestamps. The executable availability is validated at execution time, according to the executables available in the runtime environment.', responses=ERRORS)
    def get_pipeline(pipeline_id: str = PathParam(description='Pipeline ID defined in the YAML.')):
        result = service.get_pipeline(pipeline_id)
        if result.get('visibility') == 'internal':
            from .errors import Forbidden
            raise Forbidden('Internal pipelines are available only in the administrator console')
        return result

    @app.delete('/api/v1/pipelines/{pipeline_id}', tags=['Pipelines'], summary='Delete a pipeline definition', response_model=DeletedResult,
                description='Deletes the saved pipeline definition. Existing job records are not deleted and in-flight runs use their saved YAML snapshot. Returns 404 if the pipeline does not exist.', responses=ERRORS)
    def delete_pipeline(pipeline_id: str):
        return service.delete_pipeline(pipeline_id)

    @app.post(
        '/api/v1/pipelines/{pipeline_id}/runs', status_code=202,
        tags=['Pipelines'], summary='Start a pipeline with optional bounded waiting',
        response_model=JobInfo,
        description=(
            'Creates a job and optionally waits for completion. '
            '`wait_timeout_seconds` defaults to 0, preserving immediate asynchronous '
            'execution (HTTP 202). When a positive timeout is supplied, returns HTTP '
            '200 with the final JobInfo if the job finishes in time, whether it '
            'succeeded or failed. If the timeout expires, returns HTTP 202 with the '
            'current JobInfo; execution continues in the background and is not cancelled. '
            'Use `/jobs/{job_id}` to inspect progress or `/jobs/{job_id}/wait` to wait again. '
            'The maximum wait is 3600 seconds.'
        ),
        responses={
            200: {'model': JobInfo, 'description': 'The job reached a terminal state within the requested wait.'},
            **ERRORS,
        },
    )
    async def run_pipeline(pipeline_id: str, req: RunRequest):
        job = service.run_pipeline(pipeline_id, req.inputs, req.target_step)
        if req.wait_timeout_seconds > 0:
            job = await service.wait_job(job['id'], req.wait_timeout_seconds)
            if job['status'] in ('succeeded', 'failed', 'cancelled', 'interrupted'):
                return JSONResponse(status_code=200, content=job)
        return JSONResponse(status_code=202, content=job)

    @app.get('/api/v1/jobs', tags=['Jobs'], summary='List recent pipeline jobs', response_model=JobList,
             description='Returns up to `limit` jobs ordered newest-first, including status, inputs, partial/completed step outputs, errors and timestamps. This version does not support offset pagination or filtering.', responses=ERRORS)
    def list_jobs(limit: int = Query(default=200, ge=1, le=1000, description='Maximum number of most recently created jobs.')):
        return service.list_jobs(limit)

    @app.get('/api/v1/jobs/{job_id}', tags=['Jobs'], summary='Get a job state and step results', response_model=JobInfo,
             description='Reads a persisted job record. States: queued, running, cancelling, succeeded, failed, cancelled or interrupted. Completed steps appear in `steps` keyed by step ID with stdout, stderr, exit code and truncation flags. A running step is only added after it finishes.', responses=ERRORS)
    def job(job_id: str):
        return service.get_job(job_id)

    @app.post('/api/v1/jobs/{job_id}/cancel', tags=['Jobs'], summary='Request asynchronous job cancellation', response_model=JobInfo,
              description='Requests cancellation of a queued/running job and returns the state observed immediately afterward (typically `cancelling`). The engine attempts to terminate the running process group; poll or wait for the final `cancelled` state. Already terminated jobs yield 409.', responses=ERRORS)
    async def cancel(job_id: str):
        return await service.cancel_job(job_id)

    @app.get('/api/v1/jobs/{job_id}/wait', tags=['Jobs'], summary='Wait up to a timeout for a job to finish', response_model=JobInfo,
             description='Holds this HTTP request until the in-process job task completes or `timeout_seconds` elapses. Returns the then-current job record in either case: **timeout is not a failure and the job continues running**. The limit is 3600 seconds. This is a bounded wait, not a durable worker queue or stream.', responses=ERRORS)
    async def wait(job_id: str, timeout_seconds: float = Query(default=60, gt=0, le=3600, description='Maximum seconds to wait before returning current state.')):
        return await service.wait_job(job_id, timeout_seconds)

    @app.delete('/api/v1/jobs/{job_id}', tags=['Jobs'], deprecated=True, summary='Job records cannot be deleted', response_model=DeletedResult,
                description='Deprecated for auditability: always returns HTTP 403; job history is immutable. Cancel a running job instead.', responses=ERRORS)
    def delete_job(job_id: str):
        return service.delete_job(job_id)

    return app
