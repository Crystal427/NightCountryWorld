from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from nightcountry_core.server import create_server


class StubClient:
    is_configured = True
    model = "test-model"

    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        return {"speech": "The platform is still quiet.", "action": {"type": "WAIT"}}


class ServerTests(unittest.TestCase):
    def test_server_rejects_non_loopback_binds_before_touching_storage(self):
        target = Path(self.temp_dir.name) / "should-not-exist.db"
        for host in ("0.0.0.0","::","192.0.2.1","untrusted.example",""):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError,"loopback"):
                create_server(host=host,port=0,database_path=target)
        self.assertFalse(target.exists())

    def test_sse_write_timeout_is_set_before_headers_and_closes_stream(self):
        from nightcountry_core.server import SSE_WRITE_TIMEOUT
        handler = self.server.RequestHandlerClass.__new__(self.server.RequestHandlerClass)
        handler.world = self.server.worlds["station"]
        handler.connection = Mock()
        def stall(*_):
            handler.connection.settimeout.assert_called_once_with(SSE_WRITE_TIMEOUT)
            self.assertTrue(handler.close_connection)
            raise TimeoutError("slow reader")
        handler.send_response = stall
        handler._event_stream("rhea",0)
        self.assertLess(SSE_WRITE_TIMEOUT,30)

    def test_start_queues_located_participants_from_custom_world(self):
        engine = self.server.engine
        with engine._lock, engine._db:
            engine._db.execute("UPDATE agents SET role='OBSERVER' WHERE agent_id IN ('rhea','mara')")
            for number in range(8):
                name = f"lantern_{number}"
                visibility = "HIDDEN" if number == 7 else "PUBLIC"
                engine._insert_entity("night-country",name,"AGENT",name,"station",3,3,"a",visibility,"")
                engine._insert_agent(name,"PARTICIPANT","A town resident.")
        self.server.runtime.client = StubClient()
        self.api("simulation/start", {"model_call_budget": 1})
        deadline = time.monotonic()+3
        while time.monotonic()<deadline and self.server.simulation.state()["status"]=="RUNNING":
            time.sleep(.02)
        jobs = self.server.scheduler.list_jobs()
        self.assertEqual({f"lantern_{i}" for i in range(7)},{job.owner_id for job in jobs})
        self.assertEqual(1,sum(job.state=="SUCCEEDED" for job in jobs))
        demo = self.server.runtime.queue_demo_wakes()
        self.assertEqual(["lantern_0","lantern_1"],[job["owner_id"] for job in demo])

    def test_replay_after_working_memory_rollover_keeps_newer_notes_and_long_outcome(self):
        class Speaker(StubClient):
            def generate_json(self, **kw):
                return {"speech":"Hello","action":{"type":"SPEAK","text":"x"*500}}
        self.server.runtime.client=Speaker()
        route="conversations/rhea/messages"
        body={"viewer":"rhea","text":"Greet the room","idempotency_key":"first"}
        original=self.api(route,body)
        for n in range(26):
            self.api(route,{**body,"idempotency_key":f"later:{n}"})
        notes=self.api("memory?viewer=rhea&layer=WORKING")
        replay=self.api(route,body)
        self.assertEqual(original["turn"]["outcome"],replay["turn"]["outcome"])
        self.assertEqual(notes["items"],self.api("memory?viewer=rhea&layer=WORKING")["items"])
        self.assertEqual(54,replay["conversation"]["messages"][-1]["sequence"])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            database_path=Path(self.temp_dir.name) / "server.sqlite3",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server.simulation.close()
        self.server.creator.close()
        self.server.engine.close()
        self.server.scheduler.close()
        self.thread.join(timeout=2)
        self.temp_dir.cleanup()

    def api(self, path, body=None, headers=None):
        req = Request(
            self.base_url + "/api/" + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        with urlopen(req) as res:
            return json.load(res)

    def test_growth_requires_review_and_installs_reachable_return_route(self):
        req = {
            "viewer": "rhea",
            "origin_place_id": "station",
            "requested_depth": 1,
            "max_new_places": 1,
            "reason": "explore nearby",
            "idempotency_key": "grow",
        }
        path = "world/growth/requests"
        result = self.api(path, req)
        self.assertEqual(result, self.api(path, req))
        self.assertFalse(self.api(path + "?viewer=mara")["requests"])
        approval = path + "/" + result["request_id"] + "/approve"
        place = {
            "place_id": "grove",
            "name": "Grove",
            "description": "Mossy",
            "width": 5,
            "height": 3,
            "terrain": ["#####", "#...#", "#####"],
        }
        with self.assertRaises(HTTPError):
            self.api(approval, {"viewer": "rhea", "place": place})
        with self.assertRaises(HTTPError):
            self.api(
                approval,
                {
                    "viewer": "keeper",
                    "place": {**place, "terrain": ["#####", "#.#.#", "#####"]},
                },
            )
        created = self.api(approval, {"viewer": "keeper", "place": place})
        state = self.api("state?viewer=rhea")
        self.assertEqual(1, state["world"]["version"])
        self.assertEqual("APPROVED", created["status"])
        self.assertEqual(state["event_cursor"], created["event"]["event_seq"])
        links = [p for p in state["portals"] if p["portal_id"] in created["portal_ids"]]
        self.assertEqual(
            {("station", "grove"), ("grove", "station")},
            {(p["from_place_id"], p["to_place_id"]) for p in links},
        )
        self.assertNotIn("keeper", str(state["events"]))

    def test_public_directed_speech_creates_one_memory_wake_and_relationship_change(
        self,
    ):
        before = self.api("state?viewer=rhea")
        actor = lambda s: next(a for a in s["agents"] if a["agent_id"] == "rhea")
        req = {
            "actor_id": "rhea",
            "expected_version": 0,
            "idempotency_key": "greeting",
            "action": {"type": "SPEAK", "target_id": "mara", "text": "Hello Mara!"},
        }
        result = self.api("actions", req)
        self.api("actions", req)
        self.assertGreater(
            actor(result["state"])["relationships"][0]["affinity"],
            actor(before)["relationships"][0]["affinity"],
        )
        state = self.api("state?viewer=mara")
        self.assertEqual("Hello Mara!", actor(state)["speech"]["text"])
        self.assertEqual(1, len(state["wakes"]))
        self.assertEqual(1, len(self.api("memory?viewer=mara&query=hello")["items"]))
        self.assertEqual([], self.api("memory?viewer=rhea&query=hello")["items"])

    def test_notebook_reflection_retrieval_restart_and_index_rebuild(self):
        self.server.runtime.client = StubClient()
        for n in range(4):
            self.api(
                "conversations/rhea/messages",
                {
                    "viewer": "rhea",
                    "text": "Inspect the platform.",
                    "idempotency_key": f"note:{n}",
                },
            )
        data = self.api("memory/notebook?viewer=rhea")
        self.assertIn("[[topics/semantic]]", data["files"]["MEMORY.md"])
        self.assertIn("[[topics/working]]", data["files"]["MEMORY.md"])
        self.assertIn("[source: evt_", str(data["files"]))
        self.assertEqual(
            ["MEMORY.md"],
            list(self.api("memory/notebook?viewer=mara&owner=rhea")["files"]),
        )
        with self.assertRaises(HTTPError):
            self.api("conversations/rhea?viewer=mara")
        with self.assertRaises(HTTPError):
            self.api("memory/rebuild", {"viewer": "mara"})
        matched = self.api("memory?viewer=rhea&query=platform")
        self.assertTrue(matched["items"])
        self.assertTrue(matched["last_turn_manifest"]["included_memory_ids"])
        self.api("memory/rebuild", {"viewer": "keeper"})
        self.assertEqual(matched, self.api("memory?viewer=rhea&query=platform"))
        from nightcountry_core.engine import WorldEngine

        reopened = WorldEngine(Path(self.temp_dir.name) / "server.sqlite3")
        try:
            self.assertEqual(data, reopened.memory_notebook("rhea", "rhea"))
        finally:
            reopened.close()

    def test_sse_reconnect_scans_hidden_messages_without_serializing_them(self):
        self.server.runtime.client = StubClient()
        first = self.api(
            "actions",
            {
                "actor_id": "mara",
                "expected_version": 0,
                "idempotency_key": "start",
                "action": {"type": "WAIT"},
            },
        )
        self.api(
            "conversations/rhea/messages",
            {
                "viewer": "rhea",
                "text": "unshared-secret-phrase",
                "idempotency_key": "private",
            },
        )
        req = Request(
            self.base_url + "/api/stream?viewer=mara&after_seq=0",
            headers={"Last-Event-ID": str(first["event"]["event_seq"])},
        )
        with urlopen(req) as response:
            response.readline()
            response.readline()
            frame = json.loads(response.readline().decode().removeprefix("data: "))
        self.assertNotIn("unshared-secret-phrase", str(frame))
        self.assertEqual(["WAIT"], [e["kind"] for e in frame["events"]])
        self.assertGreater(frame["next_cursor"], frame["events"][-1]["event_seq"])
        empty = self.api(
            f"updates?viewer=mara&wait_ms=25&after_seq={frame['next_cursor']}"
        )
        self.assertEqual([], empty["events"])

    def test_pause_in_flight_spends_only_one_call(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingClient(StubClient):
            def generate_json(self, **kw):
                entered.set()
                release.wait(3)
                raise RuntimeError("provider diagnostic must not be persisted")

        self.server.runtime.client = BlockingClient()
        self.api("simulation/start", {"model_call_budget": 2})
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(
                "PAUSED", self.api("simulation/pause", {})["simulation"]["status"]
            )
        finally:
            release.set()
        deadline = time.monotonic() + 2
        while (
            not any(j.state == "FAILED" for j in self.server.scheduler.list_jobs())
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        failed = [j for j in self.server.scheduler.list_jobs() if j.state == "FAILED"]
        self.assertEqual(["RUNTIMEERROR"], [j.failure_code for j in failed])
        state = self.api("state?viewer=rhea")
        self.assertEqual(1, state["simulation"]["model_calls_used"])
        self.assertTrue(state["clock"]["paused"])

    def test_restart_recovers_paused_without_spend_and_requires_explicit_limits(self):
        from nightcountry_core.simulation import SimulationController
        import sqlite3

        path = Path(self.temp_dir.name) / "server.sqlite3"
        # Emulate a process lost between reservation and provider response.
        with sqlite3.connect(path) as db:
            db.execute(
                "UPDATE simulation_control SET status='RUNNING',model_calls_used=1,model_call_budget=3"
            )
        ctl = SimulationController(path, self.server.runtime, self.server.scheduler)
        try:
            self.assertEqual("PAUSED", ctl.state()["status"])
            self.assertEqual(1, ctl.state()["model_calls_used"])
            self.assertTrue(ctl.clock()["paused"])
        finally:
            ctl.close()
        for route, body in (
            ("start", {}),
            ("start", {"model_call_budget": True}),
            ("start", {"model_call_budget": 21}),
            ("step", {}),
            ("step", {"max_turns": 3}),
        ):
            with self.subTest(route=route, body=body), self.assertRaises(HTTPError):
                self.api("simulation/" + route, body)

    def test_ui_state_and_authoritative_action_routes(self) -> None:
        with urlopen(f"{self.base_url}/") as response:
            self.assertEqual(200, response.status)
            self.assertIn(b"The Last Stop", response.read())
        with urlopen(f"{self.base_url}/api/state?viewer=rhea") as response:
            state = json.loads(response.read())
        self.assertEqual(0, state["world"]["version"])
        self.assertIn("[MAP]", state["ascii"])

        body = json.dumps(
            {
                "actor_id": "rhea",
                "expected_version": 0,
                "idempotency_key": "http-move-1",
                "action": {"type": "MOVE", "x": 3, "y": 2},
            }
        ).encode()
        request = Request(
            f"{self.base_url}/api/actions",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            result = json.loads(response.read())
        self.assertEqual(1, result["state"]["world"]["version"])
        self.assertEqual("MOVE", result["event"]["kind"])

    def test_viewer_updates_and_sse_use_resumable_event_cursor(self) -> None:
        event = self.server.engine.apply_action(
            actor_id="rhea",
            action={"type": "MOVE", "x": 3, "y": 2},
            expected_version=0,
            idempotency_key="updates-route-move",
        )
        with urlopen(
            f"{self.base_url}/api/updates?viewer=rhea&after_seq=0"
        ) as response:
            payload = json.loads(response.read())
        self.assertEqual("rhea", payload["viewer"])
        self.assertEqual(event["event_id"], payload["events"][0]["event_id"])
        self.assertEqual(event["event_seq"], payload["next_cursor"])

        with urlopen(f"{self.base_url}/api/stream?viewer=rhea&after_seq=0") as response:
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            self.assertEqual(
                f"id: {event['event_seq']}\n".encode(), response.readline()
            )
            self.assertEqual(b"event: update\n", response.readline())

    def test_autonomous_run_has_finite_budget_and_failure_safe_terminal_state(
        self,
    ) -> None:
        self.server.runtime.client = StubClient()
        self.server.runtime.queue_demo_wakes()
        request = Request(
            f"{self.base_url}/api/simulation/start",
            data=json.dumps({"model_call_budget": 1}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            started = json.loads(response.read())["simulation"]
        self.assertEqual("RUNNING", started["status"])

        deadline = time.monotonic() + 3
        state = self.server.simulation.state()
        while state["status"] == "RUNNING" and time.monotonic() < deadline:
            time.sleep(0.02)
            state = self.server.simulation.state()
        self.assertEqual("BUDGET_EXHAUSTED", state["status"])
        self.assertEqual(1, state["model_calls_used"])
        self.assertEqual(0, state["budget_remaining"])

    def test_conversation_persists_speech_and_idempotent_retry_does_not_recall_model(
        self,
    ) -> None:
        class CountingClient(StubClient):
            calls = 0

            def generate_json(
                self, *, system_prompt: str, user_prompt: str
            ) -> dict[str, object]:
                self.calls += 1
                return super().generate_json(
                    system_prompt=system_prompt, user_prompt=user_prompt
                )

        client = CountingClient()
        self.server.runtime.client = client
        request_body = {
            "viewer": "rhea",
            "text": "Are you safe?",
            "idempotency_key": "conversation-message-1",
        }
        request = Request(
            f"{self.base_url}/api/conversations/rhea/messages",
            data=json.dumps(request_body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            first = json.loads(response.read())
        self.assertEqual(1, client.calls)
        self.assertEqual(2, first["conversation"]["revision"])
        self.assertEqual(
            "The platform is still quiet.", first["conversation"]["messages"][1]["text"]
        )

        retry = Request(
            f"{self.base_url}/api/conversations/rhea/messages",
            data=json.dumps(request_body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(retry) as response:
            repeated = json.loads(response.read())
        self.assertFalse(repeated["created"])
        self.assertEqual(1, client.calls)

    def test_action_and_agent_turn_states_keep_current_wakes(self) -> None:
        class StubClient:
            is_configured = True
            model = "test-model"

            def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
                return {"speech": "I will wait.", "action": {"type": "WAIT"}}

        queued = self.server.runtime.queue_demo_wakes()
        action_request = Request(
            f"{self.base_url}/api/actions",
            data=json.dumps({
                "actor_id": "rhea", "expected_version": 0,
                "idempotency_key": "wake-state-move", "action": {"type": "MOVE", "x": 3, "y": 2},
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(action_request) as response:
            action_result = json.loads(response.read())
        action_wakes = action_result["state"]["wakes"]
        self.assertTrue({job["schedule_id"] for job in queued}.issubset(
            {job["schedule_id"] for job in action_wakes}
        ))

        self.server.runtime.client = StubClient()
        turn_request = Request(
            f"{self.base_url}/api/agent-turn",
            data=b'{"agent_id":"rhea","input":"Wait here."}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(turn_request) as response:
            turn_result = json.loads(response.read())
        turn_wakes = turn_result["state"]["wakes"]
        self.assertGreaterEqual(len(turn_wakes), len(action_wakes) + 1)
        self.assertTrue(any(job["owner_id"] == "rhea" and job["state"] == "PENDING" for job in turn_wakes))

    def test_static_assets_are_served_from_fixed_paths(self) -> None:
        with urlopen(f"{self.base_url}/static/app.js") as response:
            self.assertEqual(200, response.status)
            self.assertIn(b"agent-turn", response.read())

    def test_explicit_wake_controls_queue_and_run_both_agents(self) -> None:
        self.server.runtime.client = StubClient()
        queue_request = Request(
            f"{self.base_url}/api/scheduler/queue-demo",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(queue_request) as response:
            queued = json.loads(response.read())["queued"]
        self.assertEqual({"rhea", "mara"}, {job["owner_id"] for job in queued})

        run_request = Request(
            f"{self.base_url}/api/scheduler/run-due",
            data=b'{"limit":2}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(run_request) as response:
            result = json.loads(response.read())
        self.assertEqual(2, result["claimed"])
        self.assertTrue(all(item["state"] == "SUCCEEDED" for item in result["results"]))


if __name__ == "__main__":
    unittest.main()
