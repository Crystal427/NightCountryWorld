import json
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nightcountry_core.allocation import allocation
from nightcountry_core.context import cost
from nightcountry_core.session_context import WAKE_REQUEST
from nightcountry_core.world_host import WorldHost


class Resident:
    is_configured = True

    def __init__(self):
        self.calls = []

    def generate_json(self, *, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        return {
            "action": {"type": "WAIT"},
            "speech": "Listening.",
            "next_wake_seconds": 0,
        }


class ResidentLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "save.sqlite3"
        self.world = WorldHost("station", self.path)
        self.client = Resident()
        self.world.runtime.client = self.client

    def tearDown(self):
        self.world.close()
        self.temp.cleanup()

    def reopen(self):
        self.world.close()
        self.world = WorldHost("station", self.path)
        self.world.runtime.client = self.client
        self.world.simulation.recover()

    def until(self, predicate, timeout=5):
        end = time.monotonic() + timeout
        while not predicate() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def rows(self, table):
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT * FROM " + table + " ORDER BY rowid").fetchall()

    def test_repeated_compaction_keeps_goal_refs_tail_and_full_immutable_archive(self):
        engine = self.world.engine
        engine.set_importance("rhea", "background")
        calls = self.client.calls

        def decide(**prompts):
            calls.append((prompts["system_prompt"], prompts["user_prompt"]))
            if len(calls) == 1:
                return {
                    "speech": "See you at the station.",
                    "action": {"type": "SPEAK", "target_id": "mara"},
                    "takeaway": "Promised to meet Mara at the station.",
                    "next_step": "Find the key.",
                }
            return {"action": {"type": "WAIT"}, "speech": "I am waiting. " * 22}

        self.client.generate_json = decide
        source = "Find Mara's missing key"
        turn = self.world.runtime.run_turn(agent_id="rhea", user_input=source)
        self.assertTrue(turn["accepted"])
        self.assertEqual(
            "See you at the station.", turn["action_event"]["payload"]["action"]["text"]
        )
        for _ in range(13):
            turn = self.world.runtime.run_turn(agent_id="rhea", user_input=WAKE_REQUEST)
        checkpoints = self.rows("context_checkpoints")
        self.assertGreater(len(checkpoints), 1)
        self.assertEqual("threshold", checkpoints[-1][-1])
        for system, prompt in calls:
            self.assertLessEqual(
                cost(system) + cost(prompt), allocation("background")["token_budget"]
            )
        obs = json.loads(calls[-1][1].split("):\n", 1)[1])
        self.assertEqual(source, obs["compaction_summary"]["goal"])
        self.assertEqual("Find the key.", obs["compaction_summary"]["next_step"])
        self.assertIn("mara", obs["compaction_summary"]["entity_refs"])
        self.assertTrue(obs["compaction_summary"]["memory_refs"])
        self.assertEqual(
            "station", obs["compaction_summary"]["last_observation"]["place"]
        )
        self.assertTrue(obs["recent_turns"])
        archive = {
            t: self.rows(t)
            for t in (
                "session_inputs",
                "session_turns",
                "world_events",
                "cognition_runs",
            )
        }
        self.assertEqual(calls, [(r[2], r[3]) for r in archive["session_inputs"]])
        after = engine.session_projection("rhea", manual=True)
        self.assertEqual("manual", after["last_trigger"])
        self.assertEqual(
            turn["turn_event"]["event_id"], after["recent_turns"][-1]["event"]
        )
        self.assertEqual(14, after["history_turns"])
        self.assertEqual(
            checkpoints, self.rows("context_checkpoints")[: len(checkpoints)]
        )
        self.reopen()
        self.assertEqual(after, self.world.engine.session_projection("rhea"))
        self.assertEqual("background", self.world.engine.importance("rhea"))
        self.assertEqual(archive, {t: self.rows(t) for t in archive})
        self.assertEqual(
            0, self.world.engine.session_projection("mara")["history_turns"]
        )

    def test_long_multibyte_turns_fit_background_budget_without_rewriting_history(self):
        self.world.engine.set_importance("rhea", "background")
        self.client.generate_json = lambda **kw: {
            "action": {"type": "SPEAK", "text": "字" * 500},
            "speech": "字" * 500, "goal": "目标" * 90, "next_step": "行动" * 70,
            "takeaway": "继续" * 70,
        }
        for i in range(8):
            turn = self.world.runtime.run_turn(agent_id="rhea", user_input="际" * 2000)
            manifest = turn["context_manifest"]
            self.assertLessEqual(manifest["tokens_estimated"], manifest["token_budget"])
        self.assertGreater(manifest["session_through_seq"], 0)
        self.assertGreater(manifest["session_recent_turns"], 0)
        observation = json.loads(self.rows("session_inputs")[-1][3].split("):\n", 1)[1])
        portals = self.world.engine.world_state("rhea")["portals"]
        self.assertTrue(observation["exits"])
        self.assertEqual(
            {p["portal_id"] for p in portals if p["from_place_id"] == "station"},
            {p["portal_id"] for p in observation["exits"]},
        )
        self.assertEqual("际" * 2000, self.rows("session_inputs")[0][1])

    def test_private_thought_alone_is_not_a_public_utterance(self):
        self.client.generate_json = lambda **kw: {
            "monologue": "private thought",
            "action": {"type": "SPEAK", "thought": "private thought"},
        }
        result = self.world.runtime.run_turn(agent_id="rhea", user_input="Say hello")
        self.assertFalse(result["accepted"])
        self.assertIsNone(result["action_event"])
        self.assertNotIn(
            "private thought", json.dumps(self.world.engine.world_state("mara"))
        )

    def test_manual_demo_precedes_overdue_core_followup(self):
        runtime = self.world.runtime
        runtime.run_turn(agent_id="rhea", user_input="Wait")
        demos = {job["schedule_id"] for job in runtime.queue_demo_wakes()}
        claimed = self.world.scheduler.claim_due(
            worker_id="manual", now=datetime.now(timezone.utc) + timedelta(hours=1),
            lease_for=timedelta(minutes=5), limit=2,
        )
        self.assertEqual(demos, {job.schedule_id for job in claimed})

    def test_daemon_runs_past_twenty_pause_resume_stop_and_legacy_isolation(self):
        sim, engine = self.world.simulation, self.world.engine
        with engine._transaction():
            for n in range(20):
                who = f"guest{n}"
                engine._insert_entity(
                    "night-country",
                    who,
                    "AGENT",
                    who,
                    "station",
                    3,
                    3,
                    "a",
                    "PUBLIC",
                    "",
                )
                engine._insert_agent(who, "PARTICIPANT", "A resident.")
        manual = self.world.runtime.queue_demo_wakes()[0]["schedule_id"]
        run = sim.start_daemon()
        self.until(
            lambda: len(self.client.calls) == 22 and not sim.state()["in_flight"], 10
        )
        self.assertEqual("RUNNING", sim.state()["status"])
        self.assertIsNone(sim.state()["budget_remaining"])
        self.assertEqual(22, sim.pause()["model_calls_used"])
        self.assertEqual(run["run_id"], sim.resume()["run_id"])
        self.assertEqual("STOPPED", sim.stop_daemon()["status"])
        self.assertFalse(
            self.world.scheduler.active_jobs(purpose="DAEMON:" + run["run_id"])
        )
        self.assertIn(
            manual, [j.schedule_id for j in self.world.scheduler.active_jobs()]
        )
        self.reopen()
        self.assertEqual("STOPPED", self.world.simulation.state()["status"])
        self.assertEqual(22, len(self.client.calls))

    def test_weighted_wakes_resume_after_restart_and_transient_failure(self):
        self.world.engine.set_importance("mara", "background")
        self.client.generate_json = self.fail_first_call
        sim = self.world.simulation
        run = sim.start_daemon(1, 6)
        lane = "DAEMON:" + run["run_id"]
        self.until(
            lambda: sim.state()["model_calls_used"] >= 2
            and not sim.state()["in_flight"]
        )
        jobs = [j for j in self.world.scheduler.list_jobs() if j.purpose == lane]
        self.assertEqual("rhea", next(j for j in jobs if j.state == "FAILED").owner_id)
        pending = {j.owner_id: j for j in jobs if j.state == "PENDING"}
        self.assertGreater(pending["rhea"].priority, pending["mara"].priority)
        self.assertLess(pending["rhea"].due_at, pending["mara"].due_at)
        self.reopen()
        self.assertEqual(run["run_id"], self.world.simulation.state()["run_id"])
        self.until(
            lambda: any(
                j.owner_id == "rhea" and j.state == "SUCCEEDED"
                for j in self.world.scheduler.list_jobs()
            ),
            6,
        )
        self.world.simulation.stop_daemon()
        core = self.world.simulation.agent_context("rhea")
        bg = self.world.simulation.agent_context("mara")
        self.assertGreater(core["last_prompt_budget"], bg["last_prompt_budget"])
        self.assertGreater(core["threshold_tokens"], bg["threshold_tokens"])
        self.assertLess(
            core["allocation"]["max_rest_seconds"], bg["allocation"]["max_rest_seconds"]
        )

    def fail_first_call(self, **kw):
        self.client.calls.append(kw)
        if len(self.client.calls) == 1:
            raise RuntimeError("provider unavailable")
        return {"action": {"type": "WAIT"}, "next_wake_seconds": -5}

    def test_stop_during_provider_call_does_not_leave_a_successor(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(**kw):
            entered.set()
            release.wait(5)
            return {"action": {"type": "WAIT"}}

        self.client.generate_json = blocked
        sim = self.world.simulation
        lane = "DAEMON:" + sim.start_daemon(1, 1)["run_id"]
        try:
            self.assertTrue(entered.wait(3))
            self.assertTrue(sim.stop_daemon()["in_flight"])
            with self.assertRaises(ValueError):
                sim.start_daemon()
        finally:
            release.set()
        self.until(lambda: not sim.state()["in_flight"])
        self.assertEqual([], self.world.scheduler.active_jobs(purpose=lane))
        self.assertEqual(1, sim.state()["model_calls_used"])
