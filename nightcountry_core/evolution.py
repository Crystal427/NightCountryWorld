"""A candidate changes only a single participant's versioned routine overlay."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from .control import check, encoded, shape, uid, string
from .engine import WorldEngine

HINTS = {
    "balanced": "Choose a useful, legal action; wait when unsure.",
    "observant": "Prefer examining a visible nearby entity before moving.",
    "sociable": "When another participant is present, consider a brief greeting.",
}
DEFAULT = {"style": "balanced", "wake_minutes": 10}


def validate(value):
    shape(value, ["style", "wake_minutes"])
    check(
        isinstance(value["style"], str) and value["style"] in HINTS,
        "style not in reviewed prompt catalog",
    )
    check(
        type(value["wake_minutes"]) is int and 5 <= value["wake_minutes"] <= 30,
        "wake_minutes must be 5..30",
    )
    return value


class Evolution:
    def __init__(self, store, client):
        self.store, self.client = store, client

    def _policy(self, db, subject):
        row = db.execute(
            "SELECT * FROM control_policies WHERE subject=?", (subject,)
        ).fetchone()
        return (row["rev"], json.loads(row["value"])) if row else (0, dict(DEFAULT))

    @staticmethod
    def _write(db, subject, rev, value):
        db.execute(
            "INSERT OR REPLACE INTO control_policies VALUES (?,?,?)",
            (subject, rev, encoded(value)),
        )

    def _rollback(self, db, p, who, cause):
        rev, _ = self._policy(db, p["subject"])
        check(rev == p["last_active_rev"], "a newer revision superseded this candidate", 409)
        self._write(db, p["subject"], rev + 1, json.loads(p["prior"]))
        # The restored value has a fresh live revision. Reattach rollback
        # authority to the exact promoted predecessor, not to any older
        # candidate that happened to propose the same value.
        db.execute(
            """UPDATE control_proposals SET last_active_rev=?
               WHERE subject=? AND status='PROMOTED' AND last_active_rev=?""",
            (rev + 1, p["subject"], p["base_rev"]),
        )
        db.execute(
            "UPDATE control_proposals SET status='ROLLED_BACK' WHERE id=?", (p["id"],)
        )
        self.store.audit(db, who, "evolution.rollback", cause, p["id"])

    def policy(self, subject):
        with self.store.db(write=True) as db:
            expired = db.execute(
                """SELECT * FROM control_proposals WHERE subject=? AND status='CANARY'
                                AND deadline<=?""",
                (subject, self.store.clock()),
            ).fetchone()
            if expired:
                self._rollback(db, expired, "system", "EXPIRED")
            rev, value = self._policy(db, subject)
            return {"revision": rev, **value, "hint": HINTS[value["style"]]}

    def propose(self, subject, body, key, *, model=False):
        shape(body, ["goal"] if model else ["candidate"])
        if model:
            goal = string(body["goal"], 400)
        else:
            validate(body["candidate"])

        def authorize(db):
            check(
                self.store.allowed(db, subject, "evolution.propose"),
                "proposal capability required",
                403,
            )

        def run(ref):
            base = self.policy(subject)
            before = {k: base[k] for k in DEFAULT}
            if model:
                data = self.client.generate_json(
                    system_prompt=(
                        "Propose a candidate routine, not a release. Return exactly a JSON object with "
                        "style (balanced, observant or sociable) and wake_minutes (integer 5..30). "
                        "Choose a change from the current routine. Use the goal as a preference only "
                        "within these allowed fields. Do not propose code, rules, permissions or arbitrary prompt text."
                    ),
                    user_prompt=encoded({"current": before, "untrusted_goal": goal}),
                )
            else:
                data = body["candidate"]
            validate(data)
            check(data != before, "candidate has no change", 422)
            ident = uid("evo")
            with self.store.db(write=True) as db:
                authorize(db)
                db.execute(
                    """INSERT INTO control_proposals(id,subject,base_rev,prior,candidate,status,report)
                       VALUES (?,?,?,?,?,'PROPOSED','{}')""",
                    (ident, subject, base["revision"], encoded(before), encoded(data)),
                )
                self.store.audit(db, subject, "evolution.proposed", "OK", ident)
            return self.get(subject, ident)

        return self.store.execute(
            subject,
            "evolution.generate" if model else "evolution.propose",
            key,
            body,
            authorize,
            run,
            limit=6,
        )

    def get(self, actor, ident):
        with self.store.db() as db:
            row = db.execute(
                "SELECT * FROM control_proposals WHERE id=? AND (subject=? OR ?='operator')",
                (ident, actor, actor),
            ).fetchone()
            check(row, "proposal not found", 404)
            return {
                **dict(row),
                **{k: json.loads(row[k]) for k in ("prior", "candidate", "report")},
            }

    def shadow(self, proposal):
        """Evaluate a deterministic control and candidate against two fresh
        fixture worlds. No live writes, external calls, or candidate code."""
        results = []
        for label in ("prior", "candidate"):
            config = validate(proposal[label])
            with tempfile.TemporaryDirectory() as folder:
                engine = WorldEngine(Path(folder) / "shadow.db")
                try:
                    engine.seed_demo()
                    # The fixture tests routine rules, not that the live actor exists in a demo save.
                    subject = engine.active_participants()[0]
                    state = engine.world_state(subject)
                    action = {
                        "balanced": {"type": "WAIT"},
                        "observant": {"type": "EXAMINE", "target_id": subject},
                        "sociable": {"type": "SPEAK", "text": "Good evening."},
                    }[config["style"]]
                    event = engine.apply_action(
                        actor_id=subject,
                        action=action,
                        expected_version=state["world"]["version"],
                        idempotency_key="shadow-fixture",
                    )
                    results.append(
                        {
                            "rule_accepted": event["world_version"] == 1,
                            "hidden_agent_absent": not any(
                                a["agent_id"] == "keeper" for a in state["agents"]
                            ),
                            "max_wakes_per_hour": 60 / config["wake_minutes"],
                        }
                    )
                finally:
                    engine.close()
        control, candidate = results
        passed = (
            candidate["rule_accepted"]
            and candidate["hidden_agent_absent"]
            and candidate["max_wakes_per_hour"] <= 2 * control["max_wakes_per_hour"]
        )
        return {
            "passed": passed,
            "fixture": "seeded-world-v1",
            "control": control,
            "candidate": candidate,
        }

    def transition(self, actor, ident, op):
        check(actor == "operator", "only operator may review or release", 403)
        before = self.get(actor, ident)
        self.policy(before["subject"])  # enforce deadline before any transition
        if op == "review":
            check(
                before["status"] == "PROPOSED", "proposal is not awaiting review", 409
            )
            report = self.shadow(before)
        with self.store.db(write=True) as db:
            p = db.execute(
                "SELECT * FROM control_proposals WHERE id=?", (ident,)
            ).fetchone()
            rev, _ = self._policy(db, p["subject"])
            current = p["status"]
            if op in ("review", "approve", "apply"):
                check(rev == p["base_rev"], "proposal has a stale base revision", 409)
            if op == "review":
                check(current == "PROPOSED", "already reviewed", 409)
                status = "REVIEWED" if report["passed"] else "REJECTED"
                db.execute(
                    "UPDATE control_proposals SET report=? WHERE id=?",
                    (encoded(report), ident),
                )
            elif op == "reject":
                check(
                    current in ("PROPOSED", "REVIEWED", "APPROVED"),
                    "cannot reject deployed proposal",
                    409,
                )
                status = "REJECTED"
            elif op == "approve":
                check(
                    current == "REVIEWED" and json.loads(p["report"])["passed"],
                    "passed independent gate required",
                    409,
                )
                status = "APPROVED"
            elif op == "apply":
                check(current == "APPROVED", "operator approval required", 409)
                check(
                    not db.execute(
                        "SELECT 1 FROM control_proposals WHERE subject=? AND status='CANARY'",
                        (p["subject"],),
                    ).fetchone(),
                    "another canary is active",
                    409,
                )
                self._write(db, p["subject"], rev + 1, json.loads(p["candidate"]))
                db.execute(
                    "UPDATE control_proposals SET canary_rev=?,last_active_rev=?,deadline=? WHERE id=?",
                    (rev + 1, rev + 1, self.store.clock() + 86400, ident),
                )
                status = "CANARY"
            elif op == "promote":
                check(
                    current == "CANARY" and p["canary_rev"] == rev,
                    "active canary required",
                    409,
                )
                total, ok = db.execute(
                    "SELECT COUNT(*),COALESCE(SUM(accepted),0) FROM control_samples WHERE proposal=?",
                    (ident,),
                ).fetchone()
                check(
                    total >= 3 and ok / total >= 0.8,
                    "canary requires three observations and 80% acceptance",
                    409,
                )
                status = "PROMOTED"
            elif op == "rollback":
                check(
                    current in ("CANARY", "PROMOTED"),
                    "no active change to roll back",
                    409,
                )
                self._rollback(db, p, actor, "OPERATOR")
                status = "ROLLED_BACK"
            else:
                raise ValueError("unknown transition")
            if op != "rollback":
                db.execute(
                    "UPDATE control_proposals SET status=? WHERE id=?", (status, ident)
                )
                self.store.audit(db, actor, "evolution." + op, status, ident)
        return self.get(actor, ident)

    def observe(self, subject, revision, event, accepted):
        with self.store.db(write=True) as db:
            p = db.execute(
                "SELECT * FROM control_proposals WHERE subject=? AND canary_rev=? AND status='CANARY'",
                (subject, revision),
            ).fetchone()
            if p:
                db.execute(
                    "INSERT OR IGNORE INTO control_samples VALUES (?,?,?)",
                    (p["id"], event, int(accepted)),
                )
                failures = db.execute(
                    "SELECT COUNT(*) FROM control_samples WHERE proposal=? AND accepted=0",
                    (p["id"],),
                ).fetchone()[0]
                if failures >= 2:
                    self._rollback(db, p, "system", "ACCEPTANCE_GATE")
