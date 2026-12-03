"""Opt-in: exactly one real daemon call, using a compacted local fixture for context."""

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from nightcountry_core.world_host import WorldHost


@unittest.skipUnless(
    os.getenv("NIGHT_COUNTRY_LIVE_DAEMON") == "1" and os.getenv("GLM_API_KEY"),
    "requires explicit daemon smoke opt-in and provider credentials",
)
class LiveResidentLoop(unittest.TestCase):
    def test_one_compacted_daemon_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            world = WorldHost("station", Path(folder) / "smoke.sqlite3")
            self.addCleanup(world.close)
            real = world.client.generate_json
            world.client.generate_json = lambda **kw: {
                "action": {"type": "WAIT"},
                "goal": "Greet Mara.",
            }
            for _ in range(3):
                world.runtime.run_turn(
                    agent_id="rhea", user_input="Remember to greet Mara in public."
                )
            world.engine.session_projection("rhea", manual=True)
            finished = threading.Event()

            def one_call(**kwargs):
                try:
                    return real(**kwargs)
                finally:
                    # Stop before the response settles so a second resident cannot be admitted.
                    world.simulation.stop_daemon()
                    finished.set()

            world.client.generate_json = one_call
            world.simulation.start_daemon()
            self.assertTrue(finished.wait(85))
            deadline = time.monotonic() + 10
            while world.simulation.state()["in_flight"] and time.monotonic() < deadline:
                time.sleep(0.05)
            state = world.simulation.state()
            self.assertEqual(
                ("STOPPED", 1, False),
                (state["status"], state["model_calls_used"], state["in_flight"]),
            )
            jobs = [
                j
                for j in world.scheduler.list_jobs()
                if j.purpose.startswith("DAEMON:") and j.attempt
            ]
            self.assertEqual(
                [("rhea", "SUCCEEDED")], [(j.owner_id, j.state) for j in jobs]
            )
            manifest = world.engine.latest_context("rhea")
            self.assertGreater(manifest["session_through_seq"], 0)
            self.assertGreater(manifest["session_recent_turns"], 0)
            self.assertEqual("core", manifest["compute"]["tier"])
