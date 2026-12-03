from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import uuid4


UTC = timezone.utc


@dataclass(frozen=True, slots=True)
class ScheduleJob:
    schedule_id: str
    owner_id: str
    purpose: str
    due_at: datetime
    payload_ref: str
    idempotency_key: str
    priority: int
    state: str
    attempt: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    failure_code: str | None = None


class SQLiteScheduler:
    """Persistent, lease-based reference scheduler.

    Delivery is deliberately at-least-once. Production handlers must use the
    job idempotency key when writing world effects.
    """

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            self.database_path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._lock = RLock()
        self._closed = False
        self._initialize_schema()

    def __enter__(self) -> "SQLiteScheduler":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            self._connection.close()
            self._closed = True

    def schedule_at(
        self,
        *,
        owner_id: str,
        purpose: str,
        due_at: datetime,
        payload_ref: str,
        idempotency_key: str,
        priority: int,
    ) -> ScheduleJob:
        due_at = _require_aware(due_at)
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        if not 0 <= priority <= 100:
            raise ValueError("priority must be between 0 and 100")
        request_fingerprint = _schedule_fingerprint(
            owner_id=owner_id,
            purpose=purpose,
            due_at=due_at,
            payload_ref=payload_ref,
            priority=priority,
        )

        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    "SELECT * FROM schedule_jobs WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    stored_fingerprint = existing["request_fingerprint"]
                    if stored_fingerprint is None:
                        stored_fingerprint = _schedule_fingerprint(
                            owner_id=existing["owner_id"],
                            purpose=existing["purpose"],
                            due_at=_parse_required_datetime(existing["due_at"]),
                            payload_ref=existing["payload_ref"],
                            priority=int(existing["priority"]),
                        )
                    if stored_fingerprint != request_fingerprint:
                        raise ValueError(
                            "idempotency key was reused for a different schedule request"
                        )
                    self._connection.commit()
                    return _row_to_job(existing)

                schedule_id = f"sch_{uuid4().hex}"
                self._connection.execute(
                    """
                    INSERT INTO schedule_jobs (
                        schedule_id, owner_id, purpose, due_at, payload_ref,
                        idempotency_key, request_fingerprint, priority, state,
                        attempt, lease_owner, lease_expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, NULL, NULL)
                    """,
                    (
                        schedule_id,
                        owner_id,
                        purpose,
                        _format_datetime(due_at),
                        payload_ref,
                        idempotency_key,
                        request_fingerprint,
                        priority,
                    ),
                )
                row = self._connection.execute(
                    "SELECT * FROM schedule_jobs WHERE schedule_id = ?",
                    (schedule_id,),
                ).fetchone()
                self._connection.commit()
                assert row is not None
                return _row_to_job(row)
            except Exception:
                self._connection.rollback()
                raise

    def propose_dynamic_wake(
        self,
        *,
        owner_id: str,
        now: datetime,
        proposed_after: timedelta,
        minimum: timedelta,
        maximum: timedelta,
        idempotency_key: str,
        purpose: str = "COGNITION_WAKE",
        priority: int = 40,
    ) -> ScheduleJob:
        now = _require_aware(now)
        if minimum <= timedelta(0):
            raise ValueError("minimum wake interval must be positive")
        if maximum < minimum:
            raise ValueError("maximum wake interval must not be below minimum")
        bounded = max(minimum, min(proposed_after, maximum))
        return self.schedule_at(
            owner_id=owner_id,
            purpose=purpose,
            due_at=now + bounded,
            payload_ref=f"dynamic-wake:{owner_id}",
            idempotency_key=idempotency_key,
            priority=priority,
        )

    def claim_due(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_for: timedelta,
        limit: int,
        purpose: str | None = None,
    ) -> list[ScheduleJob]:
        now = _require_aware(now)
        if lease_for <= timedelta(0):
            raise ValueError("lease_for must be positive")
        if limit < 1:
            raise ValueError("limit must be at least one")

        now_text = _format_datetime(now)
        lease_expires_text = _format_datetime(now + lease_for)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    UPDATE schedule_jobs
                    SET state = 'PENDING', lease_owner = NULL, lease_expires_at = NULL
                    WHERE state = 'CLAIMED'
                      AND lease_expires_at IS NOT NULL
                      AND lease_expires_at <= ?
                    """,
                    (now_text,),
                )
                active_owners = {
                    row["owner_id"]
                    for row in self._connection.execute(
                        "SELECT DISTINCT owner_id FROM schedule_jobs WHERE state='CLAIMED' AND lease_expires_at > ?",
                        (now_text,),
                    )
                }
                rows = self._connection.execute(
                    """
                    SELECT schedule_id, owner_id
                    FROM schedule_jobs
                    WHERE state = 'PENDING' AND due_at <= ?
                    AND ((? IS NULL AND purpose NOT LIKE 'DAEMON:%') OR purpose=?)
                    ORDER BY CASE WHEN ? IS NOT NULL THEN due_at END ASC,
                             priority DESC, due_at ASC, schedule_id ASC
                    """,
                    (now_text, purpose, purpose, purpose),
                ).fetchall()
                claimed: list[ScheduleJob] = []
                for candidate in rows:
                    owner_id = str(candidate["owner_id"])
                    if owner_id in active_owners:
                        continue
                    schedule_id = str(candidate["schedule_id"])
                    self._connection.execute(
                        """
                        UPDATE schedule_jobs
                        SET state = 'CLAIMED',
                            lease_owner = ?,
                            lease_expires_at = ?,
                            attempt = attempt + 1,
                            failure_code = NULL
                        WHERE schedule_id = ? AND state = 'PENDING'
                        """,
                        (worker_id, lease_expires_text, schedule_id),
                    )
                    row = self._connection.execute(
                        "SELECT * FROM schedule_jobs WHERE schedule_id = ?",
                        (schedule_id,),
                    ).fetchone()
                    if row is not None and row["lease_owner"] == worker_id:
                        claimed.append(_row_to_job(row))
                        active_owners.add(owner_id)
                    if len(claimed) >= limit:
                        break
                self._connection.commit()
                return claimed
            except Exception:
                self._connection.rollback()
                raise

    def release(self, *, schedule_id: str, worker_id: str) -> bool:
        """Return unstarted work to the queue without touching another worker's lease."""
        with self._lock, self._connection:
            return self._connection.execute(
                """UPDATE schedule_jobs SET state='PENDING',lease_owner=NULL,lease_expires_at=NULL
                WHERE schedule_id=? AND state='CLAIMED' AND lease_owner=?""",
                (schedule_id, worker_id),
            ).rowcount == 1

    def complete(
        self,
        *,
        schedule_id: str,
        worker_id: str,
        now: datetime,
    ) -> ScheduleJob:
        now = _require_aware(now)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._connection.execute(
                    """
                    UPDATE schedule_jobs
                    SET state = 'SUCCEEDED', lease_owner = NULL, lease_expires_at = NULL,
                        failure_code = NULL
                    WHERE schedule_id = ?
                      AND state = 'CLAIMED'
                      AND lease_owner = ?
                      AND lease_expires_at > ?
                    """,
                    (schedule_id, worker_id, _format_datetime(now)),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "job requires an unexpired lease owned by this worker"
                    )
                row = self._connection.execute(
                    "SELECT * FROM schedule_jobs WHERE schedule_id = ?",
                    (schedule_id,),
                ).fetchone()
                self._connection.commit()
                assert row is not None
                return _row_to_job(row)
            except Exception:
                self._connection.rollback()
                raise

    def fail(
        self,
        *,
        schedule_id: str,
        worker_id: str,
        now: datetime,
        failure_code: str,
    ) -> ScheduleJob:
        now = _require_aware(now)
        if not failure_code or len(failure_code) > 80 or not failure_code.replace("_", "").isalnum():
            raise ValueError("failure_code must be a short identifier")
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._connection.execute(
                    """UPDATE schedule_jobs
                       SET state='FAILED', lease_owner=NULL, lease_expires_at=NULL, failure_code=?
                       WHERE schedule_id=? AND state='CLAIMED' AND lease_owner=?
                         AND lease_expires_at>?""",
                    (failure_code.upper(), schedule_id, worker_id, _format_datetime(now)),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("job requires an unexpired lease owned by this worker")
                row = self._connection.execute(
                    "SELECT * FROM schedule_jobs WHERE schedule_id=?", (schedule_id,)
                ).fetchone()
                self._connection.commit()
                assert row is not None
                return _row_to_job(row)
            except Exception:
                self._connection.rollback()
                raise

    def count_jobs(self) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) AS count FROM schedule_jobs"
        ).fetchone()
        assert row is not None
        return int(row["count"])

    def active_jobs(self, *, purpose=None):
        with self._lock:
            rows = self._connection.execute(
                """SELECT * FROM schedule_jobs WHERE state IN ('PENDING','CLAIMED')
                   AND (? IS NULL OR purpose=?) ORDER BY due_at, schedule_id""",
                (purpose, purpose),
            )
            return [_row_to_job(row) for row in rows]

    def cancel_daemon(self, purpose, *, keep_claimed=False):
        with self._lock, self._connection:
            self._connection.execute(
                """UPDATE schedule_jobs SET state='CANCELLED',lease_owner=NULL,lease_expires_at=NULL
                   WHERE purpose=? AND (state='PENDING' OR (state='CLAIMED' AND NOT ?))""",
                (purpose, keep_claimed),
            )

    def next_delay(self, purpose):
        with self._lock:
            row = self._connection.execute(
                """SELECT MIN(CASE WHEN state='CLAIMED' THEN lease_expires_at ELSE due_at END)
                   FROM schedule_jobs WHERE purpose=? AND state IN ('PENDING','CLAIMED')""", (purpose,),
            ).fetchone()
        due = _parse_datetime(row[0])
        return min(30, max(0.1, (due - datetime.now(UTC)).total_seconds())) if due else 30

    def list_jobs(self, *, owner_id: str | None = None) -> list[ScheduleJob]:
        with self._lock:
            if owner_id is None:
                rows = self._connection.execute(
                    "SELECT * FROM schedule_jobs ORDER BY due_at, priority DESC, schedule_id"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """SELECT * FROM schedule_jobs WHERE owner_id=?
                       ORDER BY due_at, priority DESC, schedule_id""",
                    (owner_id,),
                ).fetchall()
            return [_row_to_job(row) for row in rows]

    def _initialize_schema(self) -> None:
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schedule_jobs (
                schedule_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                purpose TEXT NOT NULL,
                due_at TEXT NOT NULL,
                payload_ref TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                request_fingerprint TEXT,
                priority INTEGER NOT NULL CHECK(priority BETWEEN 0 AND 100),
                state TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 0,
                lease_owner TEXT,
                lease_expires_at TEXT,
                failure_code TEXT
            )
            """
        )
        columns = {
            row["name"]
            for row in self._connection.execute("PRAGMA table_info(schedule_jobs)")
        }
        if "request_fingerprint" not in columns:
            self._connection.execute(
                "ALTER TABLE schedule_jobs ADD COLUMN request_fingerprint TEXT"
            )
        if "failure_code" not in columns:
            self._connection.execute("ALTER TABLE schedule_jobs ADD COLUMN failure_code TEXT")
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_schedule_due
            ON schedule_jobs(state, due_at, priority DESC)
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_schedule_lane ON schedule_jobs(purpose,state,due_at)"
        )


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC)


def _format_datetime(value: datetime) -> str:
    return _require_aware(value).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _schedule_fingerprint(
    *,
    owner_id: str,
    purpose: str,
    due_at: datetime,
    payload_ref: str,
    priority: int,
) -> str:
    canonical = "|".join(
        [owner_id, purpose, _format_datetime(due_at), payload_ref, str(priority)]
    )
    return sha256(canonical.encode()).hexdigest()


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _parse_required_datetime(value: str) -> datetime:
    parsed = _parse_datetime(value)
    assert parsed is not None
    return parsed


def _row_to_job(row: sqlite3.Row) -> ScheduleJob:
    return ScheduleJob(
        schedule_id=row["schedule_id"],
        owner_id=row["owner_id"],
        purpose=row["purpose"],
        due_at=_parse_required_datetime(row["due_at"]),
        payload_ref=row["payload_ref"],
        idempotency_key=row["idempotency_key"],
        priority=int(row["priority"]),
        state=row["state"],
        attempt=int(row["attempt"]),
        lease_owner=row["lease_owner"],
        lease_expires_at=_parse_datetime(row["lease_expires_at"]),
        failure_code=row["failure_code"],
    )
