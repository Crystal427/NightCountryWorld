"""Resident progression and funded commissions. A model can report work, not invent it."""

from .community import check_fields, local_id, short_text
from .economy import CURRENCY, MARKET, positive, purse
from .errors import ActionRejected


STATS = ("craft", "charisma", "perception", "endurance", "luck")
PROFILES = {
    "rhea": (3, 5, 8, 4, 5), "mara": (6, 7, 4, 6, 3),
    "keisuke": (7, 5, 4, 6, 4), "nido": (7, 4, 8, 3, 4),
    "charlotte": (3, 5, 6, 8, 5), "fanga": (9, 5, 6, 4, 3),
    "pola": (6, 8, 4, 6, 3), "jill": (4, 6, 7, 4, 5), "monti": (5, 7, 5, 6, 4),
}
OBJECTIVES = ("EXAMINE", "CRAFT_LANTERN", "WRITE_SIGN", "WORK_SHIFT", "POST_NOTICE")
STARTERS = {
    "mara": ("station", "Post the station bulletin", "POST_NOTICE"),
    "nido": ("chapel", "Mark the festival route", "WRITE_SIGN"),
    "fanga": ("workshop", "Build a workshop lantern", "CRAFT_LANTERN"),
    "monti": ("lakeside", "Share a lakeside story", "POST_NOTICE"),
}
QUEST_FIELDS = {
    "POST_COMMISSION": "title objective goal reward",
    "ACCEPT_COMMISSION": "quest_id",
    "UPDATE_COMMISSION": "quest_id",
    "CLAIM_COMMISSION": "quest_id",
    "ABANDON_COMMISSION": "quest_id",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS resident_attributes(
    agent_id TEXT PRIMARY KEY, craft INTEGER NOT NULL, charisma INTEGER NOT NULL,
    perception INTEGER NOT NULL, endurance INTEGER NOT NULL, luck INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0 CHECK(xp>=0));
CREATE TABLE IF NOT EXISTS commissions(
    quest_id INTEGER PRIMARY KEY, place_id TEXT NOT NULL, issuer TEXT NOT NULL REFERENCES wallets,
    assignee TEXT REFERENCES resident_attributes, title TEXT NOT NULL, objective TEXT NOT NULL,
    goal INTEGER NOT NULL CHECK(goal BETWEEN 1 AND 20),
    earned INTEGER NOT NULL DEFAULT 0 CHECK(earned BETWEEN 0 AND goal),
    progress INTEGER NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND earned),
    reward INTEGER NOT NULL CHECK(reward>0), xp_reward INTEGER NOT NULL CHECK(xp_reward>0),
    status TEXT NOT NULL CHECK(status IN ('open','active','completed','failed')));
CREATE INDEX IF NOT EXISTS quest_journal ON commissions(assignee,status,quest_id);
CREATE INDEX IF NOT EXISTS commission_board ON commissions(place_id,status,quest_id);
CREATE INDEX IF NOT EXISTS commission_issuer ON commissions(issuer,quest_id);
"""


def escrow(qid):
    return f"escrow:{qid}"


class QuestRules:
    def _seed_resident(self, aid):
        actor = self._entity_row("night-country", aid)
        self._seed_market(actor["world_id"])
        if not self._open_wallet(purse(aid), 24):
            return
        self._db.execute(
            "INSERT INTO resident_attributes(agent_id,craft,charisma,perception,endurance,luck) VALUES(?,?,?,?,?,?)",
            (aid, *PROFILES.get(aid, (4, 4, 4, 4, 4))),
        )
        # Starter grants are issued only once, including on upgrade from an old save.
        place = actor["place_id"] or self._market_place(actor["world_id"])
        title, objective = "First impressions", "EXAMINE"
        starter = STARTERS.get(aid)
        if starter and self._db.execute("SELECT 1 FROM places WHERE world_id=? AND place_id=?",
                                        (actor["world_id"], starter[0])).fetchone():
            place, title, objective = starter
        qid = self._db.execute(
            """INSERT INTO commissions(place_id,issuer,assignee,title,objective,goal,reward,xp_reward,status)
               VALUES(?,?,?,?,?,1,5,8,'active')""",
            (place, MARKET, aid, title, objective),
        ).lastrowid
        self._open_wallet(escrow(qid), 5)

    def _gain_xp(self, aid, amount):
        self._db.execute("UPDATE resident_attributes SET xp=xp+? WHERE agent_id=?", (amount, aid))

    def _attributes(self, aid):
        row = self._db.execute("SELECT * FROM resident_attributes WHERE agent_id=?", (aid,)).fetchone()
        if not row:
            return {}
        level = 1 + row["xp"] // 20
        return {**{k: min(10, row[k] + level - 1) for k in STATS}, "xp": row["xp"], "level": level}

    def _character_sheet(self, aid):
        attributes = self._attributes(aid)
        if not attributes:
            return None
        balance = self._db.execute("SELECT balance FROM wallets WHERE account=?", (purse(aid),)).fetchone()[0]
        quests = [dict(r) for r in self._db.execute(
            """SELECT * FROM commissions WHERE assignee=? OR issuer=?
               ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'open' THEN 1 ELSE 2 END,quest_id DESC""",
            (aid, purse(aid)))]
        return {"attributes": attributes, "wallet": {"balance": balance, "currency": CURRENCY},
                "quests": quests}

    def _record_work(self, actor, kind):
        if kind in OBJECTIVES:
            self._db.execute(
                """UPDATE commissions SET earned=earned+1 WHERE status='active' AND earned<goal
                   AND assignee=? AND place_id=? AND objective=?""",
                (actor["entity_id"], actor["place_id"], kind),
            )

    def _quest_action(self, action, actor):
        kind = action["type"]
        check_fields(action, QUEST_FIELDS[kind])
        aid, place = actor["entity_id"], actor["place_id"]
        if kind == "POST_COMMISSION":
            title = short_text(action, "title", 72)
            goal, reward = positive(action["goal"], 20), positive(action["reward"])
            objective = short_text(action, "objective", 40).upper()
            if objective not in OBJECTIVES:
                raise ActionRejected("choose a supported objective: " + ", ".join(OBJECTIVES))
            if objective == "WORK_SHIFT" and place != self._market_place(actor["world_id"]):
                raise ActionRejected("market shifts can only be commissioned at the market")
            qid = self._db.execute(
                """INSERT INTO commissions(place_id,issuer,title,objective,goal,reward,xp_reward,status)
                   VALUES(?,?,?,?,?,?,?,'open')""",
                (place, purse(aid), title, objective, goal, reward, goal * 4),
            ).lastrowid
            self._open_wallet(escrow(qid), 0)
            self._transfer(purse(aid), escrow(qid), reward, "Commission escrow")
            return f"{aid} posted commission #{qid}: {title}.", "LOCAL"
        qid = local_id(action, "quest_id")
        q = self._db.execute("SELECT * FROM commissions WHERE quest_id=? AND place_id=?", (qid, place)).fetchone()
        if not q:
            raise ActionRejected("choose a commission in this place")
        mine = q["assignee"] == aid and q["status"] == "active"
        if kind == "ACCEPT_COMMISSION":
            if q["status"] != "open" or q["issuer"] == purse(aid):
                raise ActionRejected("choose another resident's open commission")
            self._db.execute("UPDATE commissions SET assignee=?,status='active' WHERE quest_id=?", (aid, qid))
        elif kind == "ABANDON_COMMISSION":
            if not mine and not (q["status"] == "open" and q["issuer"] == purse(aid)):
                raise ActionRejected("only the assignee, or issuer before acceptance, may withdraw")
            self._transfer(escrow(qid), q["issuer"], q["reward"], "Commission refund")
            self._db.execute("UPDATE commissions SET status='failed' WHERE quest_id=?", (qid,))
        elif not mine:
            raise ActionRejected("this is not your active commission")
        elif kind == "UPDATE_COMMISSION":
            if q["earned"] == q["progress"]:
                raise ActionRejected("no new verified work to report")
            self._db.execute("UPDATE commissions SET progress=earned WHERE quest_id=?", (qid,))
        elif kind == "CLAIM_COMMISSION":
            if q["progress"] != q["goal"]:
                raise ActionRejected("finish and report the required work first")
            self._transfer(escrow(qid), purse(aid), q["reward"], "Commission payout")
            self._gain_xp(aid, q["xp_reward"])
            self._db.execute("UPDATE commissions SET status='completed' WHERE quest_id=?", (qid,))
        verb = {"ACCEPT_COMMISSION": "accepted", "ABANDON_COMMISSION": "withdrew from",
                "UPDATE_COMMISSION": "reported progress on", "CLAIM_COMMISSION": "completed"}[kind]
        return f"{aid} {verb} commission #{qid}: {q['title']}.", "OWNER_ONLY"
