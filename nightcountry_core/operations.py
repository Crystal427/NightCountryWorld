"""Versioned API for new capabilities; identity never comes from viewer/actor JSON."""

from __future__ import annotations

import os
import json
import re
from urllib.parse import parse_qs
from .control import ControlStore, PolicyError, check, shape
from .gateway import Gateway, CAPS
from .evolution import Evolution


class Operations:
    def __init__(self, path, engine, client, simulation):
        self.store = ControlStore(path, os.environ.get("NIGHT_COUNTRY_OPERATOR_TOKEN"))
        self.gateway = Gateway(
            self.store,
            engine,
            client,
            network=os.environ.get("NIGHT_COUNTRY_PUBLIC_RESEARCH") == "1",
        )
        self.evolution = Evolution(self.store, client)
        self.simulation = simulation

    def metrics(self):
        with self.store.db() as db:
            statuses = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT status,COUNT(*) FROM control_jobs GROUP BY status"
                )
            }
            durations = [
                r[0]
                for r in db.execute("""SELECT MAX(0,finished-started) FROM control_jobs
                        WHERE finished IS NOT NULL ORDER BY finished DESC LIMIT 100""")
            ]
            denied = db.execute(
                "SELECT COUNT(*) FROM control_audit WHERE status='DENIED'"
            ).fetchone()[0]
            wake = db.execute(
                "SELECT COUNT(*), MIN(due_at) FROM schedule_jobs WHERE state='PENDING'"
            ).fetchone()
            return {
                "operations": statuses,
                "denied": denied,
                "duration_p95_seconds": sorted(durations)[
                    int((len(durations) - 1) * 0.95)
                ]
                if durations
                else None,
                "pending_wakes": wake[0],
                "earliest_pending_utc": wake[1],
                "simulation": self.simulation.state(),
                "circuit_open": bool(
                    db.execute(
                        "SELECT 1 FROM control_flags WHERE name='paused' AND value=1"
                    ).fetchone()
                ),
            }

    def route(self, method, path, query, body, header):
        if method == "GET" and path == "health":
            with self.store.db() as db:
                db.execute("SELECT version FROM worlds LIMIT 1").fetchone()
            return {"status": "ready", "api_version": "1"}
        principal = self.store.principal(header)
        admin = principal == "operator"
        if method == "GET":
            if path == "daemon":
                check(admin, "operator authorization required", 403)
                return self.simulation.overview()
            if path.startswith("context/"):
                owner = path.removeprefix("context/")
                check(admin or principal == owner, "private resident context", 403)
                return self.simulation.agent_context(owner, private=True)
            if path == "tools":
                return {"tools": self.gateway.manifest(principal)}
            if path == "trace":
                return self.store.trace(
                    principal, int(parse_qs(query).get("after_seq", ["0"])[0])
                )
            if path.startswith("trace/"):
                ref = path.removeprefix("trace/")
                check(
                    re.fullmatch(r"(?:run|evo)_[a-f0-9]{32}", ref), "invalid trace ID"
                )
                with self.store.db() as db:
                    row = db.execute(
                        """SELECT id,subject,kind,status,started,finished,result FROM control_jobs
                                WHERE id=? AND (subject=? OR ?='operator')""",
                        (ref, principal, principal),
                    ).fetchone()
                    if row:
                        result = (
                            json.loads(row["result"])["result"] if row["result"] else {}
                        )
                        return {
                            **{k: row[k] for k in row.keys() if k != "result"},
                            "linked_refs": [
                                result[k]
                                for k in ("id", "run_id", "artifact_id")
                                if k in result
                            ],
                        }
                    p = self.evolution.get(principal, ref)
                    samples = db.execute(
                        "SELECT event,accepted FROM control_samples WHERE proposal=? ORDER BY rowid DESC LIMIT 100",
                        (ref,),
                    )
                    return {
                        "id": ref,
                        "subject": p["subject"],
                        "kind": "routine",
                        "status": p["status"],
                        "samples": [
                            {"turn_event_id": r[0], "accepted": bool(r[1])}
                            for r in samples
                        ],
                    }
            if path.startswith("evolution/"):
                return self.evolution.get(principal, path.split("/", 1)[1])
            if path == "policy":
                return self.evolution.policy(principal)
            if path in ("metrics", "plugins"):
                check(admin, "operator authorization required", 403)
                return (
                    self.metrics() if path == "metrics" else self.gateway.plugin_state()
                )
            raise PolicyError("route not found", 404)
        if path.startswith("operator/"):
            check(admin, "operator authorization required", 403)
            op = path.removeprefix("operator/")
            if op == "daemon/start":
                shape(body, optional=["min_rest_seconds", "max_rest_seconds"])
                return {"simulation": self.simulation.start_daemon(**body)}
            if op in ("daemon/pause", "daemon/resume", "daemon/stop"):
                shape(body)
                command = {"daemon/pause": self.simulation.pause, "daemon/resume": self.simulation.resume,
                           "daemon/stop": self.simulation.stop_daemon}[op]
                return {"simulation": command()}
            if op == "daemon/importance":
                shape(body, ["agent_id", "tier"])
                check(body["agent_id"] in self.gateway.engine.active_participants(), "unknown resident")
                self.gateway.engine.set_importance(body["agent_id"], body["tier"])
                return self.simulation.agent_context(body["agent_id"])
            if op == "tokens":
                shape(body, ["subject", "ttl_seconds"])
                return self.store.issue(body["subject"], body["ttl_seconds"])
            if op == "grants":
                shape(body, ["subject", "capability", "ttl_seconds"])
                check(
                    isinstance(body["capability"], str) and body["capability"] in CAPS,
                    "unknown capability",
                )
                return self.store.grant(
                    body["subject"], body["capability"], body["ttl_seconds"]
                )
            if op == "circuit":
                shape(body, ["paused"])
                check(type(body["paused"]) is bool, "paused must be a boolean")
                with self.store.db(write=True) as db:
                    db.execute(
                        "INSERT OR REPLACE INTO control_flags VALUES ('paused',?)",
                        (int(body["paused"]),),
                    )
                    self.store.audit(
                        db,
                        principal,
                        "circuit",
                        "PAUSED" if body["paused"] else "OPEN",
                        "control",
                    )
                if body["paused"]:
                    self.simulation.pause()
                return {"paused": body["paused"]}
            if op.startswith("plugins/"):
                return self.gateway.lifecycle(principal, op.split("/")[1], body)
            parts = op.split("/")
            if len(parts) == 3 and parts[0] == "evolution":
                shape(body)
                return self.evolution.transition(principal, parts[1], parts[2])
            raise PolicyError("route not found", 404)
        if path.startswith("context/") and path.endswith("/compact"):
            shape(body)
            owner = path.removeprefix("context/").removesuffix("/compact")
            check(admin or principal == owner, "private resident context", 403)
            return self.simulation.agent_context(owner, manual=True, private=True)
        if path == "tools/invoke":
            shape(body, ["tool_id", "arguments", "idempotency_key"])
            return self.gateway.invoke(
                principal, body["tool_id"], body["arguments"], body["idempotency_key"]
            )
        if path == "tools/plan":
            shape(body, ["request", "idempotency_key"])
            return self.gateway.plan(
                principal, body["request"], body["idempotency_key"]
            )
        if path in ("evolution/propose", "evolution/generate"):
            field = "candidate" if path.endswith("propose") else "goal"
            shape(body, [field, "idempotency_key"])
            return self.evolution.propose(
                principal,
                {field: body[field]},
                body["idempotency_key"],
                model=field == "goal",
            )
        raise PolicyError("route not found", 404)
