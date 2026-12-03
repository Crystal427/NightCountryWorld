"""A compacted resident must still see and act on the current town commons."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from nightcountry_core.world_host import WorldHost


class CommonsDaemonTests(unittest.TestCase):
    def test_folded_history_and_current_fixtures_coexist_in_both_worlds(self):
        with tempfile.TemporaryDirectory() as folder:
            for save, actor in (("station", "rhea"), ("lanternflower", "keisuke")):
                with self.subTest(save=save):
                    world = WorldHost(save, Path(folder) / (save + ".sqlite3"))
                    try:
                        engine = world.engine
                        engine.set_importance(actor, "background")
                        state = engine.world_state(actor)
                        resident = next(
                            a for a in state["agents"] if a["agent_id"] == actor
                        )
                        decisions = [
                            {
                                "type": "FORM_GROUP",
                                "name": "Lamplighters",
                                "role": "maker",
                            },
                            {
                                "type": "CRAFT_LANTERN",
                                "name": "Meeting light",
                                "x": resident["x"],
                                "y": resident["y"],
                            },
                        ]
                        world.runtime.client = Mock()
                        for action in decisions:
                            world.runtime.client.generate_json.return_value = {
                                "action": action,
                                "goal": "Light our meeting place.",
                            }
                            turn = world.runtime.run_turn(
                                agent_id=actor, user_input="Prepare the meeting."
                            )
                            self.assertTrue(turn["accepted"], turn["outcome"])
                        engine.session_projection(actor, manual=True)
                        lamp = next(
                            e
                            for e in engine.world_state(actor)["entities"]
                            if e["kind"] == "LANTERN"
                        )
                        world.runtime.client.generate_json.return_value = {
                            "action": {
                                "type": "SET_LANTERN",
                                "target_id": lamp["entity_id"],
                                "lit": True,
                            }
                        }
                        turn = world.runtime.run_turn(
                            agent_id=actor,
                            user_input="Light our lantern.",
                            wake_purpose="DAEMON:test-run",
                        )
                        self.assertTrue(turn["accepted"], turn["outcome"])
                        manifest = turn["context_manifest"]
                        self.assertGreater(manifest["session_through_seq"], 0)
                        self.assertEqual(manifest["compute"]["tier"], "background")
                        self.assertLessEqual(
                            manifest["tokens_estimated"], manifest["token_budget"]
                        )
                        prompt = world.runtime.client.generate_json.call_args.kwargs[
                            "user_prompt"
                        ]
                        observation = json.loads(prompt.split("):\n", 1)[1])
                        self.assertEqual(
                            observation["compaction_summary"]["goal"],
                            "Light our meeting place.",
                        )
                        self.assertEqual(
                            {"name": "Lamplighters", "role": "maker"},
                            observation["compaction_summary"]["progress"][-1][
                                "arguments"
                            ],
                        )
                        recent = engine.session_projection(actor)["recent_turns"][-1]
                        self.assertIs(recent["arguments"]["lit"], True)
                        self.assertEqual(
                            recent["arguments"]["target_id"], lamp["entity_id"]
                        )
                        self.assertIn("Lamplighters", prompt)
                        self.assertIn(lamp["entity_id"], prompt)
                        self.assertEqual(
                            engine.world_state(actor)["place"]["effects"][
                                "lit_lanterns"
                            ],
                            1,
                        )
                    finally:
                        world.close()
