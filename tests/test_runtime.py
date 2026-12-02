from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nightcountry_core.engine import WorldEngine
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler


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
