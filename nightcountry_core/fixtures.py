"""Authoritative, tile-anchored signs and lanterns built from local supplies."""

import json
from uuid import uuid4

from .community import check_fields, short_text
from .errors import ActionRejected


FIXTURE_FIELDS = {
    "WRITE_SIGN": "x y name text",
    "CRAFT_LANTERN": "x y name",
    "REVISE_SIGN": "target_id text",
    "SET_LANTERN": "target_id lit",
    "DISMANTLE": "target_id",
}
PLACE_KITS = 8


def place_effects(entities):
    fixtures = [
        e
        for e in entities
        if e["kind"] in ("SIGN", "LANTERN") and e["state"].get("builder")
    ]
    return {
        "kits_available": PLACE_KITS - len(fixtures),
        "lit_lanterns": sum(
            e["kind"] == "LANTERN" and e["state"].get("lit") is True for e in fixtures
        ),
    }


class FixtureRules:
    def _fixture_action(self, action, actor):
        kind = action["type"]
        check_fields(action, FIXTURE_FIELDS[kind])
        wid, place, aid, who = (
            actor[k] for k in ("world_id", "place_id", "entity_id", "name")
        )
        if kind in ("WRITE_SIGN", "CRAFT_LANTERN"):
            x, y = self._int(action["x"]), self._int(action["y"])
            terrain = json.loads(
                self._db.execute(
                    "SELECT terrain_json FROM places WHERE world_id=? AND place_id=?",
                    (wid, place),
                ).fetchone()[0]
            )
            if (
                not self._near(actor["x"], actor["y"], x, y)
                or not 0 <= y < len(terrain)
                or not 0 <= x < len(terrain[y])
                or terrain[y][x] == "#"
            ):
                raise ActionRejected("choose a walkable tile within one step")
            if self._db.execute(
                """SELECT 1 FROM entities WHERE world_id=? AND place_id=? AND x=? AND y=?
                   AND kind!='AGENT' AND visibility='PUBLIC'""",
                (wid, place, x, y),
            ).fetchone():
                raise ActionRejected("that tile already holds an object")
            fixtures = self._db.execute(
                """SELECT state_json FROM entities WHERE world_id=? AND place_id=? AND kind IN ('SIGN','LANTERN')
                   AND visibility='PUBLIC'""",
                (wid, place),
            )
            if sum(bool(json.loads(row[0]).get("builder")) for row in fixtures) >= PLACE_KITS:
                raise ActionRejected(
                    "no kits left; dismantle one of your fixtures first"
                )
            name = short_text(action, "name", 48)
            state = {"builder": aid, "quality": self._attributes(aid)["craft"]}
            if kind == "WRITE_SIGN":
                obj, glyph, description = "SIGN", "!", short_text(action, "text", 240)
                state["public_state"] = description
            else:
                obj, glyph, description = "LANTERN", "l", "A handmade lantern."
                state.update(lit=False, public_state="unlit")
            eid = f"{obj.lower()}-{uuid4().hex[:16]}"
            self._insert_entity(
                wid, eid, obj, name, place, x, y, glyph, "PUBLIC", description, state
            )
            return f"{who} placed {name} at {x},{y}.", "LOCAL"

        target = self._target_entity(
            wid, short_text(action, "target_id", 120), "PARTICIPANT"
        )
        if (
            target["place_id"] != place
            or target["kind"] not in ("SIGN", "LANTERN")
            or not self._near(actor["x"], actor["y"], target["x"], target["y"])
        ):
            raise ActionRejected("choose a sign or lantern within reach")
        state = json.loads(target["state_json"])
        if not state.get("builder"):
            raise ActionRejected("not a community-built fixture")
        eid, name = target["entity_id"], target["name"]
        glyph, description = target["glyph"], target["description"]
        if kind == "SET_LANTERN":
            lit = action["lit"]
            if target["kind"] != "LANTERN" or type(lit) is not bool:
                raise ActionRejected("choose a lantern and set lit to true or false")
            if lit == state["lit"]:
                raise ActionRejected("lantern is already in that state")
            state.update(lit=lit, public_state="lit" if lit else "unlit")
            glyph = "L" if lit else "l"
            summary = f"{who} {'lit' if lit else 'extinguished'} {name}."
        else:
            if state["builder"] != aid:
                raise ActionRejected(
                    "only the builder may rewrite or dismantle this fixture"
                )
            if kind == "DISMANTLE":
                self._db.execute(
                    "DELETE FROM viewer_labels WHERE world_id=? AND entity_id=?",
                    (wid, eid),
                )
                self._db.execute(
                    "DELETE FROM entities WHERE world_id=? AND entity_id=?", (wid, eid)
                )
                return f"{who} dismantled {name} and returned one kit.", "LOCAL"
            if target["kind"] != "SIGN":
                raise ActionRejected("only signs carry an inscription")
            description = state["public_state"] = short_text(action, "text", 240)
            summary = f"{who} rewrote {name}: {description}"
        self._db.execute(
            """UPDATE entities SET glyph=?,description=?,state_json=?,revision=revision+1
               WHERE world_id=? AND entity_id=?""",
            (glyph, description, json.dumps(state), wid, eid),
        )
        return summary, "LOCAL"
