"""Project registry and scoped API credentials. Transport-neutral administration facade."""
from __future__ import annotations
import hashlib
import hmac
import re
import secrets
import json
import subprocess
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .errors import Conflict, Forbidden, InvalidOperation, NotFound
from .service import ProjectService

SLUG = re.compile(r'^[a-z][a-z0-9_-]{1,63}$')

def utcnow():
    return datetime.now(timezone.utc).isoformat()

class ProjectRegistry:
    """Manages projects and keys without exposing transport-specific concepts.

    Key secrets are returned only once at creation; SHA-256 digests are persisted.
    API clients are scoped to exactly one project through key lookup.
    """
    def __init__(self, projects_root: str | Path, state_dir: str | Path,
                 allowed_executables: set[str] | None = None, max_job_history: int = 200):
        self.projects_root = Path(projects_root).expanduser().resolve(strict=True)
        if not self.projects_root.is_dir():
            raise ValueError('Projects root must be a directory')
        self.state_dir = Path(state_dir).expanduser().resolve()
        if self.state_dir == self.projects_root or self.projects_root in self.state_dir.parents:
            raise ValueError('State directory must reside outside projects root')
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / 'registry.sqlite3'
        self.lock = threading.RLock()
        self.allowed_executables = allowed_executables  # None permits installed executables; an explicit set restricts them.
        if max_job_history < 1:
            raise ValueError("max_job_history must be >= 1")
        self.max_job_history = max_job_history
        self._services: dict[str, ProjectService] = {}
        with self._db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, relative_path TEXT NOT NULL UNIQUE,
                    enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_keys (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL,
                    fingerprint TEXT NOT NULL UNIQUE, suffix TEXT NOT NULL,
                    created_at TEXT NOT NULL, revoked_at TEXT,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                CREATE INDEX IF NOT EXISTS idx_project_keys_project ON project_keys(project_id);
            ''')
            columns = {r["name"] for r in db.execute("PRAGMA table_info(projects)")}
            if "description" not in columns:
                db.execute("ALTER TABLE projects ADD COLUMN description TEXT NOT NULL DEFAULT ''")
            if "network" not in columns:
                db.execute("ALTER TABLE projects ADD COLUMN network TEXT NOT NULL DEFAULT 'offline'")
            if "templates" not in columns:
                db.execute("ALTER TABLE projects ADD COLUMN templates TEXT NOT NULL DEFAULT '[]'")
            if "runtime_id" not in columns:
                db.execute("ALTER TABLE projects ADD COLUMN runtime_id TEXT")
            for row in db.execute("SELECT id FROM projects WHERE runtime_id IS NULL").fetchall():
                db.execute("UPDATE projects SET runtime_id=? WHERE id=?", ("vm-" + uuid.uuid4().hex, row["id"]))
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_runtime ON projects(runtime_id)")
            key_columns = {r["name"] for r in db.execute("PRAGMA table_info(project_keys)")}
            if "permissions" not in key_columns:
                # Existing credentials retain their historical access; rotate them to restrict.
                db.execute("ALTER TABLE project_keys ADD COLUMN permissions TEXT NOT NULL DEFAULT 'null'")

    @contextmanager
    def _db(self):
        with self.lock:
            db = sqlite3.connect(self.db_path, timeout=30)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def _resolve_directory(self, relative_path: str):
        if not relative_path or '\\' in relative_path or '\x00' in relative_path:
            raise InvalidOperation('Invalid project directory')
        path = Path(relative_path)
        if path.is_absolute() or not path.parts or any(part in ('.', '..') for part in path.parts):
            raise InvalidOperation('Project directory must be relative to --root')
        target = self.projects_root / path
        cursor = self.projects_root
        for part in path.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise Forbidden('Symlinks are not supported in project roots')
        if not target.resolve().is_relative_to(self.projects_root):
            raise Forbidden('Project directory escapes projects root')
        return path.as_posix(), target

    def _project(self, row):
        return {'id':row['id'], 'name':row['name'], 'path':row['relative_path'],
                'description':row['description'], 'network':row['network'], 'templates':json.loads(row['templates']), 'enabled':bool(row['enabled']), 'created_at':row['created_at'], 'updated_at':row['updated_at']}

    def create_project(self, project_id: str, name: str, path: str, create_directory: bool = False, description: str = "", *, network='offline', templates=None):
        from .catalog import validate_selection
        templates=validate_selection([] if templates is None else templates)
        if network not in ('internet','offline'):
            raise InvalidOperation('Invalid network policy')
        if not SLUG.fullmatch(project_id):
            raise InvalidOperation('Project id must be 2-64 lowercase alphanumeric, hyphen or underscore characters, starting with a letter')
        if not name.strip():
            raise InvalidOperation('Project name cannot be empty')
        relative, absolute = self._resolve_directory(path)
        with self._db() as db:
            rows = db.execute('SELECT relative_path FROM projects').fetchall()
            for row in rows:
                other = row['relative_path']
                if relative == other or relative.startswith(other + '/') or other.startswith(relative + '/'):
                    raise Conflict('Project paths may not overlap', path=relative, conflicting_path=other)
            if db.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone():
                raise Conflict('Project already exists')
            if not absolute.exists() and create_directory:
                absolute.mkdir(parents=True)
            if not absolute.is_dir():
                raise InvalidOperation('Project directory does not exist; use create_directory=true')
            now = utcnow()
            db.execute('INSERT INTO projects (id,name,relative_path,enabled,created_at,updated_at,description,runtime_id,network,templates) VALUES(?,?,?,?,?,?,?,?,?,?)', (project_id, name.strip(), relative, 1, now, now, description.strip(), 'vm-' + uuid.uuid4().hex, network, json.dumps(templates)))
        return self.get_project(project_id)

    def runtime_id(self, project_id):
        with self._db() as db:
            row = db.execute("SELECT runtime_id FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise NotFound('Project not found')
        return row['runtime_id']

    def list_projects(self):
        with self._db() as db:
            return {'projects':[self._project(r) for r in db.execute('SELECT * FROM projects ORDER BY id')]}

    def get_project(self, project_id: str):
        with self._db() as db:
            row = db.execute('SELECT * FROM projects WHERE id=?', (project_id,)).fetchone()
        if row is None:
            raise NotFound('Project not found')
        return self._project(row)

    def update_project(self, project_id: str, *, name: str | None = None, enabled: bool | None = None, description: str | None = None, network=None):
        with self._db() as db:
            row = db.execute('SELECT * FROM projects WHERE id=?', (project_id,)).fetchone()
            if row is None:
                raise NotFound('Project not found')
            if name is not None and not name.strip():
                raise InvalidOperation('Project name cannot be empty')
            if network is not None:
                if network not in ('internet','offline'):
                    raise InvalidOperation('Invalid network policy')
                db.execute('UPDATE projects SET network=? WHERE id=?',(network,project_id))
            db.execute('UPDATE projects SET name=?,enabled=?,description=?,updated_at=? WHERE id=?',
                       (name.strip() if name is not None else row['name'],
                        int(enabled) if enabled is not None else row['enabled'],
                        description.strip() if description is not None else row['description'], utcnow(), project_id))
        return self.get_project(project_id)

    def delete_project(self, project_id: str):
        # Does NOT remove project files or history; revoke keys and unlink registry entry.
        self.get_project(project_id)
        with self.lock:
            service = self._services.get(project_id)
            if service is not None:
                jobs = service.list_jobs(limit=1000)['jobs']
                if any(j['status'] in ('queued', 'running', 'cancelling') for j in jobs):
                    raise Conflict('Project has active jobs. Cancel and wait for them before unregistering.')
        with self._db() as db:
            db.execute('DELETE FROM project_keys WHERE project_id=?', (project_id,))
            db.execute('DELETE FROM projects WHERE id=?', (project_id,))
        # Existing jobs should not be silently detached; reject project deletion while active.
        self._services.pop(project_id, None)
        return {'deleted':True, 'id':project_id, 'files_preserved':True}

    PIPELINE_PERMISSIONS = frozenset({'pipelines:list', 'pipelines:read', 'pipelines:run', 'pipelines:write', 'pipelines:delete', 'jobs:read', 'jobs:cancel', 'jobs:delete', 'files:read', 'files:write'})

    def _validated_permissions(self, permissions):
        if permissions is None:
            return None  # Legacy unrestricted behavior; for compatibility only.
        if not isinstance(permissions, list) or any(not isinstance(p, str) or p not in self.PIPELINE_PERMISSIONS for p in permissions):
            raise InvalidOperation('Invalid API key permissions')
        if len(set(permissions)) != len(permissions):
            raise InvalidOperation('Duplicate API key permission')
        return sorted(permissions)

    def key_credentials(self, secret: str):
        if not secret or not secret.startswith(('fireproject_', 'wkfs_')):
            return None
        fingerprint = hashlib.sha256(secret.encode()).hexdigest()
        with self._db() as db:
            row = db.execute("""SELECT k.fingerprint,k.project_id,k.permissions FROM project_keys k
                JOIN projects p ON p.id=k.project_id
                WHERE k.fingerprint=? AND k.revoked_at IS NULL AND p.enabled=1""", (fingerprint,)).fetchone()
        if not row or not hmac.compare_digest(fingerprint, row['fingerprint']):
            return None
        return {'project_id': row['project_id'], 'permissions': json.loads(row['permissions'])}

    def create_key(self, project_id: str, name: str, permissions=None):
        self.get_project(project_id)
        if not name.strip():
            raise InvalidOperation('Key name cannot be empty')
        permissions = self._validated_permissions(permissions)
        secret = 'fireproject_' + secrets.token_urlsafe(36)
        key_id = str(uuid.uuid4())
        now = utcnow()
        with self._db() as db:
            db.execute('INSERT INTO project_keys (id,project_id,name,fingerprint,suffix,created_at,revoked_at,permissions) VALUES(?,?,?,?,?,?,?,?)',
                       (key_id, project_id, name.strip(), hashlib.sha256(secret.encode()).hexdigest(), secret[-6:], now, None, json.dumps(permissions)))
        return {'id':key_id, 'project_id':project_id, 'name':name.strip(), 'api_key':secret,
                'suffix':secret[-6:], 'created_at':now, 'permissions':permissions}

    def list_keys(self, project_id: str):
        self.get_project(project_id)
        with self._db() as db:
            rows = db.execute('SELECT id,project_id,name,suffix,created_at,revoked_at,permissions FROM project_keys WHERE project_id=? ORDER BY created_at DESC', (project_id,)).fetchall()
        return {'keys':[{**dict(row), 'permissions': json.loads(row['permissions'])} for row in rows]}

    def revoke_key(self, project_id: str, key_id: str):
        self.get_project(project_id)
        with self._db() as db:
            n = db.execute('UPDATE project_keys SET revoked_at=? WHERE id=? AND project_id=? AND revoked_at IS NULL',
                           (utcnow(),key_id,project_id)).rowcount
        if n != 1:
            raise NotFound('Active API key not found')
        return {'revoked':True, 'id':key_id}

    def authenticate_key(self, secret: str):
        credentials = self.key_credentials(secret)
        return credentials['project_id'] if credentials else None

    def project_service(self, project_id: str):
        with self.lock:
            project = self.get_project(project_id)
            if not project['enabled']:
                raise Forbidden('Project is disabled')
            relative, root = self._resolve_directory(project['path'])
            if not root.is_dir():
                raise NotFound('Project directory no longer exists')
            if project_id not in self._services:
                db_file = self.state_dir / 'projects' / project_id / 'history.sqlite3'
                self._services[project_id] = ProjectService(root, db_file, self.allowed_executables, self.max_job_history)
            return self._services[project_id]

    def project_overview(self, project_id: str):
        """Best-effort project statistics and offline Git tracking status.

        A tracking branch is a local cache, NOT a live remote check. No fetch is
        performed and no network requests are issued. Metadata is computed at read time.
        """
        project = self.get_project(project_id)
        _, root = self._resolve_directory(project['path'])
        if not root.is_dir():
            raise NotFound('Project directory no longer exists')
        file_count = directory_count = bytes_total = 0
        last_mtime = None
        max_entries = 100000
        truncated = False
        stack = [root]
        while stack:
            folder = stack.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.name == '.git' and entry.is_dir(follow_symlinks=False):
                            continue
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            directory_count += 1
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            stat = entry.stat(follow_symlinks=False)
                            file_count += 1
                            bytes_total += stat.st_size
                            last_mtime = max(last_mtime or stat.st_mtime, stat.st_mtime)
                        if file_count + directory_count >= max_entries:
                            truncated = True
                            stack.clear()
                            break
            except (OSError, PermissionError):
                truncated = True
        from datetime import datetime, timezone
        files = {'file_count': file_count, 'directory_count': directory_count,
                 'total_bytes': bytes_total, 'last_modified_at':
                 datetime.fromtimestamp(last_mtime, timezone.utc).isoformat() if last_mtime else None,
                 'truncated': truncated, 'excludes': ['.git', 'symlinks']}
        return {**project, 'files': files, 'git': self._git_overview(root)}

    @staticmethod
    def _git_overview(root: Path):
        def git(*args):
            try:
                process = subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                                         text=True, timeout=3, check=False,
                                         env={**os.environ, 'GIT_OPTIONAL_LOCKS':'0', 'GIT_TERMINAL_PROMPT':'0'})
                return process.stdout.strip() if process.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                return None
        top = git('rev-parse', '--show-toplevel')
        # Never treat a nested directory in somebody else's repo as its own git project.
        if top is None or Path(top).resolve() != root.resolve():
            return {'is_repository': False, 'remote_checked': False, 'sync_status': 'not_applicable'}
        branch = git('symbolic-ref', '--quiet', '--short', 'HEAD')
        origin = git('remote', 'get-url', 'origin')
        # Avoid returning a remote URL: it can embed credentials.
        upstream = git('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}')
        modified = git('status', '--porcelain', '--untracked-files=normal')
        ahead = behind = None
        sync = 'unknown'
        if upstream:
            counts = git('rev-list', '--left-right', '--count', 'HEAD...@{upstream}')
            if counts:
                try:
                    ahead, behind = map(int, counts.split())
                    sync = 'up_to_date_tracking' if (ahead, behind) == (0, 0) else ('diverged_tracking' if ahead and behind else ('ahead_tracking' if ahead else 'behind_tracking'))
                except (ValueError, TypeError):
                    pass
        return {'is_repository':True, 'branch':branch, 'has_origin':origin is not None,
                'upstream':upstream, 'ahead':ahead, 'behind':behind,
                'working_tree_dirty': bool(modified) if modified is not None else None,
                'sync_status':sync, 'remote_checked':False,
                'note':'Comparación con la referencia remota local; ejecutar git fetch para comprobar el remoto real.'}

    def refresh_git_remote(self, project_id: str):
        """Explicit admin-only remote check: fetch origin's tracking refs, no checkout.

        This performs network I/O and depends on configured Git credentials.
        It is deliberately NEVER called during project listing/overview.
        """
        project = self.get_project(project_id)
        _, root = self._resolve_directory(project['path'])
        overview = self._git_overview(root)
        if not overview['is_repository'] or not overview.get('has_origin'):
            raise InvalidOperation('Project has no Git repository with origin remote')
        try:
            process = subprocess.run(['git', '-C', str(root), '-c', 'credential.interactive=false',
                                      'fetch', '--no-tags', '--quiet', 'origin'],
                                     capture_output=True, text=True, timeout=20,
                                     env={**os.environ, 'GIT_TERMINAL_PROMPT':'0', 'GIT_OPTIONAL_LOCKS':'0'},
                                     check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise InvalidOperation('Git remote check unavailable or timed out') from exc
        if process.returncode != 0:
            # Do not reflect raw stderr: remote URLs or credential helpers may leak secrets.
            raise InvalidOperation('Git fetch failed; check remote reachability and credentials')
        state = self._git_overview(root)
        state['remote_checked'] = True
        state['remote_checked_at'] = utcnow()
        return {'project_id':project_id, 'git':state}
