from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from nightcountry_core.server import create_server


class StubClient:
    is_configured = True
    model = "test-model"

    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        return {"speech": "The platform is still quiet.", "action": {"type": "WAIT"}}


class ServerTests(unittest.TestCase):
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
        self.server.engine.close()
        self.server.scheduler.close()
        self.thread.join(timeout=2)
        self.temp_dir.cleanup()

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
