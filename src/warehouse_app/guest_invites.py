"""SQLite-backed named invite codes for bounded guest experiments.

Stores only salted PBKDF2-HMAC-SHA256 hashes (never plaintext codes) in a
dedicated SQLite database isolated from the private operator job store.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import sys

PBKDF2_ITERATIONS = 200_000
CODE_PREFIX_LEN = 10
DEFAULT_GUEST_DB = "app_data/guest_invites.sqlite3"


def _utc_now():
    return datetime.now(timezone.utc)


def _hash_code(code: str, salt_hex: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        code.encode("utf-8"),
        bytes.fromhex(salt_hex),
        PBKDF2_ITERATIONS,
    ).hex()


class InviteStore:
    """Thread- and multi-process-safe SQLite store for named guest invite codes."""

    def __init__(self, db_path, now_fn=_utc_now):
        self.db_path = Path(db_path).resolve()
        self.now_fn = now_fn

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.db_path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS guest_invites (
                    id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    code_prefix TEXT NOT NULL,
                    code_salt TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    max_runs INTEGER,
                    runs_used INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT
                );
                CREATE INDEX IF NOT EXISTS guest_invites_prefix
                    ON guest_invites(code_prefix);
                """
            )

    def _is_expired(self, expires_at: str | None, current: datetime) -> bool:
        if not expires_at:
            return False
        return datetime.fromisoformat(expires_at) <= current

    def _format_row(self, row, current: datetime | None = None):
        if row is None:
            return None
        now = current or self.now_fn()
        max_runs = row["max_runs"]
        runs_used = int(row["runs_used"])
        revoked = bool(row["revoked"])
        expired = self._is_expired(row["expires_at"], now)
        exhausted = max_runs is not None and runs_used >= max_runs
        if revoked:
            status = "revoked"
        elif expired:
            status = "expired"
        elif exhausted:
            status = "exhausted"
        else:
            status = "active"
        return {
            "id": row["id"],
            "label": row["label"],
            "code_prefix": row["code_prefix"],
            "max_runs": max_runs,
            "runs_used": runs_used,
            "runs_remaining": None if max_runs is None else max(0, max_runs - runs_used),
            "expires_at": row["expires_at"],
            "revoked": revoked,
            "status": status,
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
        }

    def create(self, label: str, max_runs: int | None = 10, expires_days: int | None = 14):
        clean_label = " ".join(label.split()).strip()
        if not clean_label or len(clean_label) > 80:
            raise ValueError("Label must be 1 to 80 non-empty characters")
        if max_runs is not None and (isinstance(max_runs, bool) or max_runs < 1):
            raise ValueError("max_runs must be a positive integer or None")
        if expires_days is not None and (isinstance(expires_days, bool) or expires_days < 1):
            raise ValueError("expires_days must be a positive integer or None")

        self.initialize()
        now = self.now_fn()
        expires_at = (
            (now + timedelta(days=expires_days)).isoformat()
            if expires_days is not None
            else None
        )
        invite_id = "inv_" + secrets.token_hex(4)
        code = "whg_" + secrets.token_urlsafe(18)
        prefix = code[:CODE_PREFIX_LEN]
        salt = secrets.token_hex(16)
        code_hash = _hash_code(code, salt)

        with self.connect(write=True) as db:
            db.execute(
                """
                INSERT INTO guest_invites(
                    id, label, code_prefix, code_salt, code_hash,
                    max_runs, runs_used, expires_at, revoked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0, ?)
                """,
                (
                    invite_id,
                    clean_label,
                    prefix,
                    salt,
                    code_hash,
                    max_runs,
                    expires_at,
                    now.isoformat(),
                ),
            )
            row = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
        return self._format_row(row, now), code

    def list_invites(self, include_inactive: bool = False):
        if not self.db_path.is_file():
            return []
        now = self.now_fn()
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM guest_invites ORDER BY created_at DESC, id"
            ).fetchall()
        records = [self._format_row(r, now) for r in rows]
        if include_inactive:
            return records
        return [r for r in records if r["status"] == "active"]

    def has_valid_invites(self) -> bool:
        """True when at least one non-revoked, non-expired invite exists."""
        if not self.db_path.is_file():
            return False
        now = self.now_fn()
        with self.connect() as db:
            rows = db.execute(
                "SELECT expires_at FROM guest_invites WHERE revoked=0"
            ).fetchall()
        return any(not self._is_expired(r["expires_at"], now) for r in rows)

    def revoke(self, invite_id: str):
        if not self.db_path.is_file():
            return None
        now = self.now_fn()
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE guest_invites SET revoked=1 WHERE id=?", (invite_id,)
            )
            updated = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
        return self._format_row(updated, now)

    def extend(self, invite_id: str, add_runs: int | None = None, expires_days: int | None = None):
        if add_runs is not None and (isinstance(add_runs, bool) or add_runs < 1):
            raise ValueError("add_runs must be a positive integer")
        if expires_days is not None and (isinstance(expires_days, bool) or expires_days < 1):
            raise ValueError("expires_days must be a positive integer")
        if add_runs is None and expires_days is None:
            raise ValueError("Specify add_runs and/or expires_days")
        if not self.db_path.is_file():
            return None
        now = self.now_fn()
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
            if row is None:
                return None
            if row["revoked"]:
                raise ValueError("Cannot extend a revoked invite; create a new invite instead")
            new_max = row["max_runs"]
            if add_runs is not None and new_max is not None:
                new_max = int(new_max) + add_runs
            new_exp = row["expires_at"]
            if expires_days is not None:
                new_exp = (now + timedelta(days=expires_days)).isoformat()
            db.execute(
                "UPDATE guest_invites SET max_runs=?, expires_at=? WHERE id=?",
                (new_max, new_exp, invite_id),
            )
            updated = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
        return self._format_row(updated, now)

    def verify(self, code: str):
        """Verify an invite code. Returns (status, record_or_None)."""
        if not code or not self.db_path.is_file():
            return "invalid", None
        prefix = code[:CODE_PREFIX_LEN]
        now = self.now_fn()
        with self.connect(write=True) as db:
            candidates = db.execute(
                "SELECT * FROM guest_invites WHERE code_prefix=?", (prefix,)
            ).fetchall()
            matched = None
            for row in candidates:
                digest = _hash_code(code, row["code_salt"])
                if hmac.compare_digest(digest, row["code_hash"]):
                    matched = row
                    break
            if matched is None:
                return "invalid", None
            rec = self._format_row(matched, now)
            if rec["status"] != "active":
                return rec["status"], rec
            db.execute(
                "UPDATE guest_invites SET last_used_at=? WHERE id=?",
                (now.isoformat(), matched["id"]),
            )
            updated = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (matched["id"],)
            ).fetchone()
        return "ok", self._format_row(updated, now)

    def get_state(self, invite_id: str):
        """Return (session_still_valid, record_or_None) for an active session.

        An exhausted invite still allows viewing the last completed job,
        while revoked or expired invites invalidate the session immediately.
        """
        if not self.db_path.is_file():
            return False, None
        now = self.now_fn()
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
        if row is None:
            return False, None
        rec = self._format_row(row, now)
        valid = rec["status"] in ("active", "exhausted")
        return valid, rec

    def consume_run(self, invite_id: str):
        """Atomically check invite validity + quota and increment runs_used."""
        if not self.db_path.is_file():
            return "missing", None
        now = self.now_fn()
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
            if row is None:
                return "missing", None
            rec = self._format_row(row, now)
            if rec["status"] != "active":
                return rec["status"], rec
            db.execute(
                "UPDATE guest_invites SET runs_used=runs_used+1, last_used_at=? WHERE id=?",
                (now.isoformat(), invite_id),
            )
            updated = db.execute(
                "SELECT * FROM guest_invites WHERE id=?", (invite_id,)
            ).fetchone()
        return "ok", self._format_row(updated, now)


def _format_quota(rec):
    if rec["max_runs"] is None:
        return f"{rec['runs_used']}/unlimited"
    return f"{rec['runs_used']}/{rec['max_runs']}"


def _format_date(ts: str | None) -> str:
    return ts[:10] if ts else "never"


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m warehouse_app.guest_invites",
        description="Manage named invite codes for bounded guest experiments.",
    )
    parser.add_argument(
        "--db",
        default=os.getenv("WAREHOUSE_GUEST_DB", DEFAULT_GUEST_DB),
        help="Path to SQLite invite database (default: WAREHOUSE_GUEST_DB or app_data/guest_invites.sqlite3)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Create a new named invite code")
    p_create.add_argument("--label", required=True, help="Human-readable label for this invite")
    p_create.add_argument(
        "--max-runs",
        type=int,
        default=10,
        help="Maximum runs allowed (0 for unlimited, default: 10)",
    )
    p_create.add_argument(
        "--expires-days",
        type=int,
        default=14,
        help="Days until expiry (0 for no expiry, default: 14)",
    )

    p_list = sub.add_parser("list", help="List invite codes")
    p_list.add_argument("--all", action="store_true", help="Include revoked, expired, and exhausted invites")

    p_revoke = sub.add_parser("revoke", help="Immediately revoke an invite code by ID")
    p_revoke.add_argument("invite_id", help="Invite ID (e.g. inv_a1b2c3d4)")

    p_extend = sub.add_parser("extend", help="Add runs and/or extend expiry for an invite")
    p_extend.add_argument("invite_id", help="Invite ID")
    p_extend.add_argument("--add-runs", type=int, default=None, help="Additional runs to grant")
    p_extend.add_argument("--expires-days", type=int, default=None, help="Reset expiry to N days from now")

    args = parser.parse_args(argv)
    store = InviteStore(args.db)

    if args.command == "create":
        max_runs = None if args.max_runs == 0 else args.max_runs
        expires_days = None if args.expires_days == 0 else args.expires_days
        rec, code = store.create(args.label, max_runs=max_runs, expires_days=expires_days)
        print(f"Created invite: {rec['id']}")
        print(f"  Label:   {rec['label']}")
        print(f"  Runs:    {_format_quota(rec)}")
        print(f"  Expires: {_format_date(rec['expires_at'])}")
        print(f"  Code:    {code}")
        print("\nShare the code privately; it is stored hashed and cannot be displayed again.")
    elif args.command == "list":
        rows = store.list_invites(include_inactive=args.all)
        if not rows:
            print("No invites found.")
            return
        print(f"{'ID':<13} {'STATUS':<10} {'RUNS':<13} {'EXPIRES':<11} {'LABEL'}")
        for r in rows:
            print(
                f"{r['id']:<13} {r['status']:<10} {_format_quota(r):<13} "
                f"{_format_date(r['expires_at']):<11} {r['label']}"
            )
    elif args.command == "revoke":
        rec = store.revoke(args.invite_id)
        if rec is None:
            print(f"Invite not found: {args.invite_id}", file=sys.stderr)
            sys.exit(1)
        print(f"Revoked invite {rec['id']} ({rec['label']}).")
    elif args.command == "extend":
        try:
            rec = store.extend(
                args.invite_id,
                add_runs=args.add_runs,
                expires_days=args.expires_days,
            )
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        if rec is None:
            print(f"Invite not found: {args.invite_id}", file=sys.stderr)
            sys.exit(1)
        print(
            f"Updated {rec['id']} ({rec['label']}): "
            f"runs={_format_quota(rec)}, expires={_format_date(rec['expires_at'])}"
        )


if __name__ == "__main__":
    main()
