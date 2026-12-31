"""Unprivileged control-plane client. All project operations travel into a VM."""
from __future__ import annotations
import asyncio
import http.client
import io
import json
import os
import socket
import sqlite3
import stat
import tarfile
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

from fastapi.responses import JSONResponse
from .errors import Conflict, Forbidden, InvalidOperation, ServiceError
from .vm_protocol import (GUEST_PROJECT, GUEST_TOKEN, MAX_BODY, MAX_REPLY,
                          read_json, send_line)


class Unavailable(ServiceError):
    status_code = 503
    code = 'VM_UNAVAILABLE'


class RunnerClient:
    def __init__(self, path):
        self.path = str(path)

    def _open_socket(self, timeout):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect(self.path)
            return sock
        except BaseException:
            sock.close()
            raise

    def connect(self, vm_id, op, timeout=300):
        sock = None
        try:
            sock = self._open_socket(timeout)
            send_line(sock, {'op': op, 'id': vm_id})
            result = read_json(sock)
            if result.get('ok') is not True:
                raise Unavailable(result.get('error', 'Runner rejected request'))
            return sock, result.get('result')
        except Unavailable:
            if sock is not None:
                sock.close()
            raise
        except (OSError, ValueError) as exc:
            if sock is not None:
                sock.close()
            raise Unavailable('Private Firecracker runner is unavailable') from exc

    def control(self, vm_id, op):
        sock, result = self.connect(vm_id, op, timeout=480 if op in ('start','start-internet') else 35 if op == 'stop' else 5)
        sock.close()
        if not isinstance(result, dict):
            raise Unavailable('Invalid runner response')
        return result

    def tunnel(self, vm_id):
        sock, _ = self.connect(vm_id, 'connect', timeout=10)
        return sock

    def request(self, vm_id, method, path, body=b'', content_type='application/json', timeout=3650):
        sock = self.tunnel(vm_id)
        sock.settimeout(timeout)
        conn = http.client.HTTPConnection('guest', timeout=timeout)
        conn.sock = sock
        try:
            conn.request(method, path, body=body, headers={
                'Authorization': 'Bearer ' + GUEST_TOKEN,
                'Content-Type': content_type, 'Connection': 'close'})
            response = conn.getresponse()
            raw = response.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise Unavailable('Guest response exceeded limit')
            # Guest headers/cookies/redirects are NOT trusted by the control plane.
            if response.status >= 300 and response.status < 400:
                raise Unavailable('Guest redirect refused')
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError) as exc:
                raise Unavailable('Invalid JSON response from guest') from exc
            return response.status, payload
        except (OSError, http.client.HTTPException) as exc:
            raise Unavailable('Guest service unavailable') from exc
        finally:
            conn.close()


def seed_archive(source: Path, legacy_history: Path | None = None):
    """Bounded first-import copy. Never follow symlinks or open special files."""
    output = io.BytesIO()
    skipped = total = count = 0
    if source.is_symlink() or not source.is_dir():
        raise InvalidOperation('Import source must be a real directory')
    with tarfile.open(fileobj=output, mode='w') as archive:
        for folder, dirs, names, fd in os.fwalk(source, follow_symlinks=False):
            rel = Path(folder).relative_to(source)
            for directory in list(dirs):
                st = os.stat(directory, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(st.st_mode):
                    dirs.remove(directory)
                    skipped += 1
                    continue
                count += 1
                if count > 20000:
                    raise InvalidOperation('Initial import exceeds 20,000 entries')
                item = tarfile.TarInfo(str(Path('workspace') / rel / directory))
                item.type = tarfile.DIRTYPE
                item.mode = 0o700
                archive.addfile(item)
            for name in names:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    skipped += 1
                    continue
                file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(file_fd, 'rb') as file:
                    current = os.fstat(file.fileno())
                    if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                        skipped += 1
                        continue
                    total += current.st_size
                    count += 1
                    if total > 64*1024*1024 or count > 20000:
                        raise InvalidOperation('Initial import is limited to 64 MiB / 20,000 entries')
                    item = tarfile.TarInfo(str(Path('workspace') / rel / name))
                    item.size = current.st_size
                    item.mode = current.st_mode & 0o777
                    archive.addfile(item, file)
            if count > 20000:
                raise InvalidOperation('Initial import exceeds 20,000 entries')
        # Preserve the old pipeline/version/job store via SQLite's consistent backup.
        if legacy_history and legacy_history.is_file() and not legacy_history.is_symlink():
            with tempfile.TemporaryDirectory() as temp:
                dest = Path(temp) / 'history.sqlite3'
                src = sqlite3.connect(legacy_history.as_uri() + '?mode=ro', uri=True)
                dst = sqlite3.connect(dest)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                size = dest.stat().st_size
                if total + size > 64*1024*1024:
                    raise InvalidOperation('Files and legacy history exceed the 64 MiB import limit')
                info = tarfile.TarInfo('history.sqlite3')
                info.size = size
                with dest.open('rb') as file:
                    archive.addfile(info, file)
    data = output.getvalue()
    if len(data) > MAX_BODY:
        raise InvalidOperation('Import archive exceeds size limit')
    return data, skipped


class VMGateway:
    """Runtime lifecycle and authenticated, bounded request proxy."""
    def __init__(self, registry, runner):
        self.registry = registry
        self.runner = runner
        self.online_allowed = os.getenv("FP_VM_ALLOW_INTERNET", "true").lower() == "true"
        self.locks = {}
        self.guard = threading.Lock()
        self.imports = registry.state_dir / 'vm-imports'
        self.imports.mkdir(exist_ok=True)

    def _lock(self, project_id):
        with self.guard:
            return self.locks.setdefault(project_id, threading.RLock())

    def identity(self, project_id, enabled=True):
        project = self.registry.get_project(project_id)
        if enabled and not project['enabled']:
            raise Forbidden('Project is disabled')
        return self.registry.runtime_id(project_id)

    def status(self, project_id):
        vm_id = self.identity(project_id, enabled=False)
        try:
            result = self.runner.control(vm_id, 'status')
        except Unavailable as exc:
            return {'state': 'unavailable', 'backend': 'firecracker', 'message': exc.message,
                    'persistent': True, 'network': 'offline'}
        if result['state'] not in ('running','starting','stopping'):
            result['network'] = self.registry.get_project(project_id)['network'] if self.online_allowed else 'offline'
        if result['state'] == 'running' and not (self.imports / vm_id).exists():
            result['state'] = 'needs_import'
        return result

    def add_templates(self, project_id, names):
        from .catalog import validate_selection
        with self._lock(project_id):
            return self._install(self.require_running(project_id),validate_selection(names))

    def _install(self, vm_id, names):
        from .catalog import definition
        result={'added':[], 'existing':[]}
        for key in names:
            code,_=self.runner.request(vm_id,'POST',f'/admin/api/v1/projects/{GUEST_PROJECT}/pipelines',
                json.dumps({'yaml':definition(key)}).encode(),timeout=15)
            if code not in (201,409):
                raise Unavailable('Error al instalar la plantilla '+key)
            result['added' if code==201 else 'existing'].append(key)
        return result

    def start(self, project_id):
        with self._lock(project_id):
            vm_id = self.identity(project_id)
            project = self.registry.get_project(project_id)
            # If a response was lost, guest seed-status prevents reimport.
            use_network = self.online_allowed and project['network'] == 'internet'
            self.runner.control(vm_id, 'start-internet' if use_network else 'start')
            code, info = self.runner.request(vm_id, 'GET', '/internal/seed-status', timeout=10)
            if code != 200 or not isinstance(info, dict):
                raise Unavailable('Guest seed status unavailable')
            skipped = 0
            if not info.get('seeded'):
                _, source = self.registry._resolve_directory(project['path'])
                history = self.registry.state_dir / 'projects' / project_id / 'history.sqlite3'
                try:
                    data, skipped = seed_archive(source, history)
                except (OSError, sqlite3.Error, tarfile.TarError) as exc:
                    raise InvalidOperation('Unable to prepare initial project import') from exc
                status, result = self.runner.request(vm_id, 'POST', '/internal/seed', data, 'application/x-tar', timeout=90)
                if status != 200 or not result.get('seeded'):
                    raise InvalidOperation('Guest import failed; original source is unchanged')
            if not (self.imports / vm_id).exists():
                self._install(vm_id,project['templates'])
                (self.imports / vm_id).touch(mode=0o600)
            return {**self.status(project_id), 'skipped_entries': skipped}

    def stop(self, project_id):
        with self._lock(project_id):
            vm_id = self.identity(project_id, enabled=False)
            # Stop is explicit; running jobs are interrupted, never silently restarted.
            return self.runner.control(vm_id, 'stop')

    def require_running(self, project_id):
        vm_id = self.identity(project_id)
        if not (self.imports / vm_id).exists():
            raise Conflict('Start and initialize the project microVM first')
        return vm_id

    async def forward(self, request, project_id, path):
        try:
            vm_id = self.require_running(project_id)
            if any(part in ('.', '..') for part in path.split('/')) or '\\' in path or '\x00' in path:
                raise InvalidOperation('Invalid route')
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BODY:
                    return JSONResponse({'message': 'Request too large'}, 413)
                data.extend(chunk)
            target = quote(path.rstrip('/'), safe='/-_~.')
            if request.url.query:
                target += '?' + request.url.query
            status, payload = await asyncio.to_thread(self.runner.request, vm_id,
                request.method, target, bytes(data), 'application/json')
            if status == 200 and path == f'/admin/api/v1/projects/{GUEST_PROJECT}/overview':
                payload = {**payload, **self.registry.get_project(project_id)}
            if status == 200 and path == '/api/v1/project':
                payload = {**payload, 'name': project_id}
            return JSONResponse(payload, status_code=status, headers={'Cache-Control': 'no-store'})
        except ServiceError as exc:
            return JSONResponse({'error': exc.code, 'message': exc.message}, exc.status_code)
        except (TypeError, ValueError, UnicodeError):
            return JSONResponse({'message': 'Invalid guest response'}, 502)

    async def websocket(self, ws, project_id, kind):
        """Forward authenticated WebSocket messages, never host credentials."""
        from websockets.asyncio.client import connect
        vm_id = self.require_running(project_id)
        sock = await asyncio.to_thread(self.runner.tunnel, vm_id)
        sock.setblocking(False)
        try:
            async with connect(f'ws://guest/admin/ws/{kind}/{GUEST_PROJECT}', sock=sock,
                               open_timeout=10, max_size=1024*1024, proxy=None) as guest:
                await guest.send(json.dumps({'token': GUEST_TOKEN}))
                async def inbound():
                    while True:
                        text = await ws.receive_text()
                        if len(text) > 16384:
                            return
                        await guest.send(text)
                async def outbound():
                    async for text in guest:
                        # Accept only JSON, not guest-controlled browser redirects, markup, etc.
                        await ws.send_json(json.loads(text))
                async def enabled():
                    while True:
                        await asyncio.sleep(1)
                        if not self.registry.get_project(project_id)['enabled']:
                            return
                tasks = [asyncio.create_task(fn()) for fn in (inbound, outbound, enabled)]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            sock.close()


def admin_vm_path(path):
    """Identify only existing execution endpoints. Registry and keys never leave host."""
    prefix = '/admin/api/v1/projects/'
    if not path.startswith(prefix):
        return None
    parts = path[len(prefix):].split('/')
    if len(parts) < 2 or not parts[0] or any(x in ('.', '..') for x in parts):
        return None
    tail = parts[1:]
    if tail[0] in ('files', 'directories', 'pipelines', 'jobs', 'overview', 'git'):
        return parts[0], prefix + GUEST_PROJECT + '/' + '/'.join(tail)
    return None
