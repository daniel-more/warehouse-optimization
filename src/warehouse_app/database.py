"""SQLite queue with atomic state transitions and durable event history."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

TERMINAL = ("completed", "failed", "cancelled")


def now():
    return datetime.now(timezone.utc).isoformat()


class QueueFull(Exception):
    pass


class Conflict(Exception):
    pass


class JobStore:

    def __init__(self, settings):
        self.settings = settings

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.settings.database,
                             timeout=15,
                             isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write: db.execute("BEGIN IMMEDIATE")
            yield db
            if write: db.commit()
        except BaseException:
            if write: db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        self.settings.runs.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, config TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed','cancelled')),
                created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                error TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS job_events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL REFERENCES jobs(id), at TEXT NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS jobs_status_created ON jobs(status,created_at);
            CREATE INDEX IF NOT EXISTS events_job ON job_events(job_id,seq);
            """)

    @staticmethod
    def _row(row):
        if row is None: return None
        out = dict(row)
        out["config"] = json.loads(out["config"])
        out["cancel_requested"] = bool(out["cancel_requested"])
        start = out["started_at"]
        end = out["finished_at"]
        out["runtime_seconds"] = (
            datetime.fromisoformat(end or now()) -
            datetime.fromisoformat(start)).total_seconds() if start else None
        return out

    @staticmethod
    def _event(db, id, status, message):
        db.execute(
            "INSERT INTO job_events(job_id,at,status,message) VALUES(?,?,?,?)",
            (id, now(), status, message))

    def submit(self, name, config):
        with self.connect(write=True) as db:
            active = db.execute(
                "SELECT count(*) FROM jobs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            total = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
            if active >= self.settings.max_active or total >= self.settings.max_history:
                raise QueueFull("Queue or history limit reached")
            id = str(uuid4())
            db.execute(
                "INSERT INTO jobs(id,name,config,status,created_at) VALUES(?,?,?,'queued',?)",
                (id, name, json.dumps(config, allow_nan=False), now()))
            self._event(db, id, "queued", "Job submitted")
            return self._row(
                db.execute("SELECT * FROM jobs WHERE id=?", (id, )).fetchone())

    def get(self, id):
        with self.connect() as db:
            return self._row(
                db.execute("SELECT * FROM jobs WHERE id=?", (id, )).fetchone())

    def list(self, limit=50, offset=0):
        with self.connect() as db:
            return [
                self._row(r) for r in db.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                    (limit, offset))
            ]

    def events(self, id):
        with self.connect() as db:
            return [
                dict(r) for r in db.execute(
                    "SELECT at,status,message FROM job_events WHERE job_id=? ORDER BY seq",
                    (id, ))
            ]

    def claim(self):
        with self.connect(write=True) as db:
            if db.execute(
                    "SELECT 1 FROM jobs WHERE status='running'").fetchone():
                return None
            row = db.execute(
                "SELECT id FROM jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1"
            ).fetchone()
            if not row: return None
            id = row["id"]
            db.execute(
                "UPDATE jobs SET status='running',started_at=? WHERE id=?",
                (now(), id))
            self._event(db, id, "running", "Worker claimed job")
            return self._row(
                db.execute("SELECT * FROM jobs WHERE id=?", (id, )).fetchone())

    def request_cancel(self, id):
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?",
                             (id, )).fetchone()
            if row is None: return None
            if row["status"] in TERMINAL:
                raise Conflict("Job is already terminal")
            if row["status"] == "queued":
                db.execute(
                    "UPDATE jobs SET status='cancelled',cancel_requested=1,finished_at=? WHERE id=?",
                    (now(), id))
                self._event(db, id, "cancelled", "Cancelled before execution")
            elif not row["cancel_requested"]:
                db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?",
                           (id, ))
                self._event(db, id, "running", "Cancellation requested")
            return self._row(
                db.execute("SELECT * FROM jobs WHERE id=?", (id, )).fetchone())

    def finish(self, id, status, error=None):
        if status not in TERMINAL: raise ValueError("Invalid terminal state")
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT status,cancel_requested FROM jobs WHERE id=?",
                (id, )).fetchone()
            if not row or row["status"] != "running":
                raise Conflict("Job is not running")
            if row["cancel_requested"]: status, error = "cancelled", None
            db.execute(
                "UPDATE jobs SET status=?,finished_at=?,error=? WHERE id=?",
                (status, now(), error, id))
            self._event(db, id, status, error or status.capitalize())
            return status

    def recover_interrupted(self):
        """Only call while holding exclusive worker lock; orphan subprocess holds same lock."""
        with self.connect(write=True) as db:
            rows = db.execute(
                "SELECT id,cancel_requested FROM jobs WHERE status='running'"
            ).fetchall()
            for row in rows:
                status = "cancelled" if row["cancel_requested"] else "failed"
                error = None if status == "cancelled" else "Worker interrupted; submit a new job to retry"
                db.execute(
                    "UPDATE jobs SET status=?,finished_at=?,error=? WHERE id=?",
                    (status, now(), error, row["id"]))
                self._event(db, row["id"], status, error
                            or "Cancelled job interrupted")
            return len(rows)
