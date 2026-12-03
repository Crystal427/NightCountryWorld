from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from nightcountry_core.engine import ActionRejected, StaleWorld, WorldEngine


class WorldEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "world.sqlite3"
        self.engine = WorldEngine(self.database_path)
        self.engine.seed_demo()

    def tearDown(self) -> None:
        self.engine.close()
        self.temp_dir.cleanup()

    def act(self, action: dict[str, object], *, actor_id: str = "rhea", key: str | None = None):
        version = int(self.engine.world_state(actor_id)["world"]["version"])
        return self.engine.apply_action(
            actor_id=actor_id,
            action=action,
            expected_version=version,
            idempotency_key=key or f"test:{version}:{action['type']}:{action.get('item_id', action.get('x', ''))}",
        )

    def test_participant_observation_hides_master_only_entities(self) -> None:
        participant = self.engine.world_state("rhea")
        master = self.engine.world_state("keeper")

        participant_ids = {item["entity_id"] for item in participant["entities"]}
        master_ids = {item["entity_id"] for item in master["entities"]}
        self.assertNotIn("sealed_note", participant_ids)
        self.assertNotIn("keeper", participant_ids)
        self.assertIn("sealed_note", master_ids)
        self.assertIn("keeper", master_ids)
        self.assertNotIn("Sealed note", participant["ascii"])

    def test_master_only_action_does_not_leak_through_participant_timeline(self) -> None:
        event = self.engine.apply_action(
            actor_id="keeper",
            action={"type": "TAKE", "item_id": "sealed_note", "quantity": 1},
            expected_version=0,
            idempotency_key="private-note-take",
        )
        self.assertEqual("sealed_note", event["payload"]["action"]["item_id"])
        self.assertNotIn("sealed_note", str(self.engine.world_state("rhea")["events"]))
        self.assertIn("sealed_note", str(self.engine.world_state("keeper")["events"]))

    def test_event_cursor_scans_hidden_rows_without_skipping_visible_events(
        self,
    ) -> None:
        hidden = self.engine.apply_action(
            actor_id="keeper",
            action={"type": "TAKE", "item_id": "sealed_note", "quantity": 1},
            expected_version=0,
            idempotency_key="cursor-hidden-event",
        )
        public = self.engine.apply_action(
            actor_id="rhea",
            action={"type": "MOVE", "x": 3, "y": 2},
            expected_version=1,
            idempotency_key="cursor-visible-event",
        )

        page = self.engine.events_after("rhea", 0, limit=1)

        self.assertEqual(
            [public["event_id"]], [event["event_id"] for event in page["events"]]
        )
        self.assertNotIn(hidden["event_id"], str(page["events"]))
        self.assertEqual(public["event_seq"], page["next_cursor"])
        self.assertFalse(page["has_more"])

    def test_memory_is_source_linked_budgeted_and_owner_filtered(self) -> None:
        event = self.engine.record_agent_turn(
            agent_id="rhea",
            speech="The archives are quiet.",
            proposed_action={"type": "WAIT"},
            accepted=True,
            outcome="waited",
            idempotency_key="memory-source-turn",
        )
        self.engine.store_memory(
            owner_id="rhea",
            text="The archives are quiet.",
            layer="EPISODIC",
            idempotency_key="memory-episode",
            source_event_id=str(event["event_id"]),
        )

        rhea = self.engine.recall_memory("rhea", "archives", token_budget=20)
        mara = self.engine.recall_memory("mara", "archives", token_budget=20)
        reflection = self.engine.reflect_memory("rhea", int(event["event_seq"]))

        self.assertEqual(event["event_id"], rhea["items"][0]["source_event_id"])
        self.assertEqual([], mara["items"])
        self.assertLessEqual(rhea["context_manifest"]["tokens_estimated"], 20)
        self.assertEqual("REFLECTION", reflection["layer"])

    def test_facing_and_social_body_state_are_viewer_filtered(self) -> None:
        self.engine.apply_action(
            actor_id="rhea",
            action={"type": "FACE", "direction": "west"},
            expected_version=0,
            idempotency_key="face-west",
        )
        state = self.engine.world_state("rhea")
        agents = {agent["agent_id"]: agent for agent in state["agents"]}

        self.assertEqual("WEST", agents["rhea"]["facing"])
        self.assertEqual("NEUTRAL", agents["rhea"]["emotion"]["state"])
        self.assertEqual(100, agents["rhea"]["body"]["energy"])
        self.assertTrue(agents["rhea"]["relationships"])
        self.assertNotIn("body", agents["mara"])
        self.assertEqual("PRIVATE", agents["mara"]["social_summary"]["visibility"])

    def test_action_is_atomic_versioned_and_idempotent(self) -> None:
        action = {"type": "MOVE", "x": 3, "y": 2}
        result = self.engine.apply_action(
            actor_id="rhea",
            action=action,
            expected_version=0,
            idempotency_key="move-east-once",
        )
        replay = self.engine.apply_action(
            actor_id="rhea",
            action=action,
            expected_version=0,
            idempotency_key="move-east-once",
        )

        self.assertEqual(result["event_id"], replay["event_id"])
        self.assertEqual(1, self.engine.world_state("rhea")["world"]["version"])

        with self.assertRaises(ActionRejected):
            self.engine.apply_action(
                actor_id="rhea",
                action={"type": "MOVE", "x": 2, "y": 2},
                expected_version=0,
                idempotency_key="move-east-once",
            )
        with self.assertRaises(StaleWorld):
            self.engine.apply_action(
                actor_id="rhea",
                action={"type": "WAIT"},
                expected_version=0,
                idempotency_key="stale-action",
            )
        self.assertEqual(1, self.engine.world_state("rhea")["world"]["version"])

    def test_timed_action_interrupt_timeout_resume_and_single_completion(self):
        self.act({"type": "READ", "duration_seconds": 600})
        self.engine.append_conversation_message(
            owner_id="rhea",
            viewer_id="rhea",
            sender_id="user",
            text="What are you reading?",
            idempotency_key="interrupt",
        )

        def activity():
            return next(
                a
                for a in self.engine.world_state("rhea")["agents"]
                if a["agent_id"] == "rhea"
            )["active_action"]

        paused = activity()
        self.assertEqual("INTERRUPTED", paused["status"])
        self.engine.close()
        self.engine = WorldEngine(self.database_path)
        self.assertEqual(paused, activity())
        resume = datetime.fromisoformat(paused["resume_at"])
        self.engine.reconcile_activities(resume + timedelta(seconds=1))
        self.assertEqual("RUNNING", activity()["status"])
        self.engine.reconcile_activities(resume + timedelta(minutes=11))
        self.engine.reconcile_activities(resume + timedelta(minutes=12))
        self.assertIsNone(activity())
        self.assertEqual(
            1,
            len(
                [
                    e
                    for e in self.engine.events_after("rhea")["events"]
                    if e["kind"] == "ACTIVITY_COMPLETED"
                ]
            ),
        )

    def test_invalid_move_has_no_world_or_event_side_effect(self) -> None:
        with self.assertRaises(ActionRejected):
            self.act({"type": "MOVE", "x": 4, "y": 2})
        state = self.engine.world_state("rhea")
        self.assertEqual(0, state["world"]["version"])
        self.assertEqual([], state["events"])

    def test_take_open_close_drop_and_put_are_rule_checked(self) -> None:
        self.act({"type": "MOVE", "x": 3, "y": 2})
        self.act({"type": "MOVE", "x": 4, "y": 2})
        self.act({"type": "CLOSE", "target_id": "supply_chest"})
        closed_version = int(self.engine.world_state("rhea")["world"]["version"])
        with self.assertRaises(ActionRejected):
            self.engine.apply_action(
                actor_id="rhea",
                action={"type": "TAKE", "item_id": "tin_mug", "quantity": 1},
                expected_version=closed_version,
                idempotency_key="take-closed-mug",
            )
        with self.assertRaises(ActionRejected):
            self.engine.apply_action(
                actor_id="rhea",
                action={"type": "EXAMINE", "target_id": "tin_mug"},
                expected_version=closed_version,
                idempotency_key="examine-closed-mug",
            )
        self.assertEqual(closed_version, self.engine.world_state("rhea")["world"]["version"])

        self.act({"type": "OPEN", "target_id": "supply_chest"})
        self.act({"type": "TAKE", "item_id": "tin_mug", "quantity": 1})
        self.assertEqual(["tin_mug"], [item["entity_id"] for item in self.engine.world_state("rhea")["inventory"]])
        self.act({"type": "PUT", "item_id": "tin_mug", "container_id": "supply_chest"})
        self.assertEqual([], self.engine.world_state("rhea")["inventory"])
        self.act({"type": "TAKE", "item_id": "tin_mug", "quantity": 1})
        self.act({"type": "DROP", "item_id": "tin_mug"})
        self.assertEqual([], self.engine.world_state("rhea")["inventory"])
        self.assertIn("tin_mug", {item["entity_id"] for item in self.engine.world_state("rhea")["entities"]})

    def test_traverse_moves_agent_between_places(self) -> None:
        for x in range(3, 14):
            self.act({"type": "MOVE", "x": x, "y": 2})
        self.act({"type": "TRAVERSE", "portal_id": "portal-to-archives"})
        state = self.engine.world_state("rhea")
        self.assertEqual("archives", state["place"]["place_id"])
        self.assertEqual("The Lower Archives", state["place"]["name"])

    def test_partial_take_splits_stack_and_preserves_quantity(self) -> None:
        self.act({"type": "MOVE", "x": 3, "y": 2})
        self.act({"type": "MOVE", "x": 4, "y": 2})
        self.act({"type": "TAKE", "item_id": "paper_map", "quantity": 1})
        state = self.engine.world_state("rhea")

        carried = state["inventory"]
        remaining = next(item for item in state["entities"] if item["entity_id"] == "paper_map")
        self.assertEqual(1, len(carried))
        self.assertEqual(1, carried[0]["quantity"])
        self.assertEqual(2, remaining["quantity"])

    def test_two_agents_cannot_take_the_same_item_from_one_revision(self) -> None:
        for x in (3, 4):
            self.act({"type": "MOVE", "x": x, "y": 2}, actor_id="rhea")
        for x in (7, 6):
            self.act({"type": "MOVE", "x": x, "y": 2}, actor_id="mara")
        contested_version = int(self.engine.world_state("rhea")["world"]["version"])

        def take(actor_id: str):
            return self.engine.apply_action(
                actor_id=actor_id,
                action={"type": "TAKE", "item_id": "tin_mug", "quantity": 1},
                expected_version=contested_version,
                idempotency_key=f"contest:{actor_id}",
            )

        successes = 0
        stale_rejections = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(take, actor_id) for actor_id in ("rhea", "mara")]
            for future in futures:
                try:
                    future.result()
                    successes += 1
                except StaleWorld:
                    stale_rejections += 1

        self.assertEqual(1, successes)
        self.assertEqual(1, stale_rejections)
        carried = self.engine.world_state("rhea")["inventory"] + self.engine.world_state("mara")["inventory"]
        self.assertEqual(["tin_mug"], [item["entity_id"] for item in carried])

    def test_events_and_world_state_survive_restart(self) -> None:
        self.act({"type": "WAIT"})
        version = int(self.engine.world_state("rhea")["world"]["version"])
        event_count = len(self.engine.world_state("rhea")["events"])
        self.engine.close()
        self.engine = WorldEngine(self.database_path)

        state = self.engine.world_state("rhea")
        self.assertEqual(version, state["world"]["version"])
        self.assertEqual(event_count, len(state["events"]))


if __name__ == "__main__":
    unittest.main()
