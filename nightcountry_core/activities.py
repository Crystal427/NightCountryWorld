"""Persisted UTC-duration activities; reconciliation is deterministic and model-free."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .errors import ActionRejected


class ActivityRules:
    def _activity(self, actor, now):
        row = self._db.execute(
            "SELECT * FROM activities WHERE actor_id=?", (actor,)
        ).fetchone()
        if not row:
            return None
        elapsed = row["elapsed"]
        if row["status"] == "RUNNING":
            elapsed += max(
                0, (now - datetime.fromisoformat(row["since"])).total_seconds()
            )
        return {
            "activity_id": row["activity_id"],
            "kind": row["kind"],
            "status": row["status"],
            "duration_seconds": row["duration"],
            "elapsed_seconds": min(elapsed, row["duration"]),
            "resume_at": row["resume_at"],
        }

    def _start_activity(self, actor, kind, duration, now):
        if (
            isinstance(duration, bool)
            or not isinstance(duration, int)
            or not 1 <= duration <= 3600
        ):
            raise ActionRejected("duration_seconds must be an integer from 1 to 3600")
        self._db.execute(
            "INSERT INTO activities VALUES (?,?,?,?,?,0,?,NULL)",
            (actor, uuid4().hex, kind, "RUNNING", duration, now.isoformat()),
        )

    def _interrupt_activity(self, actor, now):
        active = self._activity(actor, now)
        if active:
            resume = (now + timedelta(minutes=10)).isoformat()
            self._db.execute(
                """UPDATE activities SET status='INTERRUPTED',elapsed=?,resume_at=? WHERE actor_id=?""",
                (active["elapsed_seconds"], resume, actor),
            )

    def reconcile_activities(self, now=None):
        """Called on world reads/commands after downtime as well as during turns."""
        now = now or datetime.now(timezone.utc)
        with self._lock:
            if self._db.execute("SELECT 1 FROM activities LIMIT 1").fetchone() is None:
                return
        with self._transaction():
            self._db.execute(
                """UPDATE activities SET status='RUNNING', since=resume_at,resume_at=NULL
                WHERE status='INTERRUPTED' AND resume_at<=?""",
                (now.isoformat(),),
            )
            for row in self._db.execute(
                "SELECT * FROM activities WHERE status='RUNNING'"
            ).fetchall():
                active = self._activity(row["actor_id"], now)
                if active["elapsed_seconds"] < active["duration_seconds"]:
                    continue
                actor = self._entity_row("night-country", row["actor_id"])
                self._db.execute(
                    "DELETE FROM activities WHERE actor_id=?", (row["actor_id"],)
                )
                self._db.execute(
                    "UPDATE worlds SET version=version+1 WHERE world_id='night-country'"
                )
                version = self._db.execute(
                    "SELECT version FROM worlds WHERE world_id='night-country'"
                ).fetchone()[0]
                self._insert_event(
                    event_id=f"evt_{uuid4().hex}",
                    world_id="night-country",
                    version=version,
                    kind="ACTIVITY_COMPLETED",
                    actor_id=row["actor_id"],
                    payload=active,
                    idempotency_key=f"complete:{row['activity_id']}",
                    fingerprint=row["activity_id"],
                    visibility=actor["visibility"],
                    summary=f"{actor['name']} finished {row['kind'].lower()}.",
                )
