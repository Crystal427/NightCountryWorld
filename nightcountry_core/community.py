"""Place-local civic rules. Mutations run only inside WorldEngine.apply_action."""

import json
import unicodedata

from .errors import ActionRejected


SCHEMA = """
CREATE TABLE IF NOT EXISTS civic_groups (
    group_id INTEGER PRIMARY KEY AUTOINCREMENT, world_id TEXT NOT NULL,
    place_id TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
    UNIQUE(world_id, place_id, name),
    FOREIGN KEY(world_id, place_id) REFERENCES places(world_id, place_id)
);
CREATE TABLE IF NOT EXISTS civic_members (
    group_id INTEGER NOT NULL REFERENCES civic_groups ON DELETE CASCADE,
    agent_id TEXT NOT NULL, role TEXT NOT NULL, PRIMARY KEY(group_id, agent_id)
);
CREATE TABLE IF NOT EXISTS civic_plans (
    plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES civic_groups ON DELETE CASCADE,
    goal TEXT NOT NULL, proposer TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS plans_by_group ON civic_plans(group_id, plan_id);
CREATE TABLE IF NOT EXISTS civic_pledges (
    plan_id INTEGER NOT NULL REFERENCES civic_plans ON DELETE CASCADE,
    agent_id TEXT NOT NULL, role TEXT NOT NULL, PRIMARY KEY(plan_id, agent_id)
);
CREATE TABLE IF NOT EXISTS civic_notices (
    notice_id INTEGER PRIMARY KEY AUTOINCREMENT, world_id TEXT NOT NULL,
    place_id TEXT NOT NULL, author TEXT NOT NULL, category TEXT NOT NULL,
    text TEXT NOT NULL, reply_to INTEGER REFERENCES civic_notices,
    FOREIGN KEY(world_id, place_id) REFERENCES places(world_id, place_id)
);
CREATE INDEX IF NOT EXISTS notices_by_place ON civic_notices(world_id, place_id, notice_id);
"""

# The same vocabulary is advertised to the model and enforced by the kernel.
SOCIAL_FIELDS = {
    "FORM_GROUP": "name role",
    "JOIN_GROUP": "group_id role",
    "LEAVE_GROUP": "group_id",
    "PROPOSE_PLAN": "group_id goal role",
    "AGREE_PLAN": "plan_id role",
    "POST_NOTICE": "category text",
    "REPLY_NOTICE": "notice_id text",
    "ASSESS_TIE": "target_id stance",
}


def check_fields(action, fields):
    if set(action) != {"type", *fields.split()}:
        raise ActionRejected(f"{action['type']} requires exactly: {fields}")


def short_text(action, field, limit):
    value = action[field]
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(not c.isprintable() or unicodedata.category(c) == "Cf" for c in value)
        or "|" in value
    ):
        raise ActionRejected(
            f"{field} must be one printable line of 1–{limit} characters, without |"
        )
    return value.strip()


def local_id(action, key):
    value = action[key]
    if type(value) is not int or not 0 < value < 2**63:
        raise ActionRejected(f"{key} must be an observed positive integer")
    return value


class CommunityRules:
    def _society_view(self, world, place):
        db = self._db
        groups = []
        for row in db.execute(
            "SELECT group_id,name FROM civic_groups WHERE world_id=? AND place_id=? ORDER BY group_id",
            (world, place),
        ):
            group = dict(row)
            gid = row["group_id"]
            group["members"] = [
                dict(m)
                for m in db.execute(
                    "SELECT agent_id,role FROM civic_members WHERE group_id=? ORDER BY agent_id",
                    (gid,),
                )
            ]
            plans = []
            for plan in db.execute(
                "SELECT plan_id,goal,proposer FROM civic_plans WHERE group_id=? ORDER BY plan_id DESC LIMIT 8",
                (gid,),
            ):
                pledges = [
                    dict(p)
                    for p in db.execute(
                        "SELECT agent_id,role FROM civic_pledges WHERE plan_id=? ORDER BY agent_id",
                        (plan["plan_id"],),
                    )
                ]
                plans.append(
                    {
                        **plan,
                        "pledges": pledges,
                        "status": "agreed" if len(pledges) >= 2 else "proposed",
                    }
                )
            groups.append({**group, "plans": plans})
        notices = [
            dict(n)
            for n in db.execute(
                """SELECT notice_id,author,category,text,reply_to FROM civic_notices
               WHERE world_id=? AND place_id=? ORDER BY notice_id DESC LIMIT 16""",
                (world, place),
            )
        ]
        return {"groups": groups, "notices": notices}

    def _community_action(self, action, actor):
        kind = action["type"]
        check_fields(action, SOCIAL_FIELDS[kind])
        place, world, aid, who = (
            actor[k] for k in ("place_id", "world_id", "entity_id", "name")
        )
        db = self._db
        if kind == "ASSESS_TIE":
            peer = self._target_entity(
                world, short_text(action, "target_id", 120), "PARTICIPANT"
            )
            if (
                peer["entity_id"] == aid
                or peer["kind"] != "AGENT"
                or peer["place_id"] != place
            ):
                raise ActionRejected("choose another visible agent here")
            if action["stance"] not in ("support", "doubt"):
                raise ActionRejected("stance must be support or doubt")
            action["target_id"] = peer["entity_id"]
            return (
                f"{who} recorded {action['stance']} toward {peer['name']}.",
                "OWNER_ONLY",
            )

        if kind in ("POST_NOTICE", "REPLY_NOTICE"):
            body = short_text(action, "text", 240)
            parent = None
            if kind == "POST_NOTICE":
                category = action["category"]
                if category not in ("notice", "rumor"):
                    raise ActionRejected("category must be notice or rumor")
            else:
                parent = local_id(action, "notice_id")
                previous = db.execute(
                    "SELECT category FROM civic_notices WHERE notice_id=? AND world_id=? AND place_id=?",
                    (parent, world, place),
                ).fetchone()
                if not previous:
                    raise ActionRejected("no such notice on this place's board")
                category = previous["category"]
            db.execute(
                """INSERT INTO civic_notices(world_id,place_id,author,category,text,reply_to)
                   VALUES (?,?,?,?,?,?)""",
                (world, place, aid, category, body, parent),
            )
            return f"{who} posted a {category}: {body}", "LOCAL"

        if kind == "FORM_GROUP":
            name = short_text(action, "name", 48)
            if (
                db.execute(
                    "SELECT COUNT(*) FROM civic_groups WHERE world_id=? AND place_id=?",
                    (world, place),
                ).fetchone()[0]
                >= 8
            ):
                raise ActionRejected("this place already hosts eight groups")
            if db.execute(
                "SELECT 1 FROM civic_groups WHERE world_id=? AND place_id=? AND name=?",
                (world, place, name),
            ).fetchone():
                raise ActionRejected("a group here already uses that name")
            gid = db.execute(
                "INSERT INTO civic_groups(world_id,place_id,name) VALUES (?,?,?)",
                (world, place, name),
            ).lastrowid
        else:
            if kind == "AGREE_PLAN":
                pid = local_id(action, "plan_id")
                plan = db.execute(
                    "SELECT group_id FROM civic_plans WHERE plan_id=?", (pid,)
                ).fetchone()
                gid = plan["group_id"] if plan else None
            else:
                gid = local_id(action, "group_id")
            group = db.execute(
                "SELECT name FROM civic_groups WHERE group_id=? AND world_id=? AND place_id=?",
                (gid, world, place),
            ).fetchone()
            if not group:
                raise ActionRejected("no such group or plan at this place")
            name = group["name"]
        member = db.execute(
            "SELECT 1 FROM civic_members WHERE group_id=? AND agent_id=?", (gid, aid)
        ).fetchone()
        if kind in ("FORM_GROUP", "JOIN_GROUP"):
            if member:
                raise ActionRejected("already a member")
            role = short_text(action, "role", 48)
            db.execute("INSERT INTO civic_members VALUES (?,?,?)", (gid, aid, role))
            verb = "formed" if kind == "FORM_GROUP" else "joined"
            return f"{who} {verb} {name} as {role}.", "LOCAL"
        if not member:
            raise ActionRejected("join the group before acting on its plans")
        if kind == "LEAVE_GROUP":
            db.execute(
                "DELETE FROM civic_members WHERE group_id=? AND agent_id=?", (gid, aid)
            )
            db.execute(
                "DELETE FROM civic_pledges WHERE agent_id=? AND plan_id IN (SELECT plan_id FROM civic_plans WHERE group_id=?)",
                (aid, gid),
            )
            db.execute(
                "DELETE FROM civic_groups WHERE group_id=? AND NOT EXISTS (SELECT 1 FROM civic_members WHERE group_id=?)",
                (gid, gid),
            )
            return f"{who} left {name}.", "LOCAL"
        role = short_text(action, "role", 48)
        if kind == "PROPOSE_PLAN":
            goal = short_text(action, "goal", 160)
            pid = db.execute(
                "INSERT INTO civic_plans(group_id,goal,proposer) VALUES (?,?,?)",
                (gid, goal, aid),
            ).lastrowid
            summary = f"{who} proposed to {name}: {goal}"
        else:
            if db.execute(
                "SELECT 1 FROM civic_pledges WHERE plan_id=? AND agent_id=?", (pid, aid)
            ).fetchone():
                raise ActionRejected("each member can pledge only once per plan")
            summary = f"{who} agreed to plan #{pid} as {role}."
        db.execute("INSERT INTO civic_pledges VALUES (?,?,?)", (pid, aid, role))
        return summary, "LOCAL"

    def _record_assessment(self, event):
        action = event["payload"]["action"]
        delta = 0.05 if action["stance"] == "support" else -0.05
        self._db.execute(
            """INSERT INTO relationships(world_id,owner_id,target_id,trust,evidence_json,updated_at)
               VALUES ('night-country',?,?,?,?,?)
               ON CONFLICT(world_id,owner_id,target_id) DO UPDATE SET
               trust=MAX(0,MIN(1,trust+?)),evidence_json=excluded.evidence_json,updated_at=excluded.updated_at""",
            (
                event["actor_id"],
                action["target_id"],
                0.5 + delta,
                json.dumps([event["event_id"]]),
                event["created_at"],
                delta,
            ),
        )
