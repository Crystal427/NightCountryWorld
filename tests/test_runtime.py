from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nightcountry_core.engine import WorldEngine
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler
from nightcountry_core.context import compile_context, cost


class StubClient:
    is_configured = True
    model = "test-model"

    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        self.system_prompt = system_prompt
        self.user_prompt = user_prompt
        return {"speech": "The old station is quiet.", "action": {"type": "WAIT"}}


class FailingClient(StubClient):
    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        raise RuntimeError("provider unavailable")


class RejectingClient(StubClient):
    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        return {"speech": "I should wait.", "action": {"type": "MOVE", "x": 99, "y": 99}}


class AgentRuntimeTests(unittest.TestCase):
    def test_long_conversation_cannot_displace_current_map(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WorldEngine(Path(folder)/"map.sqlite3")
            self.addCleanup(engine.close)
            engine.seed_demo()
            state = engine.world_state("rhea")
            turns = [{"text":"Old conversation. "*32} for _ in range(8)]
            def build():
                prompt, manifest = compile_context(state=state,agent_id="rhea",request="Examine the tin mug.",
                    system_prompt="World map.",recall=[],working=[],conversation=turns,budget=1400)
                self.assertLessEqual(manifest["tokens_estimated"],1400)
                return json.loads(prompt.split("):\n",1)[1])
            observation = build()
            self.assertEqual(state["ascii"],observation["ascii"])
            routes = json.loads(observation["ascii"].split("[LOCAL EXITS]\n")[1].splitlines()[0])
            self.assertTrue(routes)
            self.assertEqual({p["portal_id"]: p["to_place_id"] for p in state["portals"]
                              if p["from_place_id"] == state["place"]["place_id"]}, routes)
            self.assertLess(len(observation["conversation"]),len(turns))
            state["ascii"] += " " * 10000
            fallback = build()
            self.assertTrue(fallback["local_map"]["terrain"])
            self.assertEqual("tin_mug", fallback["targets"][0]["entity_id"])
            self.assertIn("portal-to-archives", [obj["entity_id"] for obj in fallback["targets"]])

    def test_context_budget_drops_long_recall_without_losing_authoritative_state(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WorldEngine(Path(folder) / "context.sqlite3")
            self.addCleanup(engine.close)
            engine.seed_demo()
            state = engine.world_state("rhea")
            prompt, manifest = compile_context(
                state=state,
                agent_id="rhea",
                request="现在在哪里？",
                system_prompt="Use the current map.",
                working=[],
                conversation=[],
                recall=[
                    {"memory_id": "old", "text": "Old location! " * 2000},
                    {"memory_id": "small", "text": "Arrived yesterday."},
                ],
                budget=1900,
            )
            self.assertNotIn("Old location!", prompt)
            self.assertNotIn("sealed_note", prompt)
            self.assertIn('"place_id":"station"', prompt)
            self.assertEqual(["small"], manifest["included_memory_ids"])
            self.assertGreater(manifest["omitted_count"], 0)
            self.assertEqual(
                cost("Use the current map.") + cost(prompt),
                manifest["tokens_estimated"],
            )
            self.assertLessEqual(manifest["tokens_estimated"], manifest["token_budget"])

    def test_replay_keeps_rejection_after_world_revision_changes_without_model_spend(
        self,
    ):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "replay.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            self.addCleanup(scheduler.close)
            runtime = AgentRuntime(engine, RejectingClient(), scheduler)
            first = runtime.run_turn(
                agent_id="rhea", user_input="Check the exit.", run_key="recovered-wake"
            )
            engine.apply_action(
                actor_id="mara",
                action={"type": "WAIT"},
                expected_version=0,
                idempotency_key="advance",
            )
            engine.close()
            reopened = WorldEngine(path)
            self.addCleanup(reopened.close)
            replay = AgentRuntime(reopened, FailingClient(), scheduler).run_turn(
                agent_id="rhea", user_input="Check the exit.", run_key="recovered-wake"
            )
            self.assertFalse(replay["accepted"])
            self.assertEqual(first["turn_event"], replay["turn_event"])
            self.assertEqual(first["wake"], replay["wake"])

    def test_turn_uses_observation_logs_event_and_persists_wake(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "world.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            client = StubClient()
            runtime = AgentRuntime(engine, client, scheduler)

            result = runtime.run_turn(agent_id="rhea", user_input="Look around and answer me.")

            self.assertTrue(result["accepted"])
            self.assertEqual("WAIT", result["proposed_action"]["type"])
            self.assertIn("visible_entities", client.user_prompt)
            self.assertNotIn("sealed_note", client.user_prompt)
            self.assertIn("The old station is quiet.", result["speech"])
            self.assertEqual(1, len(runtime.scheduled_wakes(owner_id="rhea")))
            self.assertEqual("AGENT_TURN", result["turn_event"]["kind"])
            engine.close()
            scheduler.close()

            restored = SQLiteScheduler(path)
            jobs = restored.list_jobs(owner_id="rhea")
            self.assertEqual(1, len(jobs))
            self.assertGreater(jobs[0].due_at, datetime.now(timezone.utc))
            restored.close()

    def test_explicit_step_runs_both_persisted_due_wakes_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "world.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            runtime = AgentRuntime(engine, StubClient(), scheduler)

            queued = runtime.queue_demo_wakes()
            result = runtime.run_due_wakes()

            self.assertEqual(["rhea", "mara"], [job["owner_id"] for job in queued])
            self.assertEqual(2, result["claimed"])
            self.assertEqual({"rhea", "mara"}, {item["agent_id"] for item in result["results"]})
            self.assertTrue(all(item["state"] == "SUCCEEDED" for item in result["results"]))
            self.assertTrue(all(item["accepted"] is True for item in result["results"]))
            self.assertTrue(all(isinstance(item["outcome"], str) and item["outcome"] for item in result["results"]))
            self.assertTrue(
                all(
                    saved.state == "SUCCEEDED"
                    for queued_job in queued
                    for saved in scheduler.list_jobs(owner_id=queued_job["owner_id"])
                    if saved.schedule_id == queued_job["schedule_id"]
                )
            )
            engine.close()
            scheduler.close()

    def test_rejected_world_action_is_reported_on_completed_wake(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "world.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            runtime = AgentRuntime(engine, RejectingClient(), scheduler)
            runtime.queue_demo_wakes()

            result = runtime.run_due_wakes(limit=1)
            completed_turn = result["results"][0]

            self.assertEqual("SUCCEEDED", completed_turn["state"])
            self.assertIs(completed_turn["accepted"], False)
            self.assertTrue(completed_turn["outcome"])
            engine.close()
            scheduler.close()

    def test_failed_due_turn_is_terminal_and_does_not_retry_spend(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "world.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            runtime = AgentRuntime(engine, FailingClient(), scheduler)
            runtime.queue_demo_wakes()

            first = runtime.run_due_wakes()
            second = runtime.run_due_wakes()

            self.assertEqual(2, first["claimed"])
            self.assertTrue(all(item["state"] == "FAILED" for item in first["results"]))
            self.assertEqual(0, second["claimed"])
            self.assertTrue(all(job.state == "FAILED" for job in scheduler.list_jobs() if job.payload_ref == "manual-demo-step"))
            engine.close()
            scheduler.close()


if __name__ == "__main__":
    unittest.main()
