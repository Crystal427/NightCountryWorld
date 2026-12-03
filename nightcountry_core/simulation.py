from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .runtime import AgentRuntime
from .allocation import allocation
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
        columns = {
            r["name"] for r in self._db.execute("PRAGMA table_info(simulation_control)")
        }
        for name, declaration in (
            ("mode", "TEXT DEFAULT 'bounded'"),
            ("min_rest_seconds", "INTEGER DEFAULT 300"),
            ("max_rest_seconds", "INTEGER DEFAULT 1800"),
        ):
            if name not in columns:
                self._db.execute(
                    f"ALTER TABLE simulation_control ADD COLUMN {name} {declaration}"
                )
        self._db.execute(
            "UPDATE simulation_control SET status='PAUSED', updated_at=? WHERE singleton=1 AND mode='bounded' AND status!='PAUSED'",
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
                "mode": row["mode"],
                "in_flight": self._in_flight,
                "min_rest_seconds": row["min_rest_seconds"],
                "max_rest_seconds": row["max_rest_seconds"],
                "model_call_budget": None
                if row["mode"] == "daemon"
                else int(row["model_call_budget"]),
                "model_calls_used": int(row["model_calls_used"]),
                "budget_remaining": None
                if row["mode"] == "daemon"
                else max(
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
        return self._start("bounded", model_call_budget, 300, 1800)

    def start_daemon(self, min_rest_seconds=300, max_rest_seconds=1800):
        if (
            type(min_rest_seconds) is not int
            or type(max_rest_seconds) is not int
            or not 1 <= min_rest_seconds <= max_rest_seconds <= 86400
        ):
            raise ValueError(
                "rest bounds must be integer seconds: 1 <= min <= max <= 86400"
            )
        return self._start("daemon", 0, min_rest_seconds, max_rest_seconds)

    def resume(self):
        with self._lock:
            state = self.state()
            if state["mode"] != "daemon" or state["status"] != "PAUSED":
                raise ValueError("no paused daemon to resume")
            return self._start(
                "daemon",
                0,
                state["min_rest_seconds"],
                state["max_rest_seconds"],
                resume=True,
            )

    def recover(self):
        """Called after server bind and circuit setup, never while merely opening a save."""
        with self._lock:
            state = self.state()
            if state["mode"] == "daemon" and state["status"] == "RUNNING":
                self.pause()
                if (
                    self.runtime.client.is_configured
                    and not self.runtime.circuit_paused()
                ):
                    self.resume()

    def _start(self, mode, budget, minimum, maximum, *, resume=False):
        with self._lock:
            current = self.state()
            if (
                current["mode"] == "daemon"
                and current["status"] == "PAUSED"
                and not resume
            ):
                raise ValueError("resume or stop the paused daemon first")
            if self._in_flight or self._stepping or current["status"] == "RUNNING":
                raise ValueError(
                    "wait for the active simulation turn before starting a new run"
                )
            if not self.runtime.client.is_configured:
                raise ValueError("model must be configured before starting simulation")
            if self.runtime.circuit_paused():
                raise ValueError("operator paused model calls")
            # A fresh world has no jobs. Seed only agents without an outstanding wake.
            run_id = current["run_id"] if resume else f"run_{uuid4().hex}"
            purpose = f"DAEMON:{run_id}" if mode == "daemon" else "COGNITION_WAKE"
            pending = {j.owner_id for j in self.scheduler.active_jobs(purpose=purpose)}
            participants = self.runtime.engine.active_participants()
            if not participants:
                raise ValueError("world has no active participants")
            now = datetime.now(timezone.utc)
            for owner in participants:
                if owner not in pending:
                    self.scheduler.schedule_at(
                        owner_id=owner,
                        purpose=purpose,
                        due_at=now,
                        payload_ref="simulation-start",
                        idempotency_key=f"start:{owner}:{uuid4().hex}",
                        priority=allocation(self.runtime.engine.importance(owner))[
                            "priority"
                        ]
                        if mode == "daemon"
                        else 40,
                    )
            self._db.execute(
                "UPDATE simulation_clock SET started_utc=? WHERE singleton=1",
                (self._now(),),
            )
            self._db.execute(
                """UPDATE simulation_control SET status='RUNNING', mode=?, run_id=?, model_call_budget=?,
                   model_calls_used=?,min_rest_seconds=?,max_rest_seconds=?,updated_at=? WHERE singleton=1""",
                (
                    mode,
                    run_id,
                    budget,
                    current["model_calls_used"] if resume else 0,
                    minimum,
                    maximum,
                    self._now(),
                ),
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

    def pause(self, *, bounded_only=False) -> dict[str, object]:
        with self._lock:
            if bounded_only and self.state()["mode"] == "daemon":
                raise ValueError("use authenticated daemon controls")
            self._freeze_clock()
            self._db.execute(
                "UPDATE simulation_control SET status='PAUSED', updated_at=? WHERE singleton=1 AND status='RUNNING'",
                (self._now(),),
            )
            self._db.commit()
            self._changed.set()
            return self.state()

    def stop_daemon(self):
        with self._lock, self._db:
            state = self.state()
            if state["mode"] != "daemon":
                raise ValueError("no daemon to stop")
            self._freeze_clock()
            self._db.execute(
                "UPDATE simulation_control SET status='STOPPED',updated_at=?",
                (self._now(),),
            )
            self._db.commit()
            self.scheduler.cancel_daemon(
                "DAEMON:" + state["run_id"], keep_claimed=self._in_flight
            )
            self._changed.set()
            return self.state()

    def agent_context(self, owner, *, manual=False, private=False):
        state = self.state()
        engine = self.runtime.engine
        view = engine.session_projection(owner, manual=manual)
        if not private:
            del view["summary"], view["recent_turns"]
        compute = allocation(
            engine.importance(owner),
            (state["min_rest_seconds"], state["max_rest_seconds"]),
        )
        last = engine.latest_context(owner) or {}
        return {
            **view,
            "agent_id": owner,
            "allocation": compute,
            "last_prompt_tokens": last.get("tokens_estimated"),
            "last_prompt_budget": last.get("token_budget"),
        }

    def overview(self):
        state = self.state()
        agents = [self.agent_context(a) for a in self.runtime.engine.active_participants()]
        if state["mode"] == "daemon":
            lane = "DAEMON:" + state["run_id"]
            active = {j.owner_id: j for j in self.scheduler.active_jobs(purpose=lane)}
            for agent in agents:
                job = active.get(agent["agent_id"])
                agent["next_wake_utc"] = job.due_at.isoformat() if job else None
                agent["wake_state"] = job.state if job else None
                if job and job.payload_ref == "retry-after-failure":
                    agent["wake_state"] = "RETRY"
        return {"simulation": state, "agents": agents}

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
        with self._lock, self._db:
            self._stop.set()
            self._freeze_clock()
            if self.state()["mode"] != "daemon":
                self.pause()
        self._changed.set()
        if self._thread is not None:
            self._thread.join()
        with self._lock:
            self._db.close()

    def _work(self) -> None:
        reconcile_at = 0
        while not self._stop.is_set():
            claimed: list[object] = []
            delay = None
            worker_id = f"autonomous:{uuid4().hex}"
            with self._lock:
                state = self.state()
                daemon = state["mode"] == "daemon"
                purpose = "DAEMON:" + state["run_id"] if daemon else None
                bounds = state["min_rest_seconds"], state["max_rest_seconds"]
                if self._stop.is_set() or state["status"] != "RUNNING":
                    claimed = []
                elif self.runtime.circuit_paused():
                    self.pause()
                elif not daemon and state["budget_remaining"] == 0:
                    self._freeze_clock()
                    self._db.execute(
                        "UPDATE simulation_control SET status='BUDGET_EXHAUSTED', updated_at=? WHERE singleton=1",
                        (self._now(),),
                    )
                    self._db.commit()
                else:
                    if daemon and time.monotonic() >= reconcile_at:
                        self._reconcile(purpose)
                        reconcile_at = time.monotonic() + 30
                    claimed = self.scheduler.claim_due(
                        worker_id=worker_id,
                        now=datetime.now(timezone.utc),
                        lease_for=timedelta(minutes=5),
                        limit=1,
                        purpose=purpose,
                    )
                    if claimed:
                        self._in_flight = True
                        self._db.execute(
                            "UPDATE simulation_control SET model_calls_used=model_calls_used+1, updated_at=? WHERE singleton=1",
                            (self._now(),),
                        )
                        self._db.commit()
                    else:
                        delay = self.scheduler.next_delay(purpose) if daemon else 0.25
            if claimed:
                try:
                    result = self.runtime.process_claimed_wakes(
                        claimed, worker_id=worker_id, rest_bounds=bounds
                    )
                    if daemon and result["results"][0]["state"] == "FAILED":
                        owner = claimed[0].owner_id
                        policy = allocation(
                            self.runtime.engine.importance(owner), bounds
                        )
                        self.scheduler.schedule_at(
                            owner_id=owner,
                            purpose=purpose,
                            payload_ref="retry-after-failure",
                            due_at=datetime.now(timezone.utc)
                            + timedelta(seconds=policy["max_rest_seconds"]),
                            idempotency_key="retry:" + claimed[0].schedule_id,
                            priority=policy["priority"],
                        )
                    if any(job["state"] == "PENDING" for job in result["results"]):
                        with self._lock, self._db:
                            self._db.execute(
                                "UPDATE simulation_control SET model_calls_used=model_calls_used-1 WHERE singleton=1"
                            )
                finally:
                    with self._lock:
                        if daemon and self.state()["status"] == "STOPPED":
                            self.scheduler.cancel_daemon(purpose)
                        self._in_flight = False
            else:
                self._changed.wait(delay)
                self._changed.clear()

    def _reconcile(self, purpose):
        """Admit newly created residents and repair a crash between failure and retry."""
        pending = {j.owner_id for j in self.scheduler.active_jobs(purpose=purpose)}
        now = datetime.now(timezone.utc)
        for owner in self.runtime.engine.active_participants():
            if owner not in pending:
                self.runtime.engine.set_importance(owner, "supporting", only_missing=True)
                self.scheduler.schedule_at(
                    owner_id=owner,
                    purpose=purpose,
                    due_at=now,
                    payload_ref="resident-joined",
                    idempotency_key=f"join:{owner}:{uuid4().hex}",
                    priority=allocation(self.runtime.engine.importance(owner))[
                        "priority"
                    ],
                )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
