from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from nightcountry_core.engine import WorldEngine
from nightcountry_core.glm import GLMClient
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler


@unittest.skipUnless(os.environ.get("GLM_API_KEY"), "set GLM_API_KEY for the live GLM check")
class LiveGLMTests(unittest.TestCase):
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
