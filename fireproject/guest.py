"""The only execution plane in a microVM. No host paths or host credentials."""
from __future__ import annotations
import asyncio
import io
import os
import shutil
import socket
import tarfile
import tempfile
import threading
from pathlib import Path
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse
from .management import create_management_app
from .registry import ProjectRegistry
from .vm_protocol import GUEST_PROJECT, GUEST_TOKEN, GUEST_PORT, MAX_BODY, relay

WORK_DIR = Path('/var/lib/fireproject/projects')
STATE_DIR = Path('/var/lib/fireproject/state')


def create_guest_app(work_dir=WORK_DIR, state_dir=STATE_DIR):
    work_dir, state_dir = Path(work_dir), Path(state_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    registry = ProjectRegistry(work_dir, state_dir)
    try:
        registry.get_project(GUEST_PROJECT)
    except Exception as exc:
        from .errors import NotFound
        if not isinstance(exc, NotFound):
            raise
        registry.create_project(GUEST_PROJECT, 'Workspace', GUEST_PROJECT, True)
    marker = state_dir / 'seed-complete'
    app = create_management_app(registry, GUEST_TOKEN, guest_project_id=GUEST_PROJECT)
    seed_lock = asyncio.Lock()
    pending = work_dir / '.seed-pending'
    target = work_dir / GUEST_PROJECT

    def finish_import():
        # A committed staging directory is the recovery journal. Each rename
        # consumes one entry, so a reboot can repeat this without overwriting.
        workspace = pending / 'workspace'
        if workspace.exists():
            if target.exists():
                if any(target.iterdir()):
                    raise ValueError('Import target contains files')
                target.rmdir()
            workspace.replace(target)
        if not target.is_dir():
            raise ValueError('Workspace import missing')
        history = pending / 'history.sqlite3'
        if history.is_file():
            dest = state_dir / 'projects' / GUEST_PROJECT / 'history.sqlite3'
            dest.parent.mkdir(parents=True, exist_ok=True)
            history.replace(dest)
        with marker.open('ab') as file:
            file.flush()
            os.fsync(file.fileno())
        shutil.rmtree(pending, ignore_errors=True)

    if pending.is_dir() and not marker.exists():
        finish_import()

    @app.middleware('http')
    async def require_seed(request, call_next):
        if request.url.path.startswith(('/admin/api/v1/projects/', '/api/v1/')) and not marker.exists():
            return JSONResponse({'message': 'Project import is not complete'}, 409)
        return await call_next(request)

    @app.get('/internal/seed-status', include_in_schema=False)
    async def seed_status():
        return {'seeded': marker.exists()}

    @app.post('/internal/seed', include_in_schema=False)
    async def seed(request: Request):
        # Accessible only via localhost/vsock in the guest. The seed is a one-time copy.
        if request.headers.get('authorization') != 'Bearer ' + GUEST_TOKEN:
            return JSONResponse({'message': 'Unauthorized'}, 401)
        async with seed_lock:
            if marker.exists():
                return {'seeded': True}
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BODY:
                    return JSONResponse({'message': 'Import exceeds 72 MiB'}, 413)
                data.extend(chunk)
            if pending.is_dir():
                try:
                    finish_import()
                    return {'seeded': True}
                except (ValueError, OSError):
                    return JSONResponse({'message': 'Pending import cannot be recovered'}, 409)
            if any(target.iterdir()):
                return JSONResponse({'message': 'Import target is not empty; refusing overwrite'}, 409)
            staging = Path(tempfile.mkdtemp(prefix='.seed-', dir=work_dir))
            try:
                workspace_stage = staging / 'workspace'
                workspace_stage.mkdir()
                with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
                    seen = set()
                    total = 0
                    for member in archive:
                        rel = Path(member.name)
                        if (rel.is_absolute() or '..' in rel.parts or not rel.parts or
                            member.name in seen or not (member.isfile() or member.isdir())):
                            raise ValueError('Unsafe archive member')
                        seen.add(member.name)
                        total += member.size
                        if total > MAX_BODY or len(seen) > 20000:
                            raise ValueError('Import limits exceeded')
                        # Extract only plain files and directories, without archived ownership.
                        if rel.parts[0] != 'workspace' and not (rel.as_posix() == 'history.sqlite3' and member.isfile()):
                            raise ValueError('Unexpected import entry')
                        out = staging / rel
                        if member.isdir():
                            out.mkdir(parents=True, exist_ok=True)
                        else:
                            out.parent.mkdir(parents=True, exist_ok=True)
                            with archive.extractfile(member) as src, out.open('xb') as dst:
                                shutil.copyfileobj(src, dst, 65536)
                            out.chmod(0o700 if member.mode & 0o111 else 0o600)
                # Commit staging to a recoverable location, then complete each rename.
                staging.replace(pending)
                finish_import()
                return {'seeded': True}
            except (ValueError, OSError, tarfile.TarError):
                if not target.exists():
                    target.mkdir()
                return JSONResponse({'message': 'Import failed; verify source and available disk space'}, 400)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
    return app


def vsock_bridge():
    """Only accept host-initiated vsock connections; forward to in-guest loopback."""
    listener = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    listener.bind((socket.VMADDR_CID_ANY, GUEST_PORT))
    listener.listen(64)
    slots = threading.BoundedSemaphore(64)
    def handle(conn):
        try:
            with conn, socket.create_connection(('127.0.0.1', GUEST_PORT), timeout=5) as local:
                local.settimeout(3700)
                conn.settimeout(3700)
                relay(conn, local)
        except OSError:
            pass
        finally:
            slots.release()
    while True:
        conn, addr = listener.accept()
        if addr[0] != socket.VMADDR_CID_HOST or not slots.acquire(False):
            conn.close()
            continue
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


def main():
    os.environ['FIREPROJECT_ENABLE_TERMINAL'] = '1'
    app = create_guest_app()
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=GUEST_PORT,
                                          access_log=False, ws_max_size=1024*1024,
                                          limit_concurrency=64))
    def bridge_when_ready():
        import time
        while not server.started and not server.should_exit:
            time.sleep(.1)
        if server.started:
            vsock_bridge()
    threading.Thread(target=bridge_when_ready, daemon=True).start()
    server.run()


if __name__ == '__main__':
    main()
