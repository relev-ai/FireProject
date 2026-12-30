"""SQLite metadata store; located outside the managed project by default."""
import sqlite3
import threading
from pathlib import Path
from contextlib import contextmanager

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS file_versions (
 path TEXT NOT NULL, version INTEGER NOT NULL, content BLOB, sha256 TEXT,
 operation TEXT NOT NULL, origin TEXT NOT NULL, change_json TEXT NOT NULL,
 created_at TEXT NOT NULL, PRIMARY KEY(path, version)
);
CREATE TABLE IF NOT EXISTS file_protections (
 path TEXT PRIMARY KEY, recursive INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pipelines (
 id TEXT PRIMARY KEY, yaml TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL, pipeline_yaml TEXT NOT NULL,
 status TEXT NOT NULL, inputs_json TEXT NOT NULL, results_json TEXT NOT NULL,
 error TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_pipeline ON jobs(pipeline_id);
"""

class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.connection() as db:
            db.executescript(SCHEMA)
            columns = {row['name'] for row in db.execute('PRAGMA table_info(pipelines)')}
            if 'last_accessed_at' not in columns:
                db.execute('ALTER TABLE pipelines ADD COLUMN last_accessed_at TEXT')
            job_columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            if 'current_step' not in job_columns:
                db.execute('ALTER TABLE jobs ADD COLUMN current_step TEXT')
            if 'outputs_json' not in job_columns:
                db.execute("ALTER TABLE jobs ADD COLUMN outputs_json TEXT NOT NULL DEFAULT '{}'")
            if 'active_steps_json' not in job_columns:
                db.execute("ALTER TABLE jobs ADD COLUMN active_steps_json TEXT NOT NULL DEFAULT '[]'")
            # Executions cannot survive a server process restart in this MVP.
            db.execute("UPDATE jobs SET status='interrupted', error='Server restarted during execution', finished_at=datetime('now') WHERE status IN ('queued','running','cancelling')")

    @contextmanager
    def connection(self):
        with self.lock:
            db = sqlite3.connect(str(self.path), timeout=30)
            db.row_factory = sqlite3.Row
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
