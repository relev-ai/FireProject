"""Versioned filesystem. Versions increase on API writes and observed external changes."""
from __future__ import annotations
import difflib
import base64
import re
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from .errors import Conflict, Forbidden, InvalidOperation, NotFound, VersionConflict
from .storage import Store


def now():
    return datetime.now(timezone.utc).isoformat()

def digest(data: bytes | None):
    return hashlib.sha256(data).hexdigest() if data is not None else None

def lines_of(data: bytes):
    try:
        return data.decode('utf-8').splitlines(keepends=True)
    except UnicodeDecodeError:
        raise InvalidOperation('Only UTF-8 text supports line editing')

class VersionedFilesystem:
    def __init__(self, root: str | Path, store: Store):
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Project root must be a directory')
        self.store = store
        self.lock = RLock()
        if store.path == self.root or self.root in store.path.parents:
            raise ValueError('Store must reside outside the project root')

    def _path(self, rel: str) -> tuple[str, Path]:
        if not isinstance(rel, str) or '\\' in rel or '\x00' in rel:
            raise InvalidOperation('Invalid relative path')
        p = Path(rel)
        if p.is_absolute() or any(part in ('..', '.') for part in p.parts) or rel in ('', '.'):
            raise InvalidOperation('Path must be relative to the project root')
        full = self.root / p
        # Refuse symlinks along the entire path; protects from escapes and TOCTOU-prone links.
        cur = self.root
        for part in p.parts:
            cur = cur / part
            if cur.is_symlink():
                raise Forbidden('Symlinks are not supported')
        if not full.resolve().is_relative_to(self.root):
            raise Forbidden('Path escapes project root')
        return p.as_posix(), full

    def list_protections(self):
        with self.store.connection() as db:
            rows = db.execute('SELECT path, recursive, created_at FROM file_protections ORDER BY path').fetchall()
        return {'rules': [{'path': r['path'], 'recursive': bool(r['recursive']), 'created_at': r['created_at']} for r in rows]}

    def is_protected(self, path: str) -> bool:
        rel, _ = self._path(path)
        with self.store.connection() as db:
            rows = db.execute('SELECT path, recursive FROM file_protections').fetchall()
        return any(rel == r['path'] or (r['recursive'] and rel.startswith(r['path'] + '/')) for r in rows)

    def _assert_writable(self, path: str, subtree=False):
        rel, _ = self._path(path)
        with self.store.connection() as db:
            rows = db.execute('SELECT path, recursive FROM file_protections').fetchall()
        for rule in rows:
            protected = rule['path']
            if rel == protected or (rule['recursive'] and rel.startswith(protected + '/')) or (subtree and protected.startswith(rel + '/')):
                raise Forbidden('Read-only protection prevents modification: ' + protected)

    def set_protection(self, path: str, read_only: bool, recursive=False):
        with self.lock:
            rel, target = self._path(path)
            if read_only and not target.exists():
                raise NotFound('Path does not exist')
            if read_only and target.is_dir() and not recursive:
                recursive = True
            with self.store.connection() as db:
                if read_only:
                    db.execute('INSERT OR REPLACE INTO file_protections (path,recursive,created_at) VALUES(?,?,?)', (rel,int(recursive),now()))
                else:
                    db.execute('DELETE FROM file_protections WHERE path=?', (rel,))
            return {'path':rel, 'read_only':bool(read_only),'recursive':bool(recursive) if read_only else False}

    def create_directory(self, path: str):
        with self.lock:
            rel, target = self._path(path)
            self._assert_writable(rel)
            if target.exists():
                raise Conflict('Path already exists')
            if not target.parent.is_dir():
                raise NotFound('Parent directory does not exist')
            target.mkdir()
            return {'path':rel, 'created':True}

    def delete_directory(self, path: str, recursive=False):
        with self.lock:
            rel, target = self._path(path)
            self._assert_writable(rel, subtree=True)
            if not target.is_dir():
                raise NotFound('Directory does not exist')
            if not recursive:
                try:
                    target.rmdir()
                except OSError:
                    raise Conflict('Directory is not empty; set recursive=true to delete it')
            else:
                # Refuse symlinks anywhere in the subtree to avoid surprising deletions.
                if any(p.is_symlink() for p in target.rglob('*')):
                    raise Forbidden('Symlinks are not supported')
                for item in target.rglob('*'):
                    if item.is_file():
                        self._sync(item.relative_to(self.root).as_posix(), item)
                files = [p.relative_to(self.root).as_posix() for p in target.rglob('*') if p.is_file()]
                shutil.rmtree(target)
                for item in files:
                    self._sync(item, self.root / item)
            return {'path':rel, 'deleted':True}

    def copy_path(self, source: str, destination: str):
        with self.lock:
            src, source_path = self._path(source)
            dst, dest_path = self._path(destination)
            self._assert_writable(dst, subtree=True)
            if not source_path.exists():
                raise NotFound('Source does not exist')
            if dest_path.exists():
                raise Conflict('Destination already exists')
            if not dest_path.parent.is_dir():
                raise NotFound('Destination parent does not exist')
            if source_path.is_dir() and dst.startswith(src + '/'):
                raise InvalidOperation('Cannot copy a folder inside itself')
            if source_path.is_dir():
                if any(p.is_symlink() for p in source_path.rglob('*')):
                    raise Forbidden('Symlinks are not supported')
                shutil.copytree(source_path, dest_path)
                for p in dest_path.rglob('*'):
                    if p.is_file():
                        self._sync(p.relative_to(self.root).as_posix(), p)
            else:
                shutil.copy2(source_path, dest_path)
                self._sync(dst, dest_path)
            return {'source':src, 'destination':dst, 'copied':True}

    def move_path(self, source: str, destination: str):
        with self.lock:
            src, source_path = self._path(source)
            dst, dest_path = self._path(destination)
            self._assert_writable(src, subtree=True)
            self._assert_writable(dst, subtree=True)
            if not source_path.exists():
                raise NotFound('Source does not exist')
            if dest_path.exists():
                raise Conflict('Destination already exists')
            if not dest_path.parent.is_dir():
                raise NotFound('Destination parent does not exist')
            if source_path.is_dir() and (dst.startswith(src + '/') or dst == src):
                raise InvalidOperation('Cannot move a folder into itself')
            if source_path.is_dir() and any(p.is_symlink() for p in source_path.rglob('*')):
                raise Forbidden('Symlinks are not supported')
            old_files = ([p.relative_to(self.root).as_posix() for p in source_path.rglob('*') if p.is_file()]
                         if source_path.is_dir() else [src])
            for old in old_files:
                self._sync(old, self.root / old)
            source_path.rename(dest_path)
            for old in old_files:
                new = dst + old[len(src):]
                self._sync(old, self.root / old)
                self._sync(new, self.root / new)
            return {'source':src, 'destination':dst, 'moved':True}

    def _current_record(self, path: str):
        with self.store.connection() as db:
            return db.execute('SELECT * FROM file_versions WHERE path=? ORDER BY version DESC LIMIT 1', (path,)).fetchone()

    def _record(self, path, content, operation, origin, detail=None):
        with self.store.connection() as db:
            prev = db.execute('SELECT version, content FROM file_versions WHERE path=? ORDER BY version DESC LIMIT 1', (path,)).fetchone()
            version = 1 if prev is None else prev['version'] + 1
            old_text = (prev['content'] or b'').decode('utf-8', errors='replace') if prev else ''
            new_text = (content or b'').decode('utf-8', errors='replace')
            diff = ''.join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True), fromfile=f'{path}@{version-1}', tofile=f'{path}@{version}'))
            metadata = {'diff': diff, **(detail or {})}
            db.execute('INSERT INTO file_versions VALUES(?,?,?,?,?,?,?,?)', (path, version, content, digest(content), operation, origin, json.dumps(metadata), now()))
            return version

    def _sync(self, rel, full):
        """Observe external modifications before reads/writes. One file at a time."""
        rec = self._current_record(rel)
        if full.is_dir():
            raise InvalidOperation('Expected a file, received a directory')
        if full.exists():
            if not full.is_file():
                raise Forbidden('Unsupported filesystem entry')
            data = full.read_bytes()
        else:
            data = None
        if rec is None:
            if data is not None:
                self._record(rel, data, 'observed_create', 'external')
        elif digest(data) != rec['sha256'] or (data is None and rec['content'] is not None):
            self._record(rel, data, 'observed_delete' if data is None else 'observed_change', 'external')
        return self._current_record(rel)

    def metadata(self, path):
        with self.lock:
            rel, full = self._path(path)
            rec = self._sync(rel, full)
            if not rec or rec['content'] is None:
                raise NotFound(f'File does not exist: {rel}')
            data = rec['content']
            return {'path': rel, 'version': rec['version'], 'sha256': rec['sha256'], 'size': len(data), 'line_count': len(lines_of(data)) if self._is_utf8(data) else None}

    @staticmethod
    def _is_utf8(data):
        try:
            data.decode('utf-8')
            return True
        except UnicodeDecodeError:
            return False

    def read(self, path, version=None, start=None, end=None):
        with self.lock:
            rel, full = self._path(path)
            current = self._sync(rel, full)
            if version is None:
                rec = current
            else:
                with self.store.connection() as db:
                    rec = db.execute('SELECT * FROM file_versions WHERE path=? AND version=?', (rel, version)).fetchone()
            if rec is None or rec['content'] is None:
                raise NotFound('Requested file/version does not exist')
            data = rec['content']
            if start is not None or end is not None:
                parts = lines_of(data)
                s = 1 if start is None else start
                e = len(parts) if end is None else end
                if s < 1 or e < s - 1:
                    raise InvalidOperation('Invalid line interval; 1-based inclusive')
                result = ''.join(parts[s-1:e])
                return {'path': rel, 'version': rec['version'], 'content': result, 'start_line': s, 'end_line': min(e, len(parts)), 'total_lines': len(parts)}
            if not self._is_utf8(data):
                raise InvalidOperation('Binary file: use metadata; text endpoint requires UTF-8')
            return {'path': rel, 'version': rec['version'], 'content': data.decode('utf-8'), 'sha256': rec['sha256']}

    def _write_atomic(self, full, data):
        full.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.fireproject-', dir=str(full.parent))
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if full.exists():
                os.chmod(temp, full.stat().st_mode & 0o777)
            os.replace(temp, full)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def write(self, path, expected_version: int, content: str | None = None, operation='replace', start_line=None, end_line=None):
        """expected_version=0 means a file not yet existing. No auto-merging."""
        with self.lock:
            rel, full = self._path(path)
            self._assert_writable(rel)
            rec = self._sync(rel, full)
            actual = rec['version'] if rec else 0
            if expected_version != actual:
                raise VersionConflict('File version is stale', path=rel, expected_version=expected_version, current_version=actual)
            old = rec['content'] if rec else None
            if operation == 'delete':
                if old is None:
                    raise NotFound('File is already absent')
                full.unlink()
                version = self._record(rel, None, 'delete', 'api')
                return {'path': rel, 'version': version, 'deleted': True}
            if content is None or not isinstance(content, str):
                raise InvalidOperation('content must be a string')
            if operation == 'replace':
                data = content.encode('utf-8')
            elif operation in ('replace_lines', 'insert_lines', 'delete_lines'):
                if old is None:
                    raise NotFound('File must exist for line edits')
                if start_line is None or not isinstance(start_line, int):
                    raise InvalidOperation('start_line is required')
                parts = lines_of(old)
                if operation == 'insert_lines':
                    if not 1 <= start_line <= len(parts)+1:
                        raise InvalidOperation('Invalid insertion position')
                    parts[start_line-1:start_line-1] = lines_of(content.encode())
                else:
                    if end_line is None or not (1 <= start_line <= end_line <= len(parts)):
                        raise InvalidOperation('Invalid replacement/deletion interval')
                    parts[start_line-1:end_line] = [] if operation == 'delete_lines' else lines_of(content.encode())
                data = ''.join(parts).encode('utf-8')
            else:
                raise InvalidOperation('Unknown operation')
            if old == data:
                return {'path': rel, 'version': actual, 'sha256': digest(data), 'unchanged': True}
            self._write_atomic(full, data)
            version = self._record(rel, data, operation, 'api', {'start_line': start_line, 'end_line': end_line})
            return {'path': rel, 'version': version, 'sha256': digest(data), 'unchanged': False}

    def history(self, path, since_version=0, limit=100):
        with self.lock:
            rel, full = self._path(path)
            current = self._sync(rel, full)
            if current is None:
                raise NotFound('No history for file')
            with self.store.connection() as db:
                entries = db.execute('SELECT version, operation, origin, change_json, created_at FROM file_versions WHERE path=? AND version>? ORDER BY version LIMIT ?', (rel, since_version, limit)).fetchall()
            return {'path': rel, 'current_version': current['version'], 'since_version': since_version, 'changes': [{'version': r['version'], 'operation': r['operation'], 'origin': r['origin'], 'created_at': r['created_at'], **json.loads(r['change_json'])} for r in entries], 'has_more': bool(entries and entries[-1]['version'] < current['version'])}

    def diff(self, path, from_version, to_version):
        with self.lock:
            rel, full = self._path(path)
            self._sync(rel, full)
            with self.store.connection() as db:
                x = db.execute('SELECT content FROM file_versions WHERE path=? AND version=?', (rel, from_version)).fetchone()
                y = db.execute('SELECT content FROM file_versions WHERE path=? AND version=?', (rel, to_version)).fetchone()
            if x is None or y is None:
                raise NotFound('Version does not exist')
            a = (x['content'] or b'').decode('utf-8', errors='replace').splitlines(True)
            b = (y['content'] or b'').decode('utf-8', errors='replace').splitlines(True)
            return {'path': rel, 'from_version': from_version, 'to_version': to_version, 'diff': ''.join(difflib.unified_diff(a, b, fromfile=str(from_version), tofile=str(to_version)))}

    def list_dir(self, path='', recursive=False):
        with self.lock:
            if path in ('', '.'):
                directory = self.root
            else:
                _, directory = self._path(path)
            if not directory.is_dir():
                raise NotFound('Directory not found')
            results = []
            # Fetch rules once per listing, rather than opening SQLite per entry.
            with self.store.connection() as db:
                protections = [(row['path'], bool(row['recursive']))
                               for row in db.execute('SELECT path, recursive FROM file_protections')]
            def protected(rel):
                return any(rel == path or (recursive and rel.startswith(path + '/'))
                           for path, recursive in protections)
            iterator = directory.rglob('*') if recursive else directory.iterdir()
            for item in sorted(iterator):
                if item.is_symlink():
                    continue
                rel = item.relative_to(self.root).as_posix()
                if item.is_file():
                    rec = self._sync(rel, item)
                    results.append({'path': rel, 'type': 'file', 'version': rec['version'] if rec else None, 'size': item.stat().st_size, 'modified_at':item.stat().st_mtime, 'read_only': protected(rel)})
                elif item.is_dir():
                    results.append({'path': rel, 'type': 'directory', 'modified_at':item.stat().st_mtime, 'read_only': protected(rel)})
            return {'root': str(self.root), 'path': path, 'entries': results}

    def restore(self, path: str, version: int, expected_version: int):
        """Restore a saved UTF-8 version via normal version-checked write; never rewrite history."""
        prior = self.read(path, version=version)
        return self.write(path, expected_version, prior['content'], operation='replace')

    def put_bytes(self, path: str, expected_version: int, data: bytes):
        """Atomic, version-checked binary upload with a modest per-request limit."""
        if len(data) > 5 * 1024 * 1024:
            raise InvalidOperation('Upload exceeds 5 MiB limit')
        with self.lock:
            rel, full = self._path(path)
            self._assert_writable(rel)
            rec = self._sync(rel, full)
            actual = rec['version'] if rec else 0
            if actual != expected_version:
                raise VersionConflict('File version is stale', path=rel, expected_version=expected_version, current_version=actual)
            if full.is_dir(): raise InvalidOperation('Expected file, received directory')
            if rec is not None and rec['content'] == data:
                return {'path':rel,'version':actual,'unchanged':True}
            self._write_atomic(full, data)
            return {'path':rel,'version':self._record(rel,data,'upload','api'),'unchanged':False}

    def read_bytes(self, path: str, max_bytes: int = 5 * 1024 * 1024):
        with self.lock:
            rel, full = self._path(path)
            rec = self._sync(rel, full)
            if rec is None or rec['content'] is None:
                raise NotFound('File not found')
            if len(rec['content']) > max_bytes:
                raise InvalidOperation('Preview exceeds 5 MiB limit')
            return {'path':rel,'version':rec['version'],'base64':base64.b64encode(rec['content']).decode('ascii')}

    def search_content(self, query: str, regex=False, limit=100):
        """Bounded UTF-8 text search, no symlinks and no traversal outside project root."""
        if not query or len(query) > 256 or not 1 <= limit <= 200:
            raise InvalidOperation('Invalid search query or limit')
        try: pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
        except re.error as exc: raise InvalidOperation('Invalid regular expression') from exc
        found=[]; scanned=0
        for item in self.root.rglob('*'):
            if item.is_symlink() or not item.is_file(): continue
            scanned += 1
            if scanned > 2000: break
            if item.stat().st_size > 1024*1024: continue
            try: content=item.read_text(encoding='utf-8')
            except (UnicodeError, OSError): continue
            for line_no,line in enumerate(content.splitlines(),1):
                if pattern.search(line):
                    found.append({'path':item.relative_to(self.root).as_posix(),'line':line_no,'snippet':line[:240]})
                    if len(found)>=limit: return {'matches':found,'truncated':True}
        return {'matches':found,'truncated':scanned>2000}

    def changes(self, since_id=0, limit=100):
        # SQLite rowid is used as an increasing change cursor.
        with self.lock:
            with self.store.connection() as db:
                rows = db.execute('SELECT rowid, path, version, operation, origin, created_at FROM file_versions WHERE rowid>? ORDER BY rowid LIMIT ?', (since_id, limit)).fetchall()
            return {'changes': [dict(r) for r in rows], 'next_cursor': rows[-1]['rowid'] if rows else since_id}

    def scan(self):
        """Reconcile tracked files and detect additions/deletions, including out-of-band edits."""
        with self.lock:
            seen = set()
            for item in self.root.rglob('*'):
                if item.is_symlink():
                    continue
                if item.is_file():
                    rel = item.relative_to(self.root).as_posix()
                    seen.add(rel)
                    self._sync(rel, item)
            with self.store.connection() as db:
                paths = [r['path'] for r in db.execute('SELECT DISTINCT path FROM file_versions')]
            for rel in paths:
                if rel not in seen:
                    self._sync(rel, self.root / rel)
            return {'files_scanned': len(seen)}
