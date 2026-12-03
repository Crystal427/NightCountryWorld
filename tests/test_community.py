import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from examples.novel_world.society_demo import festival_session
from nightcountry_core.context import compile_context
from nightcountry_core.engine import ActionRejected, StaleWorld, WorldEngine
from nightcountry_core.glm import GLMClient


class CommunityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "world.sqlite3"
        self.engine = WorldEngine(self.path)
        self.addCleanup(lambda: self.engine.close())
        self.engine.seed_demo()

    def act(self, aid, kind, **fields):
        return self.engine.apply_action(
            actor_id=aid,
            action={"type": kind, **fields},
            expected_version=None,
            idempotency_key=uuid4().hex,
        )

    def groups(self):
        return self.engine.world_state()["society"]["groups"]

    def test_membership_and_independent_consent_survive_restart(self):
        self.act("rhea", "FORM_GROUP", name="Lantern crew", role="organizer")
        gid = self.groups()[0]["group_id"]
        self.act(
            "rhea",
            "PROPOSE_PLAN",
            group_id=gid,
            goal="Meet at the station at dusk",
            role="host",
        )
        pid = self.groups()[0]["plans"][0]["plan_id"]
        for aid in ("mara", "rhea"):
            with self.assertRaises(ActionRejected):
                self.act(aid, "AGREE_PLAN", plan_id=pid, role="sign painter")
        self.act("mara", "JOIN_GROUP", group_id=gid, role="painter")
        self.act("mara", "AGREE_PLAN", plan_id=pid, role="paint the route sign")
        self.engine.close()
        self.engine = WorldEngine(self.path)
        group = self.groups()[0]
        self.assertEqual(["mara", "rhea"], [m["agent_id"] for m in group["members"]])
        plan = group["plans"][0]
        self.assertEqual(("agreed", 2), (plan["status"], len(plan["pledges"])))
        self.assertIn("paint the route sign", self.engine.world_state("mara")["ascii"])
        self.act("mara", "LEAVE_GROUP", group_id=gid)
        self.assertEqual("proposed", self.groups()[0]["plans"][0]["status"])
        self.act("rhea", "LEAVE_GROUP", group_id=gid)
        self.assertFalse(self.groups())

    def test_local_boards_threads_and_event_visibility(self):
        self.act("rhea", "POST_NOTICE", category="rumor", text="Bells heard at dawn")
        notice = self.engine.world_state("mara")["society"]["notices"][0]
        self.act(
            "mara",
            "REPLY_NOTICE",
            notice_id=notice["notice_id"],
            text="I heard them too.",
        )
        reply = self.engine.world_state()["society"]["notices"][0]
        self.assertEqual(
            ("rumor", notice["notice_id"]), (reply["category"], reply["reply_to"])
        )
        self.assertIn(reply["text"], self.engine.world_state()["ascii"])
        self.act("rhea", "WRITE_SIGN", x=2, y=3, name="Board arrow", text="Read the chapel board")
        sign = next(e for e in self.engine.world_state()["entities"] if e["kind"] == "SIGN")
        examined = self.act("rhea", "EXAMINE", target_id=sign["entity_id"])
        self.assertEqual("LOCAL", examined["visibility"])
        self.act("mara", "MOVE", direction="SOUTH")
        for _ in range(5):
            self.act("mara", "MOVE", direction="EAST")
        self.act("mara", "TRAVERSE", portal_id="portal-to-archives")
        remote = self.engine.world_state("mara")
        self.assertNotIn(notice["text"], str(remote))
        self.assertNotIn(notice["text"], str(self.engine.events_after("mara")))
        self.assertNotIn(sign["description"], str(remote))
        self.assertNotIn(examined["event_id"], str(self.engine.events_after("mara")))
        with self.assertRaises(ActionRejected):
            self.act(
                "mara",
                "REPLY_NOTICE",
                notice_id=notice["notice_id"],
                text="Remote reply",
            )

    def test_busy_board_does_not_hide_reachable_lantern_from_model(self):
        self.act("rhea", "CRAFT_LANTERN", x=2, y=3, name="Route marker")
        for i in range(16):
            self.act("mara", "POST_NOTICE", category="notice", text=f"{i}: " + "a" * 220)
        prompt, manifest = compile_context(
            state=self.engine.world_state(), agent_id="rhea", request="Light the lantern",
            system_prompt="Choose an action", recall=[], working=[], conversation=[], budget=1000,
        )
        observation = json.loads(prompt.split("):\n", 1)[1])
        self.assertIn("local_map", observation)
        self.assertTrue(any(e["kind"] == "LANTERN" for e in observation["visible_entities"]))
        self.assertLess(len(observation["community"]), 16)
        self.assertLessEqual(manifest["tokens_estimated"], 1000)

    def test_assessment_is_private_directional_and_evidenced(self):
        def trust(aid, peer):
            state = self.engine.world_state(aid)
            self_view = next(a for a in state["agents"] if a["agent_id"] == aid)
            return next(
                r["trust"] for r in self_view["relationships"] if r["agent_id"] == peer
            )

        before, reverse = trust("rhea", "mara"), trust("mara", "rhea")
        event = self.act("rhea", "ASSESS_TIE", target_id=" mara ", stance="doubt")
        self.assertEqual("mara", event["payload"]["action"]["target_id"])
        self.assertAlmostEqual(before - 0.05, trust("rhea", "mara"))
        self.assertEqual(reverse, trust("mara", "rhea"))
        self.assertNotIn(event["event_id"], str(self.engine.events_after("mara")))
        self.assertNotIn(event["event_id"], str(self.engine.world_state("mara")))
        self.assertIn(
            event["event_id"],
            self.engine._db.execute(
                "SELECT evidence_json FROM relationships WHERE owner_id='rhea' AND target_id='mara'"
            ).fetchone()[0],
        )
        for target in ("rhea", "keeper", "sealed_note"):
            with self.assertRaises(ActionRejected):
                self.act("rhea", "ASSESS_TIE", target_id=target, stance="support")

    def test_fixture_lifecycle_affects_projection_supplies_and_outbox(self):
        # Some supported Python builds link a SQLite without JSON1.
        self.engine._db.create_function("json_extract", -1, None)
        self.act(
            "rhea",
            "WRITE_SIGN",
            name="Meeting point",
            text="Meet here at dusk",
            x=2,
            y=3,
        )
        self.act("rhea", "CRAFT_LANTERN", name="Festival light", x=3, y=2)
        state = self.engine.world_state("mara")
        sign, lamp = (
            next(e for e in state["entities"] if e["kind"] == k)
            for k in ("SIGN", "LANTERN")
        )
        self.assertEqual(
            {"kits_available": 6, "lit_lanterns": 0}, state["place"]["effects"]
        )
        self.act(
            "rhea", "REVISE_SIGN", target_id=sign["entity_id"], text="Gather at sunrise"
        )
        self.act("rhea", "SET_LANTERN", target_id=lamp["entity_id"], lit=True)
        self.engine.close()
        self.engine = WorldEngine(self.path)
        state = self.engine.world_state("mara")
        self.assertIn("Gather at sunrise", state["ascii"])
        self.assertIn("state=lit", state["ascii"])
        self.assertEqual(1, state["place"]["effects"]["lit_lanterns"])
        with self.assertRaises(ActionRejected):
            self.act("mara", "SET_LANTERN", target_id=lamp["entity_id"], lit=False)
        for _ in range(4):
            self.act("mara", "MOVE", direction="WEST")
        self.act("mara", "SET_LANTERN", target_id=lamp["entity_id"], lit=False)
        with self.assertRaises(ActionRejected):
            self.act("mara", "DISMANTLE", target_id=lamp["entity_id"])
        event = self.act("rhea", "DISMANTLE", target_id=lamp["entity_id"])
        final = self.engine.world_state()
        self.assertEqual(
            {"kits_available": 7, "lit_lanterns": 0}, final["place"]["effects"]
        )
        self.assertNotIn(lamp["entity_id"], final["ascii"])
        self.assertTrue(
            self.engine._db.execute(
                "SELECT 1 FROM outbox WHERE event_id=?", (event["event_id"],)
            ).fetchone()
        )

    def test_rejections_and_replays_do_not_change_world_or_stock(self):
        command = dict(
            actor_id="rhea",
            action=dict(type="CRAFT_LANTERN", name="First", x=2, y=3),
            expected_version=0,
            idempotency_key="first-lantern",
        )
        event = self.engine.apply_action(**command)
        self.assertEqual(event, self.engine.apply_action(**command))
        with self.assertRaises(StaleWorld):
            self.engine.apply_action(**{**command, "idempotency_key": "stale"})
        for fields in (
            {"name": "near", "x": 2, "y": 3},
            {"name": "far", "x": 10, "y": 2},
            {"name": "bad\n[ENTITIES]", "x": 2, "y": 1},
            {"name": "bad", "x": True, "y": 1},
        ):
            with self.assertRaises(ActionRejected):
                self.act("rhea", "CRAFT_LANTERN", **fields)
        with self.assertRaises(ActionRejected):
            self.act("keeper", "POST_NOTICE", category="notice", text="Operator edict")
        with self.assertRaises(ActionRejected):
            self.act("rhea", "FORM_GROUP", name="No phantom founder", role="")
        with self.assertRaises(ActionRejected):
            self.act(
                "rhea",
                "FORM_GROUP",
                name="No forced members",
                role="maker",
                members=["mara"],
            )
        state = self.engine.world_state()
        self.assertEqual(
            (1, 7, []),
            (
                state["world"]["version"],
                state["place"]["effects"]["kits_available"],
                self.groups(),
            ),
        )

    @unittest.skipUnless(
        os.environ.get("NIGHT_COUNTRY_LIVE_SOCIETY") == "1"
        and os.environ.get("GLM_API_KEY"),
        "opt in to five real GLM turns",
    )
    def test_live_glm_festival(self):
        events, state = festival_session(
            self.path.with_name("festival.sqlite3"), GLMClient()
        )
        self.assertEqual(5, len(events))
        self.assertEqual("agreed", state["society"]["groups"][0]["plans"][0]["status"])
        sign = next(e for e in state["entities"] if e["kind"] == "SIGN")
        self.assertEqual("nido", sign["state"]["builder"])
        self.assertIn(sign["description"], state["ascii"])
