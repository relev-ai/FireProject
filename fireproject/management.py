"""Multi-project HTTP adapter. Business operations are in ProjectRegistry / ProjectService."""
from __future__ import annotations
import contextvars
from typing import Literal
from .catalog import catalogue, validate_selection
from .errors import Forbidden, InvalidOperation
import base64
import binascii
import asyncio
import hmac
import os
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, Query
from fastapi.responses import FileResponse, JSONResponse, Response

from .version import __version__
from pydantic import BaseModel, Field
from fastapi.openapi.utils import get_openapi

from .errors import ServiceError, Conflict
from .http import create_app, DESCRIPTION
from .registry import ProjectRegistry
from .terminal import ShellManager

_current_project: contextvars.ContextVar = contextvars.ContextVar('fireproject_current_project')

class ProjectProxy:
    """Delegates existing project methods to the authenticated request's service.

    Enables reuse of all 21 documented existing routes without duplicating any logic.
    """
    def __getattr__(self, name):
        return getattr(_current_project.get(), name)

class TemplateSelection(BaseModel):
    templates: list[str] = Field(default_factory=list,max_length=32)

class ProjectCreate(TemplateSelection):
    network: Literal['internet','offline'] | None = None
    id: str = Field(description='Stable unique project slug, e.g. backend-api.', examples=['backend-api'])
    name: str = Field(description='Human-readable project name.', examples=['Backend API'])
    path: str = Field(description='Directory relative to the server projects root; absolute paths and traversal are refused.', examples=['backend'])
    description: str = Field(default='', max_length=2000, description='Human-readable purpose and context of the project.')
    create_directory: bool = Field(default=False, description='Create project directory if missing. Defaults to requiring an existing directory.')

class ProjectUpdate(BaseModel):
    network: Literal['internet','offline'] | None = None
    name: str | None = Field(default=None, description='New project display name.')
    description: str | None = Field(default=None, max_length=2000, description='Updated project purpose and context.')
    enabled: bool | None = Field(default=None, description='If false, immediately denies all project API keys.')

class ConsolePipelineBody(BaseModel):
    yaml: str = Field(description="Declarative pipeline definition, including id and steps.")

class ConsoleRunBody(BaseModel):
    inputs: dict = Field(default_factory=dict, description="Named inputs referenced by the pipeline.")
    target_step: str | None = Field(default=None, description="Optional step to run with its prerequisite closure.")
    wait_timeout_seconds: float = Field(default=0, ge=0, le=3600, description="Optional bounded wait. Zero (default) returns immediately; a positive value waits up to that many seconds. If it expires, the job continues running. Maximum 3600 seconds.")

class FileWriteBody(BaseModel):
    path: str
    expected_version: int
    content: str | None = None
    operation: str = 'replace'

class RestoreBody(BaseModel):
    path: str
    version: int
    expected_version: int

class UploadBody(BaseModel):
    path: str
    expected_version: int = 0
    base64: str

class DirectoryBody(BaseModel):
    path: str

class MoveBody(BaseModel):
    source: str
    destination: str

class ProtectionBody(BaseModel):
    path: str
    read_only: bool
    recursive: bool = False

class KeyCreate(BaseModel):
    name: str = Field(description='Descriptive label for the credential.', examples=['node-auth'])
    permissions: list[str] | None = Field(default=None, description='Explicit pipeline, job and file permissions. Firecracker requires files:read or files:write for filesystem operations. Omitted means legacy unrestricted access within this project.')

class ManagedProject(BaseModel):
    network: str
    templates: list[str]
    id: str = Field(description='Project identifier.')
    name: str = Field(description='Human-readable display name.')
    path: str = Field(description='Project directory relative to the server projects root.')
    description: str = Field(default='', description='Human-readable project description.')
    enabled: bool = Field(description='Whether project credentials are currently accepted.')
    created_at: str = Field(description='ISO-8601 project creation timestamp.')
    updated_at: str = Field(description='ISO-8601 project update timestamp.')

class ProjectCollection(BaseModel):
    projects: list[ManagedProject]

class ManagedKey(BaseModel):
    id: str
    project_id: str
    name: str
    suffix: str = Field(description='Last six characters, not the full secret.')
    created_at: str
    revoked_at: str | None
    permissions: list[str] | None = None

class KeyCollection(BaseModel):
    keys: list[ManagedKey]

class KeyIssued(BaseModel):
    id: str
    project_id: str
    name: str
    api_key: str = Field(description='Full project API key. Shown only in this creation response; store securely.')
    suffix: str
    created_at: str
    permissions: list[str] | None = None

class UnregisteredProject(BaseModel):
    deleted: bool
    id: str
    files_preserved: bool
    preserved_runtime_id: str | None = None

class RevokedKey(BaseModel):
    revoked: bool
    id: str

MANAGEMENT_DESCRIPTION = """
# FIREPROJECT — Multi-project management and isolated project APIs

FireProject manages a **projects root** containing multiple software projects. An administrator
creates a project binding a unique project id to a subdirectory of that root, and
issues one or more project-scoped API keys. A key can access **exactly one project**;
keys cannot administer FIREPROJECT or access files, jobs, or pipelines of another project.

## Administrative API

All `/admin/api/v1/**` endpoints require `Authorization: Bearer <FP_ADMIN_TOKEN>`.
Compose generates the admin token on first boot unless an explicit secret is set. Administrative
operations create, list, update, disable or unregister projects and issue, list or
revoke project keys. **Keys are displayed in plaintext only at creation time**;
only their SHA-256 fingerprints are stored. `DELETE` of a project removes its
registration and revokes its keys, **not the project files**. Keep the admin token
secret and use HTTPS when running over a network.

## Project-scoped API

Existing `/api/v1/**` filesystem/pipeline/job operations require `Authorization: Bearer <PROJECT_API_KEY>`. The administrator token does not grant project API access.
FireProject resolves the caller's project from that key; clients **do not select the
project via a path or request parameter**. This prevents using one node key to
address another project's files. Files are versioned individually, each write
requires `expected_version`, and stale writes return `409`.

## Frontend

The admin console also allows the administrator to author YAML pipelines, execute them, monitor project jobs and inspect step outputs through the dedicated `/admin/api/v1/projects/{project_id}/pipelines` and `/jobs` operations. These routes use the administrator Bearer token; project-specific API consumers continue to use their own scoped token.

Visit `/admin` for a browser-based administration page; enter the admin token
in its login field. The console keeps the token in sessionStorage for that tab until logout.
Use the templates endpoint at creation or add starter pipelines to a running project.
These definitions are internal by default and require an explicit run.
Set network to `offline` or `internet` at registration or with PATCH while stopped.

## Operational security

Compose runs project commands inside the project's microVM. Terminal and pipeline
commands share access to the guest disk and can use sudo inside the guest.
Treat the ability to write and run pipelines as administrative access to the VM.
The development flag `--unsafe-local` runs commands directly on the server.
Keep the management API private. Use HTTPS for remote access.

## Core project operations

""" + DESCRIPTION[DESCRIPTION.index("## File versions and optimistic concurrency"):DESCRIPTION.index("## Security and operational boundaries")] + DESCRIPTION[DESCRIPTION.index("## Typical client flow"):].replace("## Typical client flow", "## Typical scoped-client flow")


def create_management_app(registry: ProjectRegistry, admin_token: str, *, gateway=None, guest_project_id=None) -> FastAPI:
    if not admin_token or not admin_token.strip():
        raise ValueError('FP_ADMIN_TOKEN must be configured')
    online_allowed = gateway is not None and os.getenv('FP_VM_ALLOW_INTERNET','true').lower()=='true'
    app = create_app(ProjectProxy())
    app.title = 'FireProject — Multi-project Manager'
    app.version = '0.16.0'
    terminal_enabled = gateway is not None or os.environ.get('FP_ENABLE_TERMINAL', '').lower() in ('1','true','yes')
    shells = ShellManager(max_sessions=4)
    app.description = MANAGEMENT_DESCRIPTION
    app.summary = 'Administer projects, API keys, pipelines and jobs through scoped credentials'
    app.openapi_tags.extend([
        {'name':'Administration', 'description':'Bearer-admin-token protected project configuration.'},
        {'name':'API Keys', 'description':'Create and revoke project-scoped credentials; secrets returned once.'},
        {'name':'Console', 'description':'Administrator-only pipeline and job operations for a selected project.'}
    ])

    def needed_permission(path: str, method: str) -> str | None:
        # Normalize trailing slash before checking; scoped VM keys are deny-by-default.
        path = path.rstrip('/')
        if gateway is not None:
            if path == '/api/v1/project' and method == 'GET':
                return None
            if (path == '/api/v1/tree' or path == '/api/v1/changes' or path == '/api/v1/files' or path.startswith('/api/v1/files/')) and method == 'GET':
                return 'files:read'
            if path == '/api/v1/scan' or path == '/api/v1/directories' or path.startswith('/api/v1/files/'):
                return 'files:write'
        # Enforcement applies to every project-token route, including direct URL access.
        if path == '/api/v1/pipelines':
            return {'GET':'pipelines:list', 'POST':'pipelines:write', 'PUT':'pipelines:write'}.get(method)
        if path.startswith('/api/v1/pipelines/'):
            tail = path[len('/api/v1/pipelines/'):].strip('/').split('/')
            if len(tail) == 1:
                return {'GET':'pipelines:read', 'DELETE':'pipelines:delete'}.get(method)
            if len(tail) == 2 and tail[1] == 'runs' and method == 'POST':
                return 'pipelines:run'
        if path == '/api/v1/jobs':
            return 'jobs:read' if method == 'GET' else None
        if path.startswith('/api/v1/jobs/'):
            tail = path[len('/api/v1/jobs/'):].strip('/').split('/')
            if len(tail) == 1:
                return {'GET':'jobs:read', 'DELETE':'jobs:delete'}.get(method)
            if len(tail) == 2 and tail[1] == 'wait' and method == 'GET':
                return 'jobs:read'
            if len(tail) == 2 and tail[1] == 'cancel' and method == 'POST':
                return 'jobs:cancel'
        return 'route:denied' if gateway is not None else None

    @app.middleware('http')
    async def authenticate(request: Request, call_next):
        path = request.url.path
        if any(part in ('.', '..') for part in path.split('/')) or '\\' in path or '\x00' in path:
            return JSONResponse({'message':'Invalid route'}, status_code=400)
        if path.startswith('/admin/api/v1/') or path == '/admin/api/v1':
            supplied = request.headers.get('Authorization', '')
            prefix = 'Bearer '
            if not supplied.startswith(prefix) or not hmac.compare_digest(supplied[len(prefix):].encode(), admin_token.encode()):
                return JSONResponse({'error':'UNAUTHORIZED', 'message':'Valid administrator Bearer token required'}, status_code=401,
                                    headers={'WWW-Authenticate':'Bearer'})
            if gateway is not None:
                from .vm_gateway import admin_vm_path
                route = admin_vm_path(path)
                if route:
                    return await gateway.forward(request, *route)
        elif path.startswith('/api/v1/') or path == '/api/v1':
            supplied = request.headers.get('Authorization', '')
            prefix = 'Bearer '
            key = supplied[len(prefix):] if supplied.startswith(prefix) else ''
            if guest_project_id is not None and hmac.compare_digest(key.encode(), admin_token.encode()):
                credentials = {'project_id': guest_project_id, 'permissions': None}
            else:
                credentials = registry.key_credentials(key)
            if not credentials:
                return JSONResponse({'error':'UNAUTHORIZED', 'message':'Valid project Bearer token required'}, status_code=401, headers={'WWW-Authenticate':'Bearer'})
            required = needed_permission(path, request.method)
            allowed = credentials['permissions']
            if required and allowed is not None and required not in allowed:
                return JSONResponse({'error':'FORBIDDEN', 'message':'API key lacks permission: '+required}, status_code=403)
            if gateway is not None:
                return await gateway.forward(request, credentials['project_id'], path)
            try:
                service = registry.project_service(credentials['project_id'])
            except ServiceError as exc:
                return JSONResponse({'error':exc.code, 'message':exc.message}, status_code=exc.status_code)
            context_token = _current_project.set(service)
            try:
                return await call_next(request)
            finally:
                _current_project.reset(context_token)
        return await call_next(request)

    @app.get('/admin/api/v1/server', tags=['Administration'], summary='Get FireProject build version')
    def server_info():
        return {'name':'FireProject', 'version':app.version, 'terminal_enabled':terminal_enabled,
                'internet_allowed': online_allowed, 'runtime': 'firecracker' if gateway is not None else 'local'}

    @app.get('/', include_in_schema=False)
    def home():
        from fastapi.responses import RedirectResponse
        return RedirectResponse('/admin')

    if gateway is not None:
        @app.get('/admin/api/v1/templates', tags=['Administration'])
        def catalog():
            return {'templates':catalogue()}

        @app.post('/admin/api/v1/projects/{project_id}/templates', tags=['Administration'])
        def use_templates(project_id: str, body: TemplateSelection):
            return gateway.add_templates(project_id,body.templates)

        @app.get('/admin/api/v1/projects/{project_id}/vm', tags=['Administration'])
        def vm_status(project_id: str):
            return gateway.status(project_id)

        @app.post('/admin/api/v1/projects/{project_id}/vm/start', tags=['Administration'])
        def vm_start(project_id: str):
            return gateway.start(project_id)

        @app.post('/admin/api/v1/projects/{project_id}/vm/stop', tags=['Administration'])
        def vm_stop(project_id: str):
            return gateway.stop(project_id)

    @app.get('/admin', include_in_schema=False)
    def dashboard():
        html = (Path(__file__).parent / 'static' / 'admin.html').read_text(encoding='utf-8').replace('v0.0.0', 'v' + __version__)
        return Response(html, media_type='text/html',
                            headers={'Cache-Control':'no-store', 'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})

    @app.get('/admin/mark.svg', include_in_schema=False)
    def dashboard_logo():
        return FileResponse(Path(__file__).parent / 'static' / 'mark.svg', media_type='image/svg+xml', headers={'Cache-Control':'public, max-age=86400'})

    @app.get('/admin/app.js', include_in_schema=False)
    def dashboard_js():
        return FileResponse(Path(__file__).parent / 'static' / 'admin.js', media_type='text/javascript', headers={'Cache-Control':'no-store'})

    @app.get('/admin/studio.js', include_in_schema=False)
    def studio_js():
        return FileResponse(Path(__file__).parent / 'static' / 'studio.js', media_type='text/javascript', headers={'Cache-Control':'no-store'})

    @app.get('/admin/app.css', include_in_schema=False)
    def dashboard_css():
        return FileResponse(Path(__file__).parent / 'static' / 'admin.css', media_type='text/css', headers={'Cache-Control':'no-store'})

    @app.get('/admin/vendor/{name}', include_in_schema=False)
    def terminal_asset(name: str):
        from fastapi import HTTPException
        allowed = {'xterm.js':'text/javascript', 'xterm-fit.js':'text/javascript',
                   'xterm.css':'text/css'}
        if name not in allowed:
            raise HTTPException(404)
        return FileResponse(Path(__file__).parent / 'static' / name, media_type=allowed[name],
                            headers={'Cache-Control':'public, max-age=86400', 'X-Content-Type-Options':'nosniff'})

    @app.get('/admin/workspace.js', include_in_schema=False)
    def workspace_js():
        return FileResponse(Path(__file__).parent / 'static' / 'workspace.js', media_type='text/javascript', headers={'Cache-Control':'no-store'})

    @app.websocket('/admin/ws/terminal/{project_id}')
    async def terminal_socket(ws: WebSocket, project_id: str):
        # WebSocket middleware does not go through the HTTP bearer check. Instead,
        # authenticate FIRST, before spawning a shell. Never accept a token in URL.
        await ws.accept()
        session = None
        reader = None
        try:
            if not terminal_enabled:
                await ws.send_json({'type':'error','message':'Terminal disabled by administrator'})
                await ws.close(code=4403)
                return
            initial = await asyncio.wait_for(ws.receive_json(), timeout=5)
            supplied = initial.get('token', '') if isinstance(initial, dict) else ''
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), admin_token.encode()):
                await ws.close(code=4401)
                return
            project = registry.get_project(project_id)
            if not project['enabled']:
                await ws.close(code=4403)
                return
            if gateway is not None:
                await gateway.websocket(ws, project_id, 'terminal')
                await ws.close()
                return
            # Resolve registered path without letting clients choose a cwd.
            cwd = registry.project_service(project_id).files.root
            session = shells.create(cwd)
            await ws.send_json({'type':'ready'})
            async def send_output():
                import select
                import codecs
                decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                while True:
                    readable, _, _ = await asyncio.to_thread(select.select, [session.master], [], [], .25)
                    if readable:
                        try:
                            chunk = os.read(session.master, 4096)
                        except OSError:
                            break
                        if not chunk:
                            break
                        await ws.send_json({'type':'output','data':decoder.decode(chunk)})
                    elif session.process.poll() is not None:
                        break
                await ws.send_json({'type':'closed'})
            async def receive_input():
                while True:
                    body = await ws.receive_json()
                    if not isinstance(body, dict):
                        continue
                    if body.get('type') == 'resize':
                        rows, cols = body.get('rows'), body.get('cols')
                        if type(rows) is int and type(cols) is int:
                            session.resize(rows, cols)
                    elif body.get('type') == 'input':
                        data = body.get('data', '')
                        if isinstance(data, str) and len(data) <= 8192:
                            await asyncio.to_thread(session.write, data)
            reader = asyncio.create_task(send_output())
            writer = asyncio.create_task(receive_input())
            try:
                await asyncio.wait((reader, writer), return_when=asyncio.FIRST_COMPLETED)
            finally:
                reader.cancel()
                writer.cancel()
                await asyncio.gather(reader, writer, return_exceptions=True)
                try:
                    await ws.close()
                except Exception:
                    pass
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except Exception:
            if ws.client_state.name == 'CONNECTED':
                try:
                    await ws.send_json({'type':'error','message':'Terminal session ended'})
                except Exception:
                    pass
        finally:
            if session:
                await asyncio.to_thread(shells.close, session.id)
            if reader:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)

    @app.get('/admin/api/v1/projects', response_model=ProjectCollection, tags=['Administration'], summary='List registered projects',
             description='Lists all configured projects with their id, name, directory relative to the server projects root and enabled flag. Requires the administrator Bearer token.')
    def list_projects():
        return registry.list_projects()

    @app.post('/admin/api/v1/projects', response_model=ManagedProject, tags=['Administration'], status_code=201, summary='Register a new project',
              description='Registers a project directory under the configured projects root. Rejects absolute paths, traversal and overlapping project roots. Optionally creates a missing directory. This operation does not create an API key.')
    def create_project(body: ProjectCreate):
        mode=body.network or ('internet' if online_allowed else 'offline')
        if mode=='internet' and not online_allowed:
            raise Forbidden('Internet disabled by server policy')
        if body.templates and gateway is None:
            raise InvalidOperation('Templates require a microVM')
        return registry.create_project(body.id,body.name,body.path,body.create_directory,body.description,
                                       templates=body.templates,network=mode)

    @app.get('/admin/api/v1/projects/{project_id}', response_model=ManagedProject, tags=['Administration'], summary='Get project configuration',
             description='Returns metadata and enabled state for one registered project. Does not reveal API key secrets.')
    def get_project(project_id: str):
        return registry.get_project(project_id)

    @app.patch('/admin/api/v1/projects/{project_id}', response_model=ManagedProject, tags=['Administration'], summary='Update project configuration',
               description='Change a project name or enabled state. Disabling a project blocks all associated API keys immediately. Directory changes are intentionally unsupported to prevent corrupting versioned histories.')
    def update_project(project_id: str, body: ProjectUpdate):
        if body.network=='internet' and not online_allowed:
            raise Forbidden('Internet disabled by server policy')
        if gateway is not None:
            with gateway._lock(project_id):
                if body.network and body.network!=registry.get_project(project_id)['network']:
                    if gateway.status(project_id)['state'] not in ('new','stopped','error'):
                        raise Conflict('Stop the machine before changing its network.')
                return registry.update_project(project_id,**body.model_dump(exclude_none=True))
        return registry.update_project(project_id, name=body.name, enabled=body.enabled, description=body.description)

    @app.delete('/admin/api/v1/projects/{project_id}', response_model=UnregisteredProject, tags=['Administration'], summary='Unregister project and revoke all keys',
                description='Removes the project registration and associated API keys. Project filesystem contents and historical SQLite state are preserved. Do not delete a project while it has active jobs.')
    def delete_project(project_id: str):
        if gateway is not None:
            with gateway._lock(project_id):
                state = gateway.status(project_id)['state']
                if state not in ('new', 'stopped', 'error'):
                    raise Conflict('Stop the project VM before unregistering it')
                runtime_id = registry.runtime_id(project_id)
                return {**registry.delete_project(project_id), 'preserved_runtime_id': runtime_id}
        return registry.delete_project(project_id)

    @app.get('/admin/api/v1/projects/{project_id}/overview', tags=['Administration'],
             summary='Get filesystem statistics and local Git tracking status',
             description='Returns file/directory counts, total file bytes, latest filesystem mtime and Git metadata. Skips .git and symbolic links. Git sync information uses local remote-tracking refs only; it never fetches and MUST NOT be interpreted as verified remote freshness.')
    def project_overview(project_id: str):
        if gateway is not None:
            raise Conflict('Project operations require the microVM')
        return registry.project_overview(project_id)

    @app.post('/admin/api/v1/projects/{project_id}/git/refresh', tags=['Administration'],
              summary='Explicitly check GitLab/Git remote',
              description='Fetches origin remote-tracking refs with a 20-second timeout (requires configured Git credentials) and returns branch synchronization information. Changes only Git tracking refs, not working files. This is deliberately never run automatically on page load.')
    def project_git_refresh(project_id: str):
        if gateway is not None:
            raise Conflict('Project operations require the microVM')
        return registry.refresh_git_remote(project_id)

    @app.get('/admin/api/v1/projects/{project_id}/keys', response_model=KeyCollection, tags=['API Keys'], summary='List project API keys',
             description='Lists key identifiers, labels, masked suffixes, issuance and revocation dates. Secret values are never returned after creation.')
    def list_keys(project_id: str):
        return registry.list_keys(project_id)

    @app.post('/admin/api/v1/projects/{project_id}/keys', response_model=KeyIssued, tags=['API Keys'], status_code=201, summary='Issue a scoped project API key',
              description='Creates a cryptographically random API key restricted to exactly this project. The `api_key` field appears **once**, in this response; copy it immediately and store it securely. Use it as `Authorization: Bearer <PROJECT_API_KEY>` to call `/api/v1/**`.')
    def create_key(project_id: str, body: KeyCreate):
        return registry.create_key(project_id, body.name, body.permissions)

    @app.delete('/admin/api/v1/projects/{project_id}/keys/{key_id}', response_model=RevokedKey, tags=['API Keys'], summary='Revoke an API key immediately',
                description='Revokes the selected key for this project. Future API requests using that key fail with 401. Other keys for the same project remain valid.')
    def revoke_key(project_id: str, key_id: str):
        return registry.revoke_key(project_id, key_id)

    # Admin console endpoints: project selected by path and authorized by the administrator token.
    # The business logic remains in ProjectService, rather than being duplicated here.
    def console_service(project_id: str):
        if gateway is not None:
            raise Conflict('Project operations require the microVM')
        return registry.project_service(project_id)

    @app.get('/admin/api/v1/projects/{project_id}/files', tags=['Workspace'])
    def console_files(project_id: str, path: str = '', recursive: bool = False):
        return console_service(project_id).list_files(path, recursive)

    @app.get('/admin/api/v1/projects/{project_id}/files/content', tags=['Workspace'])
    def console_file(project_id: str, path: str, version: int | None = None):
        return console_service(project_id).read_file(path, version=version)

    @app.patch('/admin/api/v1/projects/{project_id}/files/content', tags=['Workspace'])
    def console_write_file(project_id: str, body: FileWriteBody):
        return console_service(project_id).write_file(body.path, body.expected_version, body.content, body.operation)

    @app.post('/admin/api/v1/projects/{project_id}/files/restore', tags=['Workspace'])
    def console_restore_file(project_id: str, body: RestoreBody):
        return console_service(project_id).restore_file(body.path, body.version, body.expected_version)

    @app.post('/admin/api/v1/projects/{project_id}/files/upload', tags=['Workspace'])
    def console_upload_file(project_id: str, body: UploadBody):
        if len(body.base64) > 8 * 1024 * 1024:
            from .errors import InvalidOperation
            raise InvalidOperation('Upload too large')
        try: data = base64.b64decode(body.base64, validate=True)
        except (binascii.Error, ValueError):
            from .errors import InvalidOperation
            raise InvalidOperation('Invalid base64')
        return console_service(project_id).upload_file(body.path, body.expected_version, data)

    @app.get('/admin/api/v1/projects/{project_id}/files/binary', tags=['Workspace'])
    def console_binary_file(project_id: str, path: str):
        return console_service(project_id).read_binary(path)

    @app.get('/admin/api/v1/projects/{project_id}/files/search', tags=['Workspace'])
    def console_search_file(project_id: str, q: str, regex: bool = False, limit: int = 100):
        return console_service(project_id).search_files(q, regex, limit)

    @app.get('/admin/api/v1/projects/{project_id}/files/history', tags=['Workspace'])
    def console_file_history(project_id: str, path: str):
        return console_service(project_id).file_history(path)

    @app.get('/admin/api/v1/projects/{project_id}/files/diff', tags=['Workspace'])
    def console_file_diff(project_id: str, path: str, from_version: int, to_version: int):
        return console_service(project_id).file_diff(path, from_version, to_version)

    @app.post('/admin/api/v1/projects/{project_id}/directories', tags=['Workspace'], status_code=201)
    def console_mkdir(project_id: str, body: DirectoryBody):
        return console_service(project_id).create_directory(body.path)

    @app.delete('/admin/api/v1/projects/{project_id}/directories', tags=['Workspace'])
    def console_rmdir(project_id: str, path: str, recursive: bool = False):
        return console_service(project_id).delete_directory(path, recursive)

    @app.post('/admin/api/v1/projects/{project_id}/files/copy', tags=['Workspace'])
    def console_copy(project_id: str, body: MoveBody):
        return console_service(project_id).copy_path(body.source, body.destination)

    @app.post('/admin/api/v1/projects/{project_id}/files/move', tags=['Workspace'])
    def console_move(project_id: str, body: MoveBody):
        return console_service(project_id).move_path(body.source, body.destination)

    @app.get('/admin/api/v1/projects/{project_id}/files/protections', tags=['Workspace'])
    def console_protections(project_id: str):
        return console_service(project_id).list_protections()

    @app.put('/admin/api/v1/projects/{project_id}/files/protections', tags=['Workspace'])
    def console_protect(project_id: str, body: ProtectionBody):
        return console_service(project_id).set_protection(body.path, body.read_only, body.recursive)

    @app.get('/admin/api/v1/projects/{project_id}/pipelines', tags=['Console'],
             summary='List pipelines for a managed project',
             description='Administrator-only operation used by the management console. Returns the pipelines registered under a specific project.')
    def console_pipelines(project_id: str):
        return console_service(project_id).list_pipelines()

    @app.get('/admin/api/v1/projects/{project_id}/pipelines/{pipeline_id}', tags=['Console'],
             summary='Inspect a pipeline', description='Retrieve a pipeline YAML definition and timestamps for editing.')
    def console_pipeline(project_id: str, pipeline_id: str):
        return console_service(project_id).get_pipeline(pipeline_id)

    @app.post('/admin/api/v1/projects/{project_id}/pipelines/validate', tags=['Console'],
              summary='Validate a YAML pipeline without saving it',
              description='Parses and validates the pipeline schema, step IDs, commands, arguments, environment and references. Does not execute or persist the pipeline. Administrator Bearer token required.')
    def console_validate_pipeline(project_id: str, body: ConsolePipelineBody):
        from .pipelines import validate_pipeline
        console_service(project_id)
        return {'valid': True, 'definition': validate_pipeline(body.yaml)}

    @app.post('/admin/api/v1/projects/{project_id}/pipelines', tags=['Console'], status_code=201,
              summary='Create a pipeline', description='Validates and persists a new YAML pipeline definition; rejects duplicate IDs.')
    def console_create_pipeline(project_id: str, body: ConsolePipelineBody):
        return console_service(project_id).create_pipeline(body.yaml)

    @app.put('/admin/api/v1/projects/{project_id}/pipelines', tags=['Console'],
             summary='Create or update pipeline', description='Validates and saves a YAML pipeline. If the ID exists, replaces its definition.')
    def console_put_pipeline(project_id: str, body: ConsolePipelineBody):
        return console_service(project_id).upsert_pipeline(body.yaml)

    @app.delete('/admin/api/v1/projects/{project_id}/pipelines/{pipeline_id}', tags=['Console'],
                summary='Delete a pipeline', description='Removes a pipeline definition without deleting jobs already created from it.')
    def console_delete_pipeline(project_id: str, pipeline_id: str):
        return console_service(project_id).delete_pipeline(pipeline_id)

    @app.post(
        '/admin/api/v1/projects/{project_id}/pipelines/{pipeline_id}/runs',
        tags=['Console'], status_code=202,
        summary='Launch a pipeline with optional bounded waiting',
        description=(
            'Starts a pipeline job and optionally waits for completion. '
            '`wait_timeout_seconds` defaults to 0 and returns HTTP 202 immediately. '
            'If a positive timeout is supplied and the job finishes in time, returns '
            'HTTP 200 with its final result (succeeded or failed). If the timeout '
            'expires, returns HTTP 202 with the current job; execution continues '
            'in the background. Maximum wait: 3600 seconds.'
        ),
        responses={200: {'description': 'The job reached a terminal state within the requested wait.'}},
    )
    async def console_run_pipeline(project_id: str, pipeline_id: str, body: ConsoleRunBody):
        service = console_service(project_id)
        job = service.run_pipeline(pipeline_id, body.inputs, body.target_step, allow_internal=True)
        if body.wait_timeout_seconds > 0:
            job = await service.wait_job(job['id'], body.wait_timeout_seconds)
            if job['status'] in ('succeeded', 'failed', 'cancelled', 'interrupted'):
                return JSONResponse(status_code=200, content=job)
        return JSONResponse(status_code=202, content=job)

    @app.websocket('/admin/ws/jobs/{project_id}')
    async def console_jobs_socket(ws: WebSocket, project_id: str):
        # Authenticated change stream for the admin console. The server observes
        # job snapshots and emits only when their state/results change.
        await ws.accept()
        try:
            initial = await asyncio.wait_for(ws.receive_json(), timeout=5)
            supplied = initial.get('token', '') if isinstance(initial, dict) else ''
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), admin_token.encode()):
                await ws.close(code=4401)
                return
            project = registry.get_project(project_id)
            if not project['enabled']:
                await ws.close(code=4403)
                return
            if gateway is not None:
                await gateway.websocket(ws, project_id, 'jobs')
                await ws.close()
                return
            service = console_service(project_id)
            previous = None
            while True:
                jobs = service.list_jobs(200).get('jobs', [])
                snapshot = [(j.get('id'), j.get('status'), j.get('updated_at'), j.get('finished_at')) for j in jobs]
                if snapshot != previous:
                    await ws.send_json({'type': 'jobs.changed', 'jobs': snapshot})
                    previous = snapshot
                try:
                    message = await asyncio.wait_for(ws.receive(), timeout=1.0)
                    if message['type'] == 'websocket.disconnect':
                        return
                except asyncio.TimeoutError:
                    pass
        except (WebSocketDisconnect, asyncio.TimeoutError):
            return
        except Exception:
            try:
                await ws.close(code=1011)
            except Exception:
                pass

    @app.get('/admin/api/v1/projects/{project_id}/jobs', tags=['Console'],
             summary='List project jobs', description='Returns recent jobs for the project, including status and per-step results.')
    def console_jobs(project_id: str, limit: int = 200):
        return console_service(project_id).list_jobs(limit)

    @app.get('/admin/api/v1/projects/{project_id}/jobs/{job_id}', tags=['Console'],
             summary='Inspect a job', description='Returns status, inputs, results, stdout/stderr, errors and timestamps.')
    def console_job(project_id: str, job_id: str):
        return console_service(project_id).get_job(job_id)

    @app.get('/admin/api/v1/projects/{project_id}/jobs/{job_id}/wait', tags=['Console'],
             summary='Wait for a job', description='Waits up to the specified number of seconds for completion.')
    async def console_wait_job(project_id: str, job_id: str, timeout_seconds: float = 60):
        return await console_service(project_id).wait_job(job_id, timeout_seconds)

    @app.post('/admin/api/v1/projects/{project_id}/jobs/{job_id}/cancel', tags=['Console'],
              summary='Cancel a job', description='Requests cancellation of a queued or running project job.')
    async def console_cancel_job(project_id: str, job_id: str):
        return await console_service(project_id).cancel_job(job_id)

    @app.delete('/admin/api/v1/projects/{project_id}/jobs/{job_id}', tags=['Console'],
                summary='Delete a finished job', description='Deletes job history only if the job is in a terminal state.')
    def console_delete_job(project_id: str, job_id: str):
        return console_service(project_id).delete_job(job_id)

    original_openapi = app.openapi
    def documented_openapi():
        if app.openapi_schema:
            return app.openapi_schema
        schema = original_openapi()
        schema.setdefault('components', {}).setdefault('securitySchemes', {}).update({
            'ProjectBearer':{'type':'http', 'scheme':'bearer', 'bearerFormat':'opaque',
                             'description':'Project-scoped token issued by the administration API. Different from FP_ADMIN_TOKEN.'},
            'AdminBearer':{'type':'http', 'scheme':'bearer', 'description':'FP_ADMIN_TOKEN from server environment.'},
        })
        for path, operations in schema['paths'].items():
            for verb, operation in operations.items():
                if path.startswith('/admin/api/v1/'):
                    operation['security'] = [{'AdminBearer':[]}]
                elif path.startswith('/api/v1/'):
                    operation['security'] = [{'ProjectBearer':[]}]
                else:
                    continue
                operation.setdefault('responses', {})['401'] = {
                    'description':'Absent, invalid or revoked credentials.'}
        app.openapi_schema = schema
        return schema
    app.openapi = documented_openapi
    return app
