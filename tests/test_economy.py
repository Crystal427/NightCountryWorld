import json
import os
import sqlite3
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from examples.novel_world.seed import create_database
from nightcountry_core.context import compile_context
from nightcountry_core.engine import ActionRejected, StaleWorld, WorldEngine
from nightcountry_core.glm import GLMClient
from nightcountry_core.runtime import AgentRuntime
from nightcountry_core.scheduler import SQLiteScheduler


class EconomyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "world.sqlite3"
        self.engine = WorldEngine(self.path)
        self.addCleanup(lambda: self.engine.close())
        self.engine.seed_demo()

    def act(self, kind, actor="rhea", key=None, version=None, **fields):
        return self.engine.apply_action(actor_id=actor, action={"type": kind, **fields},
                                        expected_version=version, idempotency_key=key or uuid4().hex)

    def sheet(self, aid="rhea"):
        state = self.engine.world_state(aid)
        return next(a["rpg"] for a in state["agents"] if a["agent_id"] == aid)

    def balance(self, aid="rhea"):
        return self.sheet(aid)["wallet"]["balance"]

    def version(self):
        return self.engine.world_state()["world"]["version"]

    def assertReconciled(self):
        db = self.engine._db
        ledger = Counter()
        for debit, credit, amount in db.execute("SELECT debit,credit,amount FROM currency_ledger"):
            if debit:
                ledger[debit] -= amount
            ledger[credit] += amount
        for account, balance in db.execute("SELECT account,balance FROM wallets"):
            self.assertGreaterEqual(balance, 0)
            self.assertEqual(ledger.pop(account, 0), balance, account)
        self.assertFalse(ledger)

    def test_payment_constraints_replay_and_immutable_ledger(self):
        for amount in (True, 1.5, "3", 0, -2, 25, 10**25):
            with self.subTest(amount=amount), self.assertRaises(ActionRejected):
                self.act("PAY", target_id="mara", amount=amount)
        for target in ("rhea", "keeper", "tin_mug", "missing"):
            with self.assertRaises(ActionRejected):
                self.act("PAY", target_id=target, amount=1)
        with self.assertRaises(ActionRejected):
            self.act("PAY", actor="keeper", target_id="rhea", amount=1)
        self.assertEqual(0, self.version())
        args = dict(key="rent", version=0, target_id="mara", amount=7)
        event = self.act("PAY", **args)
        self.assertEqual(event, self.act("PAY", **args))
        with self.assertRaises(StaleWorld):
            self.act("PAY", **{**args, "key": "old"})
        with self.assertRaises(ActionRejected):
            self.act("PAY", **{**args, "amount": 6})
        self.assertEqual((17, 31), (self.balance(), self.balance("mara")))
        for sql in ("UPDATE currency_ledger SET amount=1", "DELETE FROM currency_ledger",
                    "INSERT OR REPLACE INTO currency_ledger SELECT * FROM currency_ledger LIMIT 1",
                    "UPDATE wallets SET balance=-1"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.engine._db.execute(sql)
        self.assertReconciled()

    def test_independent_connections_cannot_double_spend(self):
        other = WorldEngine(self.path)
        self.addCleanup(other.close)
        gate = Barrier(2)

        def pay(engine):
            gate.wait()
            try:
                engine.apply_action(actor_id="rhea", action={"type": "PAY", "target_id": "mara", "amount": 20},
                                    expected_version=None, idempotency_key=uuid4().hex)
            except ActionRejected:
                return False
            return True

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual([False, True], sorted(pool.map(pay, (self.engine, other))))
        self.assertEqual((4, 44, 1), (self.balance(), self.balance("mara"), self.version()))
        self.assertReconciled()

    def test_shop_prices_stock_capacity_and_event_atomicity(self):
        state = self.engine.world_state()
        stock = state["economy"]["stock"][0]
        item, price = stock["item_id"], stock["unit_price"]
        with self.assertRaises(ActionRejected):
            self.act("TAKE", item_id=item)
        for fields in ({"quantity": 9}, {"quantity": 1, "price": 0}):
            with self.assertRaises(ActionRejected):
                self.act("BUY", item_id=item, **fields)
        self.engine._db.execute("UPDATE containers SET max_distinct_stacks=0 WHERE container_id='inventory:rhea'")
        with self.assertRaises(ActionRejected):
            self.act("BUY", item_id=item, quantity=1)
        self.engine._db.execute("UPDATE containers SET max_distinct_stacks=24 WHERE container_id='inventory:rhea'")
        # A late outbox failure must roll back stock, event, money and version together.
        self.engine._db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON outbox BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.act("BUY", item_id=item, quantity=1)
        self.engine._db.execute("DROP TRIGGER fail_outbox")
        self.assertEqual((0, 24, []), (self.version(), self.balance(), self.engine.world_state()["inventory"]))
        self.assertEqual(state["economy"], self.engine.world_state()["economy"])
        self.act("BUY", item_id=item, quantity=2)
        inventory = self.engine.world_state()["inventory"][0]
        self.assertEqual((2, price, 24 - 2 * price), (inventory["quantity"], inventory["unit_value"], self.balance()))
        self.act("SELL", item_id=inventory["entity_id"], quantity=1)
        after = self.engine.world_state()
        self.assertEqual(1, after["inventory"][0]["quantity"])
        self.assertEqual(24 - 2 * price + price // 2, self.balance())
        self.assertEqual(stock["quantity"] - 1,
                         sum(i["quantity"] for i in after["economy"]["stock"] if i["name"] == stock["name"]))
        self.assertReconciled()

    def test_trade_needs_both_parties_unchanged_goods_and_funds(self):
        self.act("BUY", item_id="wares-cloth", quantity=2)
        item = self.engine.world_state()["inventory"][0]["entity_id"]
        def offer(price):
            self.act("OFFER_TRADE", target_id="mara", item_id=item, amount=price, quantity=1)
            return self.engine.world_state("mara")["economy"]["offers"][0]["offer_id"]
        expensive = offer(30)
        with self.assertRaises(ActionRejected):
            self.act("ACCEPT_TRADE", actor="mara", offer_id=expensive)
        self.act("CANCEL_TRADE", offer_id=expensive)
        first = offer(5)
        with self.assertRaises(ActionRejected):
            self.act("ACCEPT_TRADE", offer_id=first)
        self.act("USE", item_id=item)
        with self.assertRaises(ActionRejected):
            self.act("ACCEPT_TRADE", actor="mara", offer_id=first)
        oid = offer(5)
        self.act("ACCEPT_TRADE", actor="mara", offer_id=oid)
        with self.assertRaises(ActionRejected):
            self.act("ACCEPT_TRADE", actor="mara", offer_id=oid)
        self.assertEqual((1, 19), (self.engine.world_state("mara")["inventory"][0]["quantity"], self.balance("mara")))
        self.assertReconciled()

    def test_locality_and_private_character_state_in_both_worlds(self):
        other = self.path.with_name("town.sqlite3")
        create_database(other)
        self.engine.close()
        self.engine = WorldEngine(other)
        self.assertEqual(7, len(self.engine.active_participants()))
        for aid in self.engine.active_participants():
            state = self.engine.world_state(aid)
            self.assertEqual(24, self.balance(aid))
            self.assertTrue(self.sheet(aid)["quests"])
            self.assertIn("[MY CHARACTER]", state["ascii"])
            for a in state["agents"]:
                if a["agent_id"] != aid:
                    self.assertNotIn("rpg", a)
        for kind, fields in (("PAY", {"target_id": "monti", "amount": 1}),
                             ("BUY", {"item_id": "wares-cloth", "quantity": 1})):
            with self.assertRaises(ActionRejected):
                self.act(kind, actor="nido", **fields)
        self.assertEqual(9, self.sheet("fanga")["attributes"]["craft"])
        self.assertGreater(self.sheet("charlotte")["attributes"]["endurance"], self.sheet("nido")["attributes"]["endurance"])
        self.act("PAY", actor="keisuke", target_id="nido", amount=3)
        self.assertNotIn("Payment", str(self.engine.world_state("fanga")["economy"]["ledger"]))
        self.assertReconciled()

    def test_workshop_lantern_counts_at_destination_not_spawn(self):
        town = self.path.with_name("lanternflower.sqlite3")
        create_database(town)
        self.engine.close()
        self.engine = WorldEngine(town)
        quest = self.sheet("fanga")["quests"][0]
        self.assertEqual("workshop", quest["place_id"])
        self.act("CRAFT_LANTERN", actor="fanga", x=8, y=1, name="Chapel lantern")
        self.assertEqual(0, self.sheet("fanga")["quests"][0]["earned"])
        for steps, portal in (("S" * 6, "chapel_to_square"), ("SSSWWWW", "square_to_workshop")):
            for step in steps:
                self.act("MOVE", actor="fanga", direction={"S": "SOUTH", "W": "WEST"}[step])
            self.act("TRAVERSE", actor="fanga", portal_id=portal)
        self.act("CRAFT_LANTERN", actor="fanga", x=2, y=3, name="Workshop lantern")
        self.act("UPDATE_COMMISSION", actor="fanga", quest_id=quest["quest_id"])
        self.act("CLAIM_COMMISSION", actor="fanga", quest_id=quest["quest_id"])
        self.assertEqual(("completed", 29), (self.sheet("fanga")["quests"][0]["status"], self.balance("fanga")))

    def test_escrow_progress_claim_refund_and_restart(self):
        fields = dict(title="Light the station", objective="CRAFT_LANTERN", goal=1, reward=9)
        for invalid in ({"reward": 25}, {"goal": True}, {"objective": "PAY"}, {"xp_reward": 100000}):
            with self.assertRaises(ActionRejected):
                self.act("POST_COMMISSION", **{**fields, **invalid})
        self.act("POST_COMMISSION", **fields)
        qid = self.engine.world_state("mara")["economy"]["commissions"][0]["quest_id"]
        self.assertEqual(15, self.balance())
        with self.assertRaises(ActionRejected):
            self.act("ACCEPT_COMMISSION", quest_id=qid)
        # Work before acceptance, work by the issuer, and failed work do not count.
        self.act("CRAFT_LANTERN", actor="mara", x=8, y=3, name="Before")
        def mara(kind, **args):
            return self.act(kind, actor="mara", quest_id=qid, **args)
        mara("ACCEPT_COMMISSION")
        self.act("CRAFT_LANTERN", x=2, y=3, name="Issuer")
        for kind in ("UPDATE_COMMISSION", "CLAIM_COMMISSION"):
            with self.assertRaises(ActionRejected):
                mara(kind)
        with self.assertRaises(ActionRejected):
            self.act("ABANDON_COMMISSION", quest_id=qid)
        self.act("CRAFT_LANTERN", actor="mara", x=7, y=2, name="Station light")
        lamp = next(e for e in self.engine.world_state()["entities"] if e["name"] == "Station light")
        self.assertEqual(self.sheet("mara")["attributes"]["craft"], lamp["state"]["quality"])
        with self.assertRaises(ActionRejected):
            mara("UPDATE_COMMISSION", progress=10)
        mara("UPDATE_COMMISSION")
        self.engine.close()
        self.engine = WorldEngine(self.path)
        with self.assertRaises(ActionRejected):
            mara("UPDATE_COMMISSION")
        claimed = mara("CLAIM_COMMISSION", key="claim-once")
        self.assertEqual(claimed, mara("CLAIM_COMMISSION", key="claim-once"))
        with self.assertRaises(ActionRejected):
            mara("CLAIM_COMMISSION")
        self.assertEqual((33, 10), (self.balance("mara"), self.sheet("mara")["attributes"]["xp"]))
        completed = next(q for q in self.sheet("mara")["quests"] if q["quest_id"] == qid)
        self.assertEqual(("completed", 1, 1), (completed["status"], completed["progress"], completed["goal"]))
        self.act("POST_COMMISSION", **fields)
        qid = self.engine.world_state("mara")["economy"]["commissions"][0]["quest_id"]
        mara("ACCEPT_COMMISSION")
        mara("ABANDON_COMMISSION")
        self.assertEqual(15, self.balance())
        self.assertIn("failed", [q["status"] for q in self.sheet("mara")["quests"]])
        self.assertReconciled()

    def test_attributes_influence_work_perception_social_and_level(self):
        with self.assertRaises(ActionRejected):
            self.act("EXAMINE", actor="mara", target_id="supply_chest")
        self.act("MOVE", direction="EAST")
        self.act("EXAMINE", target_id="supply_chest")
        self.engine._db.execute("""UPDATE agents SET body_json=? WHERE agent_id='mara'""",
                                (json.dumps(dict(social=50, energy=100, hydration=100, hygiene=100, satiety=100)),))
        self.act("SPEAK", actor="mara", text="Welcome")
        self.act("MOVE", actor="mara", direction="EAST")
        body = next(a["body"] for a in self.engine.world_state("mara")["agents"] if a["agent_id"] == "mara")
        self.assertEqual((53, 99.25), (body["social"], body["energy"]))
        initial = self.sheet()["attributes"]
        for _ in range(10):
            self.act("WORK_SHIFT")
        wage = 2 + (initial["endurance"] + initial["luck"]) // 4
        self.assertEqual(24 + 10 * wage, self.balance())
        self.assertEqual((2, 20, initial["craft"] + 1),
                         tuple(self.sheet()["attributes"][k] for k in ("level", "xp", "craft")))
        self.assertReconciled()

    def test_backfill_of_pre_economy_save_is_additive_and_idempotent(self):
        old = self.path.with_name("legacy.sqlite3")
        with patch.object(WorldEngine, "_seed_resident"):
            legacy = WorldEngine(old)
            legacy.seed_demo()
            event = legacy.apply_action(actor_id="rhea", action={"type": "MOVE", "direction": "EAST"},
                                        expected_version=0, idempotency_key="pre-upgrade")
            legacy._db.execute("DROP TRIGGER retire_stale_offers")
            for table in ("commissions", "resident_attributes", "trade_offers", "currency_ledger", "wallets"):
                legacy._db.execute("DROP TABLE " + table)
            legacy.close()
        self.engine.close()
        self.engine = WorldEngine(old)
        self.assertEqual((1, 24), (self.version(), self.balance()))
        self.assertEqual(event, self.engine.event_for_command("pre-upgrade"))
        self.act("PAY", amount=2, target_id="mara")
        before = self.engine.world_state()
        self.engine.close()
        self.engine = WorldEngine(old)
        self.engine.seed_demo()
        after = self.engine.world_state()
        for k in ("world", "agents", "entities", "economy", "events"):
            self.assertEqual(before[k], after[k])
        self.assertEqual(22, self.balance())
        self.assertReconciled()

    def test_large_journal_does_not_displace_map_or_wallet(self):
        state = self.engine.world_state()
        sheet = next(a["rpg"] for a in state["agents"] if a["agent_id"] == "rhea")
        sheet["quests"] *= 120
        state["ascii"] += "x" * 7000
        prompt, manifest = compile_context(state=state, agent_id="rhea", request="What is my task?",
                                           system_prompt="Choose", recall=[], working=[], conversation=[], budget=1400)
        obs = json.loads(prompt.split("):\n", 1)[1])
        self.assertIn("local_map", obs)
        self.assertEqual(24, obs["self"]["rpg"]["wallet"]["balance"])
        self.assertTrue(obs["quests"])
        self.assertLessEqual(manifest["tokens_estimated"], 1400)

    @unittest.skipUnless(os.environ.get("NIGHT_COUNTRY_LIVE_RPG") == "1" and os.environ.get("GLM_API_KEY"),
                         "opt in to a real GLM purchase")
    def test_live_glm_purchase(self):
        scheduler = SQLiteScheduler(self.path)
        self.addCleanup(scheduler.close)
        result = AgentRuntime(self.engine, GLMClient(), scheduler).run_turn(
            agent_id="rhea", user_input="Buy one travel ration from the local market using BUY. Use its observed item ID.")
        self.assertTrue(result["accepted"], result["outcome"])
        self.assertEqual("BUY", result["action_event"]["kind"])
        self.assertEqual("Travel ration", result["state"]["inventory"][0]["name"])
        self.assertReconciled()
