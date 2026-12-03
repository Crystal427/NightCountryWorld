from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .runtime import AgentRuntime
from .scheduler import SQLiteScheduler


class SimulationController:
    def __init__(
        self,
        database_path: str | Path,
        runtime: AgentRuntime,
        scheduler: SQLiteScheduler,
    ) -> None:
        self.runtime = runtime
        self.scheduler = scheduler
        self._db = sqlite3.connect(
            str(database_path), check_same_thread=False, timeout=10
        )
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stepping = False
        self._in_flight = False
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS simulation_control (
               singleton INTEGER PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL,
               run_id TEXT, model_call_budget INTEGER NOT NULL DEFAULT 0,
               model_calls_used INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)"""
        )
        self._db.execute(
            """INSERT OR IGNORE INTO simulation_control
               (singleton,status,run_id,model_call_budget,model_calls_used,updated_at)
               VALUES (1,'PAUSED',NULL,0,0,?)""",
            (self._now(),),
        )
        self._db.execute(
            "UPDATE simulation_control SET status='PAUSED', updated_at=? WHERE singleton=1 AND status!='PAUSED'",
            (self._now(),),
        )
        self._db.commit()
        self._db.execute("""CREATE TABLE IF NOT EXISTS simulation_clock (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), sim_utc TEXT NOT NULL, started_utc TEXT)""")
        self._db.execute(
            "INSERT OR IGNORE INTO simulation_clock VALUES (1,?,NULL)", (self._now(),)
        )
        # Do not advance the simulation for unobserved downtime after a crash.
        self._db.execute("UPDATE simulation_clock SET started_utc=NULL")
        self._db.commit()

    def clock(self) -> dict[str, object]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM simulation_clock WHERE singleton=1"
            ).fetchone()
            now = datetime.now(timezone.utc)
            sim = datetime.fromisoformat(row["sim_utc"])
            if row["started_utc"]:
                sim += max(
                    timedelta(), now - datetime.fromisoformat(row["started_utc"])
                )
            return {
                "real_utc": now.isoformat(),
                "sim_utc": sim.isoformat(),
                "paused": row["started_utc"] is None,
            }

    def _freeze_clock(self):
        self._db.execute(
            "UPDATE simulation_clock SET sim_utc=?,started_utc=NULL WHERE singleton=1",
            (self.clock()["sim_utc"],),
        )

    def state(self) -> dict[str, object]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM simulation_control WHERE singleton=1"
            ).fetchone()
            return {
                "status": str(row["status"]),
                "run_id": row["run_id"],
                "model_call_budget": int(row["model_call_budget"]),
                "model_calls_used": int(row["model_calls_used"]),
                "budget_remaining": max(
                    0, int(row["model_call_budget"]) - int(row["model_calls_used"])
                ),
            }

    def start(self, model_call_budget: object) -> dict[str, object]:
        if (
            isinstance(model_call_budget, bool)
            or not isinstance(model_call_budget, int)
            or not 1 <= model_call_budget <= 20
        ):
            raise ValueError("model_call_budget must be an integer between 1 and 20")
        with self._lock:
            current = self.state()
            if self._in_flight or self._stepping or current["status"] == "RUNNING":
                raise ValueError(
                    "wait for the active simulation turn before starting a new run"
                )
            if not self.runtime.client.is_configured:
                raise ValueError("model must be configured before starting simulation")
            if self.runtime.circuit_paused():
                raise ValueError("operator paused model calls")
            # A fresh world has no jobs. Seed only agents without an outstanding wake.
            pending = {
                j.owner_id
                for j in self.scheduler.list_jobs()
                if j.state in ("PENDING", "CLAIMED")
            }
            participants = self.runtime.engine.active_participants()
            if not participants:
                raise ValueError("world has no active participants")
            for owner in participants:
                if owner not in pending:
                    self.scheduler.schedule_at(
                        owner_id=owner,
                        purpose="COGNITION_WAKE",
                        due_at=datetime.now(timezone.utc),
                        payload_ref="simulation-start",
                        idempotency_key=f"start:{owner}:{uuid4().hex}",
                        priority=40,
                    )
            self._db.execute(
                "UPDATE simulation_clock SET started_utc=? WHERE singleton=1",
                (self._now(),),
            )
            self._db.execute(
                """UPDATE simulation_control SET status='RUNNING', run_id=?, model_call_budget=?,
                   model_calls_used=0, updated_at=? WHERE singleton=1""",
                (f"run_{uuid4().hex}", model_call_budget, self._now()),
            )
            self._db.commit()
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._work, name="nightcountry-simulation", daemon=True
                )
                self._thread.start()
            self._changed.set()
            return self.state()

    def pause(self) -> dict[str, object]:
        with self._lock:
            self._freeze_clock()
            self._db.execute(
                "UPDATE simulation_control SET status='PAUSED', updated_at=? WHERE singleton=1 AND status='RUNNING'",
                (self._now(),),
            )
            self._db.commit()
            self._changed.set()
            return self.state()

    def step(self, limit: int) -> dict[str, object]:
        with self._lock:
            if self.state()["status"] == "RUNNING" or self._in_flight or self._stepping:
                raise ValueError("pause simulation before a manual step")
            self._stepping = True
        try:
            return self.runtime.run_due_wakes(limit=limit)
        finally:
            with self._lock:
                self._stepping = False

    def close(self) -> None:
        self.pause()
        self._stop.set()
        self._changed.set()
        if self._thread is not None:
            self._thread.join()
        with self._lock:
            self._db.close()

    def _work(self) -> None:
        while not self._stop.is_set():
            claimed: list[object] = []
            worker_id = f"autonomous:{uuid4().hex}"
            with self._lock:
                state = self.state()
                if state["status"] != "RUNNING":
                    claimed = []
                elif state["budget_remaining"] == 0:
                    self._freeze_clock()
                    self._db.execute(
                        "UPDATE simulation_control SET status='BUDGET_EXHAUSTED', updated_at=? WHERE singleton=1",
                        (self._now(),),
                    )
                    self._db.commit()
                else:
                    claimed = self.scheduler.claim_due(
                        worker_id=worker_id,
                        now=datetime.now(timezone.utc),
                        lease_for=timedelta(minutes=5),
                        limit=1,
                    )
                    if claimed:
                        self._in_flight = True
                        self._db.execute(
                            "UPDATE simulation_control SET model_calls_used=model_calls_used+1, updated_at=? WHERE singleton=1",
                            (self._now(),),
                        )
                        self._db.commit()
            if claimed:
                try:
                    result=self.runtime.process_claimed_wakes(claimed, worker_id=worker_id)
                    if any(job["state"]=="PENDING" for job in result["results"]):
                        with self._lock, self._db:
                            self._db.execute("UPDATE simulation_control SET model_calls_used=model_calls_used-1 WHERE singleton=1")
                finally:
                    with self._lock:
                        self._in_flight = False
            else:
                self._changed.wait(0.25)
                self._changed.clear()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
