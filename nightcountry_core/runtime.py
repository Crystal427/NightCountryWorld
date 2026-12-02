from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .engine import ActionRejected, WorldEngine
from .glm import GLMClient
from .scheduler import SQLiteScheduler, ScheduleJob


class AgentRuntime:
    """Runs one creature against an observation; the world engine stays authoritative."""

    def __init__(
        self,
        engine: WorldEngine,
        client: GLMClient,
        scheduler: SQLiteScheduler,
    ) -> None:
        self.engine = engine
        self.client = client
        self.scheduler = scheduler

    def run_turn(self, *, agent_id: str, user_input: str) -> dict[str, object]:
        if not isinstance(user_input, str) or not user_input.strip():
            raise ActionRejected("Enter a short prompt for the agent.")
        if len(user_input) > 2000:
            raise ActionRejected("Prompt must be 2,000 characters or fewer.")

        state = self.world_state_for(agent_id)
        profile = self.engine.agent_profile(agent_id)
        observation = {
            "world": state["world"],
            "place": state["place"],
            "ascii": state["ascii"],
            "visible_entities": state["entities"],
            "inventory": state["inventory"],
            "recent_events": [
                {"kind": event["kind"], "summary": event["summary"]}
                for event in state["events"]
                if event["kind"] != "AGENT_TURN"
            ],
        }
        system_prompt = (
            f"{profile['persona']}\n\n"
            "You are a participant in a persistent simulated world. The world engine, not you, "
            "decides whether an action succeeds. Use only the observation provided; do not "
            "invent unseen facts or claim to know hidden entities. Reply as one JSON object with "
            'exactly these keys: {"speech":"brief in-character response", "action":{...}}. '
            "Use one action from MOVE (x,y), TRAVERSE (portal_id), TAKE (item_id, quantity), "
            "DROP (item_id), PUT (item_id, container_id), OPEN/CLOSE (target_id), EXAMINE "
            "(target_id), USE (item_id), or WAIT. Entity IDs must come from the observation. "
            "If no safe action fits, choose WAIT."
        )
        user_prompt = (
            f"Player request: {user_input.strip()}\n\n"
            "Current observation (the only world facts you may rely on):\n"
            + json.dumps(observation, ensure_ascii=False, separators=(",", ":"))
        )
        completion = self.client.generate_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        speech_value = completion.get("speech", "")
        speech = speech_value.strip()[:1200] if isinstance(speech_value, str) else ""
        proposal = completion.get("action")
        if not isinstance(proposal, dict):
            proposal = {"type": "WAIT"}
        turn_id = uuid4().hex
        action_result: dict[str, object] | None = None
        accepted = False
        outcome = "No world action was proposed."
        if isinstance(proposal.get("type"), str):
            try:
                action_result = self.engine.apply_action(
                    actor_id=agent_id,
                    action=proposal,
                    expected_version=int(state["world"]["version"]),
                    idempotency_key=f"agent-action:{turn_id}",
                )
                accepted = True
                outcome = str(action_result["summary"])
            except ActionRejected as error:
                outcome = str(error)

        turn_event = self.engine.record_agent_turn(
            agent_id=agent_id,
            speech=speech,
            proposed_action=proposal,
            accepted=accepted,
            outcome=outcome,
            idempotency_key=f"agent-turn:{turn_id}",
        )
        wake = self.scheduler.propose_dynamic_wake(
            owner_id=agent_id,
            now=datetime.now(timezone.utc),
            proposed_after=timedelta(minutes=10),
            minimum=timedelta(minutes=5),
            maximum=timedelta(minutes=30),
            idempotency_key=f"wake:{agent_id}:{turn_id}",
        )
        return {
            "speech": speech,
            "proposed_action": proposal,
            "accepted": accepted,
            "outcome": outcome,
            "action_event": action_result,
            "turn_event": turn_event,
            "wake": self._wake_json(wake),
            "state": self.world_state_for(agent_id),
        }

    def world_state_for(self, viewer_id: str) -> dict[str, object]:
        state = self.engine.world_state(viewer_id)
        state["wakes"] = self.scheduled_wakes()
        return state

    def scheduled_wakes(self, *, owner_id: str | None = None) -> list[dict[str, object]]:
        return [self._wake_json(job) for job in self.scheduler.list_jobs(owner_id=owner_id)]

    def queue_demo_wakes(self) -> list[dict[str, object]]:
        now = datetime.now(timezone.utc)
        queued = []
        for agent_id in ("rhea", "mara"):
            profile = self.engine.agent_profile(agent_id)
            if profile["role"] != "PARTICIPANT":
                continue
            job = self.scheduler.schedule_at(
                owner_id=agent_id,
                purpose="COGNITION_WAKE",
                due_at=now,
                payload_ref="manual-demo-step",
                idempotency_key=f"manual-step:{agent_id}:{uuid4().hex}",
                priority=70,
            )
            queued.append(self._wake_json(job))
        return queued

    def run_due_wakes(self, *, limit: int = 2) -> dict[str, object]:
        if isinstance(limit, bool) or not 1 <= limit <= 2:
            raise ActionRejected("A manual step may run at most two due wakes.")
        worker_id = f"manual-step:{uuid4().hex}"
        now = datetime.now(timezone.utc)
        jobs = self.scheduler.claim_due(
            worker_id=worker_id,
            now=now,
            lease_for=timedelta(minutes=5),
            limit=limit,
        )
        results: list[dict[str, object]] = []
        for job in jobs:
            try:
                result = self.run_turn(
                    agent_id=job.owner_id,
                    user_input="Your persisted wake is due. Check your current observation and take one thoughtful step.",
                )
            except Exception as error:
                failure_code = type(error).__name__.upper()[:80]
                try:
                    failed = self.scheduler.fail(
                        schedule_id=job.schedule_id,
                        worker_id=worker_id,
                        now=datetime.now(timezone.utc),
                        failure_code=failure_code,
                    )
                    results.append(
                        {
                            "agent_id": job.owner_id,
                            "schedule_id": job.schedule_id,
                            "state": failed.state,
                            "failure_code": failed.failure_code,
                        }
                    )
                except RuntimeError:
                    results.append(
                        {"agent_id": job.owner_id, "schedule_id": job.schedule_id, "state": "LEASE_LOST"}
                    )
                continue

            completed = self.scheduler.complete(
                schedule_id=job.schedule_id,
                worker_id=worker_id,
                now=datetime.now(timezone.utc),
            )
            results.append(
                {
                    "agent_id": job.owner_id,
                    "schedule_id": job.schedule_id,
                    "state": completed.state,
                    "speech": result["speech"],
                    "accepted": result["accepted"],
                    "outcome": result["outcome"],
                }
            )
        return {"claimed": len(jobs), "results": results, "wakes": self.scheduled_wakes()}

    @staticmethod
    def _wake_json(job: ScheduleJob) -> dict[str, object]:
        return {
            "schedule_id": job.schedule_id,
            "owner_id": job.owner_id,
            "purpose": job.purpose,
            "due_at": job.due_at.isoformat(),
            "state": job.state,
            "attempt": job.attempt,
            "failure_code": job.failure_code,
        }
