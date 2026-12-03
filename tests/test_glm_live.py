from __future__ import annotations

import os
import json
import threading
import time
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from nightcountry_core.server import create_server

from nightcountry_core.engine import WorldEngine
from nightcountry_core.glm import GLMClient
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler


@unittest.skipUnless(
    os.environ.get("GLM_API_KEY"), "set GLM_API_KEY for the live GLM check"
)
class LiveGLMTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("NIGHT_COUNTRY_LIVE_M23") == "1",
        "explicit opt-in to two extra real calls",
    )
    def test_real_conversation_recall_and_autonomous_wake(self):
        with tempfile.TemporaryDirectory() as folder:
            server = create_server(
                host="127.0.0.1", port=0, database_path=Path(folder) / "live.sqlite3"
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def api(path, body=None):
                req = Request(
                    f"http://127.0.0.1:{server.server_port}/api/{path}",
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(req, timeout=75) as res:
                    return json.load(res)

            try:
                body = {
                    "viewer": "rhea",
                    "text": "Please greet me briefly and WAIT.",
                    "idempotency_key": "live-message",
                }
                reply = api("conversations/rhea/messages", body)
                self.assertTrue(reply["turn"]["speech"])
                self.assertEqual(2, reply["conversation"]["revision"])
                self.assertFalse(api("conversations/rhea/messages", body)["created"])
                items = api("memory?viewer=rhea")["items"]
                self.assertTrue(
                    any(
                        m["source_event_id"] == reply["turn"]["turn_event"]["event_id"]
                        for m in items
                    )
                )
                api("simulation/start", {"model_call_budget": 1})
                deadline = time.monotonic() + 75
                while time.monotonic() < deadline:
                    state = api("state?viewer=mara")
                    if state["simulation"]["status"] != "RUNNING":
                        break
                    time.sleep(0.15)
                self.assertEqual("BUDGET_EXHAUSTED", state["simulation"]["status"])
                self.assertEqual(1, state["simulation"]["model_calls_used"])
                self.assertTrue(
                    any(
                        e["kind"] == "AGENT_TURN" and e["actor_id"] == "mara"
                        for e in state["events"]
                    )
                )
                self.assertTrue(api("memory?viewer=mara&layer=EPISODIC")["items"])
            finally:
                server.shutdown()
                server.simulation.close()
                server.server_close()
                server.engine.close()
                server.scheduler.close()
                thread.join()

    def test_agent_runtime_completes_a_glm_world_turn(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "world.sqlite3"
            engine = WorldEngine(path)
            engine.seed_demo()
            scheduler = SQLiteScheduler(path)
            runtime = AgentRuntime(engine, GLMClient(), scheduler)
            result = runtime.run_turn(
                agent_id="rhea",
                user_input="Please say hello briefly and choose WAIT as your action.",
            )
            self.assertTrue(result["speech"])
            self.assertTrue(result["accepted"])
            self.assertEqual("WAIT", result["proposed_action"]["type"])
            self.assertEqual("AGENT_TURN", result["turn_event"]["kind"])
            self.assertEqual(1, len(scheduler.list_jobs(owner_id="rhea")))
            engine.close()
            scheduler.close()


if __name__ == "__main__":
    unittest.main()
