from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .ascii_space import ASCIISpaceCreator, EntityView, SpatialSnapshot, ViewerPolicy
from .memory import MemoryRules
from .session_context import SessionContext
from .growth import GrowthRules
from .conversation import ConversationRules
from .activities import ActivityRules
from .community import CommunityRules, SOCIAL_FIELDS, SCHEMA as COMMUNITY_SCHEMA
from .fixtures import FixtureRules, FIXTURE_FIELDS, place_effects
from .economy import EconomyRules, ECONOMY_FIELDS, SCHEMA as ECONOMY_SCHEMA, unit_value
from .quests import QuestRules, QUEST_FIELDS, SCHEMA as QUEST_SCHEMA
from .errors import ActionRejected, StaleWorld


class WorldEngine(ActivityRules, MemoryRules, SessionContext, GrowthRules, ConversationRules, CommunityRules, FixtureRules, EconomyRules, QuestRules):
    """SQLite-backed world authority; it validates actions and appends events."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            self.database_path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        self._db.row_factory = sqlite3.Row
        self._lock = RLock()
        self._renderer = ASCIISpaceCreator()
        self._initialize_schema()
        self._db.executescript(COMMUNITY_SCHEMA)
        self._db.executescript(ECONOMY_SCHEMA + QUEST_SCHEMA)
        with self._transaction():
            for row in self._db.execute(
                """SELECT a.agent_id FROM agents a LEFT JOIN resident_attributes r USING(agent_id)
                   WHERE a.role='PARTICIPANT' AND r.agent_id IS NULL"""
            ).fetchall():
                self._seed_resident(row["agent_id"])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def seed_demo(self) -> None:
        """Create a small, persistent world if this database is still empty."""
        with self._transaction():
            if self._db.execute(
                "SELECT 1 FROM worlds WHERE world_id = 'night-country'"
            ).fetchone():
                return

            self._db.execute(
                "INSERT INTO worlds(world_id, name, version, root_place_id) VALUES (?, ?, 0, ?)",
                ("night-country", "Night Country", "station"),
            )
            self._insert_place(
                "station",
                "The Last Stop",
                None,
                16,
                8,
                (
                    "################",
                    "#..............#",
                    "#..............#",
                    "#..............#",
                    "#...####.......#",
                    "#..............#",
                    "#..............#",
                    "################",
                ),
                "An isolated station where the lights never quite go out.",
            )
            self._insert_place(
                "archives",
                "The Lower Archives",
                "station",
                12,
                7,
                (
                    "############",
                    "#..........#",
                    "#..........#",
                    "#..........#",
                    "#..........#",
                    "#..........#",
                    "############",
                ),
                "A quiet room of old records beneath the station.",
            )
            self._insert_entity(
                "night-country",
                "rhea",
                "AGENT",
                "Rhea",
                "station",
                2,
                2,
                "A",
                "PUBLIC",
                "A careful traveler who listens before deciding what to trust.",
            )
            self._insert_agent(
                "rhea",
                "PARTICIPANT",
                "You are Rhea, an observant traveler at the Last Stop. You value kindness, notice small details, and do not claim to know things you have not observed.",
            )
            self._insert_entity(
                "night-country",
                "mara",
                "AGENT",
                "Mara",
                "station",
                8,
                2,
                "A",
                "PUBLIC",
                "A station keeper who knows the local routines and speaks plainly.",
            )
            self._insert_agent(
                "mara",
                "PARTICIPANT",
                "You are Mara, the station keeper. You are practical, warm, and cautious about the strange weather outside.",
            )
            self._insert_entity(
                "night-country",
                "keeper",
                "AGENT",
                "The Keeper",
                "station",
                11,
                5,
                "A",
                "MASTER_ONLY",
                "The privileged world operator.",
            )
            self._insert_agent(
                "keeper",
                "MASTER",
                "You administer the world and may inspect all entities.",
            )

            self._insert_entity(
                "night-country",
                "supply_chest",
                "CONTAINER",
                "Supply chest",
                "station",
                5,
                2,
                "C",
                "PUBLIC",
                "A battered chest beside the waiting bench.",
                {"open": True},
            )
            self._db.execute(
                """INSERT INTO containers
                   (world_id, container_id, entity_id, owner_id, place_id, x, y,
                    max_weight_g, max_volume_ml, max_distinct_stacks, is_open)
                   VALUES ('night-country', 'container:supply_chest', 'supply_chest', NULL,
                           'station', 5, 2, 6000, 8000, 12, 1)"""
            )
            for item_id, name, weight, volume, quantity, description in (
                ("tin_mug", "Tin mug", 280, 350, 1, "A dented mug, still clean enough to use."),
                ("paper_map", "Folded map", 40, 20, 3, "A hand-drawn map of the surrounding hills."),
            ):
                self._insert_entity(
                    "night-country",
                    item_id,
                    "ITEM",
                    name,
                    None,
                    None,
                    None,
                    "*",
                    "PUBLIC",
                    description,
                    {"weight_g": weight, "volume_ml": volume, "quantity": quantity},
                    container_id="container:supply_chest",
                )
            self._insert_entity(
                "night-country",
                "sealed_note",
                "ITEM",
                "Sealed note",
                "station",
                10,
                5,
                "*",
                "MASTER_ONLY",
                "A note whose contents are not visible to participants.",
                {"weight_g": 10, "volume_ml": 5},
            )

            self._insert_portal(
                "night-country",
                "portal-to-archives",
                "The archive stair",
                "station",
                13,
                3,
                "archives",
                2,
                3,
            )
            self._insert_portal(
                "night-country",
                "portal-to-station",
                "The stair to the station",
                "archives",
                2,
                3,
                "station",
                13,
                3,
            )

    def world_state(self, viewer_id: str = "rhea") -> dict[str, object]:
        self.reconcile_activities()
        # Label allocation writes too; pin the wallet, journal and map to one revision.
        with self._transaction():
            world = self._db.execute(
                "SELECT * FROM worlds WHERE world_id = 'night-country'"
            ).fetchone()
            if world is None:
                raise ActionRejected("world has not been initialized")
            viewer = self._agent_row("night-country", viewer_id)
            actor = self._entity_row("night-country", viewer_id)
            if actor["place_id"] is None:
                raise ActionRejected("agent is not located in a place")
            role = str(viewer["role"])
            place = self._db.execute(
                "SELECT * FROM places WHERE world_id = ? AND place_id = ?",
                ("night-country", actor["place_id"]),
            ).fetchone()
            if place is None:
                raise ActionRejected("agent place does not exist")

            entities = self._visible_entity_rows(
                "night-country", str(actor["place_id"]), viewer_id, role
            )
            entity_views = tuple(
                EntityView(
                    entity_id=str(row["entity_id"]),
                    kind=str(row["kind"]),
                    name=str(row["name"]),
                    x=int(row["view_x"]),
                    y=int(row["view_y"]),
                    glyph="@" if row["entity_id"] == viewer_id else str(row["glyph"]),
                    public_state=self._public_state(row),
                    visibility=str(row["visibility"]),
                    actions=self._available_actions(row),
                )
                for row in entities
            )
            terrain = tuple(json.loads(place["terrain_json"]))
            snapshot = SpatialSnapshot(
                world_id="night-country",
                world_version=int(world["version"]),
                place_id=str(place["place_id"]),
                sim_time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                width=int(place["width"]),
                height=int(place["height"]),
                terrain=terrain,
                entities=entity_views,
            )
            prior_labels = {
                str(row["label"]): str(row["entity_id"])
                for row in self._db.execute(
                    "SELECT label, entity_id FROM viewer_labels WHERE world_id = ? AND viewer_id = ?",
                    ("night-country", viewer_id),
                )
            }
            rendered = self._renderer.render(
                snapshot, ViewerPolicy(viewer_id=viewer_id, role=role), prior_labels
            )
            self._db.executemany(
                """INSERT INTO viewer_labels(world_id, viewer_id, label, entity_id)
                   VALUES ('night-country', ?, ?, ?)
                   ON CONFLICT(world_id, viewer_id, entity_id) DO UPDATE SET label=excluded.label""",
                [
                    (viewer_id, label, entity_id)
                    for label, entity_id in rendered.label_index.items()
                    if label != "@ME"
                ],
            )
            inventory = self._inventory("night-country", viewer_id, role)
            visible_agents = self._agent_summaries(
                "night-country", str(place["place_id"]), role, viewer_id
            )
            events = self._recent_events("night-country", viewer_id, role, actor["place_id"])
            society = self._society_view("night-country", actor["place_id"])
            economy = self._economy_view(actor, role)
            economy["commissions"] = [dict(q) for q in self._db.execute(
                """SELECT * FROM commissions WHERE place_id=? AND status='open'
                   ORDER BY quest_id DESC LIMIT 20""", (actor["place_id"],))]
            objects = [self._entity_json(row) for row in entities]
            effects = place_effects(objects)
            ties = next((a["relationships"] for a in visible_agents if a["agent_id"] == viewer_id), [])
            places = [
                {
                    "place_id": str(row["place_id"]),
                    "name": str(row["name"]),
                    "parent_place_id": row["parent_place_id"],
                    "depth": row["depth"],
                    "current": row["place_id"] == place["place_id"],
                }
                for row in self._db.execute(
                    """WITH RECURSIVE tree(place_id,name,parent_place_id,depth) AS (
                        SELECT place_id,name,parent_place_id,0 FROM places WHERE world_id=? AND parent_place_id IS NULL
                        UNION ALL SELECT p.place_id,p.name,p.parent_place_id,tree.depth+1
                            FROM places p JOIN tree ON p.parent_place_id=tree.place_id)
                        SELECT * FROM tree ORDER BY place_id""",
                    ("night-country",),
                )
            ]
            portals = [
                {
                    "portal_id": str(row["portal_entity_id"]),
                    "from_place_id": str(row["source_place_id"]),
                    "to_place_id": str(row["destination_place_id"]),
                    "is_open": bool(row["is_open"]),
                    "x": row["x"],
                    "y": row["y"],
                    "destination_x": row["destination_x"],
                    "destination_y": row["destination_y"],
                }
                for row in self._db.execute(
                    """SELECT p.*, e.x,e.y FROM portals p JOIN entities e
                       ON e.world_id=p.world_id AND e.entity_id=p.portal_entity_id
                       WHERE p.world_id=? AND (e.visibility NOT IN ('MASTER_ONLY','HIDDEN') OR ?='MASTER')
                       ORDER BY p.portal_entity_id""",
                    ("night-country", role.upper()),
                )
            ]
            routes = {p["portal_id"]: p["to_place_id"] for p in portals
                      if p["from_place_id"] == place["place_id"]}
            sections = (("LOCAL EXITS", routes), ("SOCIETY", society), ("PLACE EFFECTS", effects), ("MY TIES", ties))
            sheet = next((a.get("rpg") for a in visible_agents if a["agent_id"] == viewer_id), None)
            if sheet:
                sections += (("MY CHARACTER", {**sheet, "quests": sheet["quests"][:12]}),)
            sections += (("MARKET", {k: v[:20] if isinstance(v, list) else v
                                     for k, v in economy.items() if k != "ledger"}),)
            ascii_text = rendered.text + "".join(
                f"\n\n[{title}]\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                for title, data in sections
            )
            return {
                "world": {
                    "world_id": str(world["world_id"]),
                    "name": str(world["name"]),
                    "version": int(world["version"]),
                },
                "viewer": {"agent_id": viewer_id, "role": role},
                "place": {
                    "place_id": str(place["place_id"]),
                    "name": str(place["name"]),
                    "description": str(place["description"]),
                    "width": int(place["width"]),
                    "height": int(place["height"]),
                    "terrain": list(terrain),
                    "effects": effects,
                },
                "event_cursor": self._db.execute("SELECT COALESCE(MAX(event_seq),0) FROM world_events").fetchone()[0],
                "places": places,
                "portals": portals,
                "agents": visible_agents,
                "entities": objects,
                "society": society,
                "economy": economy,
                "inventory": inventory,
                "ascii": ascii_text,
                "events": events,
            }

    def active_participants(self) -> list[str]:
        """Scheduled cognition belongs to located participant actors, not observers."""
        with self._lock:
            return [row[0] for row in self._db.execute(
                """SELECT a.agent_id FROM agents a JOIN entities e
                   ON e.world_id=a.world_id AND e.entity_id=a.agent_id
                   WHERE a.world_id='night-country' AND a.role='PARTICIPANT'
                     AND e.place_id IS NOT NULL AND e.visibility NOT IN ('MASTER_ONLY','HIDDEN')
                   ORDER BY a.rowid"""
            )]

    def agent_profile(self, agent_id: str) -> dict[str, str]:
        with self._lock:
            row = self._db.execute(
                """SELECT a.agent_id, a.role, a.persona, e.name
                   FROM agents a JOIN entities e
                     ON e.world_id=a.world_id AND e.entity_id=a.agent_id
                   WHERE a.world_id='night-country' AND a.agent_id=?""",
                (agent_id,),
            ).fetchone()
            if row is None:
                raise ActionRejected("unknown agent")
            return {
                "agent_id": str(row["agent_id"]),
                "name": str(row["name"]),
                "role": str(row["role"]),
                "persona": str(row["persona"]),
            }


    def apply_action(
        self,
        *,
        actor_id: str,
        action: dict[str, object],
        expected_version: int | None,
        idempotency_key: str,
    ) -> dict[str, object]:
        action = self._normalize_action(action)
        self.reconcile_activities()
        if not idempotency_key or len(idempotency_key) > 160:
            raise ActionRejected("a short idempotency key is required")
        fingerprint = self._fingerprint(
            {"actor_id": actor_id, "action": action, "expected_version": expected_version}
        )

        with self._transaction():
            existing = self._db.execute(
                "SELECT * FROM world_events WHERE world_id='night-country' AND idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise ActionRejected("idempotency key reused for a different request")
                return self._event_json(existing)

            world = self._db.execute(
                "SELECT version FROM worlds WHERE world_id='night-country'"
            ).fetchone()
            if world is None:
                raise ActionRejected("world has not been initialized")
            current_version = int(world["version"])
            if expected_version is not None and expected_version != current_version:
                raise StaleWorld(
                    f"expected world version {expected_version}, current version is {current_version}"
                )

            agent = self._agent_row("night-country", actor_id)
            actor = self._entity_row("night-country", actor_id)
            kind = str(action["type"])
            body = json.loads(agent["body_json"])
            if kind == "WORK_SHIFT" and body["energy"] < 4:
                raise ActionRejected("recover energy before working another shift")
            summary, visibility = self._execute_action(
                actor_id=actor_id,
                actor=actor,
                role=str(agent["role"]),
                action=action,
                idempotency_key=idempotency_key,
            )
            visibility = self._combined_visibility(visibility, str(actor["visibility"]))
            stats = self._attributes(actor_id)
            if kind in ("MOVE", "TRAVERSE"):
                body["energy"] = max(0, body["energy"] - (0.75 if stats.get("endurance", 0) >= 6 else 1))
                body["hydration"] = max(0, body["hydration"] - 0.5)
                body["satiety"] = max(0, body["satiety"] - 0.25)
                body["hygiene"] = max(0, body["hygiene"] - 0.1)
            elif kind == "WAIT":
                body["energy"] = min(100, body["energy"] + 2)
            elif kind == "WORK_SHIFT":
                body["energy"] -= 4
            elif kind == "SPEAK":
                body["social"] = min(100, body["social"] + 2 + stats.get("charisma", 0) // 4)
            mood = (
                ("TIRED", 0.7)
                if body["energy"] < 30
                else (
                    ("ENGAGED", 0.65)
                    if kind == "SPEAK"
                    else ("CALM", 0.3)
                    if kind == "WAIT"
                    else ("NEUTRAL", 0)
                )
            )
            self._db.execute(
                "UPDATE agents SET body_json=?, emotion_json=? WHERE world_id=? AND agent_id=?",
                (
                    json.dumps(body),
                    json.dumps({"state": mood[0], "intensity": mood[1]}),
                    "night-country",
                    actor_id,
                ),
            )
            next_version = current_version + 1
            self._db.execute(
                "UPDATE worlds SET version=? WHERE world_id='night-country'",
                (next_version,),
            )
            after = self._entity_row("night-country", actor_id)
            event = self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=next_version,
                kind=kind,
                actor_id=actor_id,
                payload={
                    "action": action,
                    "summary": summary,
                    "from": {k: actor[k] for k in ("place_id", "x", "y")},
                    "to": {k: after[k] for k in ("place_id", "x", "y")},
                },
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                visibility=visibility,
                summary=summary,
            )
            if kind == "ASSESS_TIE":
                self._record_assessment(event)
            self._record_work(actor, kind)
            if kind in ("WRITE_SIGN", "CRAFT_LANTERN"):
                self._gain_xp(actor_id, 3)
            if kind == "SPEAK":
                self._db.execute(
                    "UPDATE agents SET last_speech_json=? WHERE world_id=? AND agent_id=?",
                    (
                        json.dumps(
                            {
                                "text": action["text"],
                                "event_seq": event["event_seq"],
                                "place_id": actor["place_id"],
                                "visibility": visibility,
                            }
                        ),
                        "night-country",
                        actor_id,
                    ),
                )
                target_id = action.get("target_id")
                if target_id:
                    for owner, peer in ((actor_id, target_id), (target_id, actor_id)):
                        self._db.execute(
                            """INSERT INTO relationships
                            (world_id,owner_id,target_id,updated_at,evidence_json) VALUES ('night-country',?,?,?,?)
                            ON CONFLICT(world_id,owner_id,target_id) DO UPDATE SET
                            affinity=MIN(1,affinity+0.03),trust=MIN(1,trust+0.01),
                            updated_at=excluded.updated_at,evidence_json=excluded.evidence_json""",
                            (
                                owner,
                                peer,
                                event["created_at"],
                                json.dumps([event["event_id"]]),
                            ),
                        )
            return event

    def event_for_command(self, key):
        """Internal replay lookup, not a viewer endpoint."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM world_events WHERE world_id='night-country' AND idempotency_key=?",
                (key,),
            ).fetchone()
            return self._event_json(row) if row else None

    def record_agent_turn(
        self,
        *,
        agent_id: str,
        speech: str,
        proposed_action: dict[str, object],
        accepted: bool,
        outcome: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        payload = {
            "speech": speech[:1200],
            "proposed_action": proposed_action,
            "accepted": accepted,
            "outcome": outcome[:500],
        }
        fingerprint = self._fingerprint({"agent_id": agent_id, **payload})
        with self._transaction():
            existing = self._db.execute(
                "SELECT * FROM world_events WHERE world_id='night-country' AND idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise ActionRejected("turn idempotency key reused for another turn")
                return self._event_json(existing)
            self._agent_row("night-country", agent_id)
            version = int(
                self._db.execute(
                    "SELECT version FROM worlds WHERE world_id='night-country'"
                ).fetchone()["version"]
            )
            return self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=version,
                kind="AGENT_TURN",
                actor_id=agent_id,
                payload=payload,
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                visibility="OWNER_ONLY",
                summary=speech[:180] or "Agent turn completed.",
            )

    def _execute_action(
        self,
        *,
        actor_id: str,
        actor: sqlite3.Row,
        role: str,
        action: dict[str, object],
        idempotency_key: str,
    ) -> tuple[str, str]:
        world_id = "night-country"
        kind = str(action["type"])
        actor_place = str(actor["place_id"])
        actor_x, actor_y = int(actor["x"]), int(actor["y"])
        visibility = "PUBLIC"

        now = datetime.now(timezone.utc)
        if kind not in ("WAIT", "SPEAK", "FACE") and self._activity(actor_id, now):
            raise ActionRejected(
                "finish the current timed activity before another physical action"
            )
        if kind in ("READ", "REST"):
            self._start_activity(actor_id, kind, action.get("duration_seconds"), now)
            return (
                f"{actor['name']} started {kind.lower()} for {action['duration_seconds']} seconds.",
                visibility,
            )

        if kind in SOCIAL_FIELDS or kind in FIXTURE_FIELDS:
            if role != "PARTICIPANT" or actor["visibility"] != "PUBLIC":
                raise ActionRejected("only visible participants can shape the community")
            if kind in SOCIAL_FIELDS:
                return self._community_action(action, actor)
            return self._fixture_action(action, actor)

        if kind in ECONOMY_FIELDS or kind in QUEST_FIELDS:
            if role != "PARTICIPANT" or actor["visibility"] != "PUBLIC":
                raise ActionRejected("only public residents may participate in the economy")
            if kind in ECONOMY_FIELDS:
                return self._economy_action(action, actor, idempotency_key)
            return self._quest_action(action, actor)

        if kind == "SPEAK":
            text = action.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise ActionRejected("speech text must be 1 to 500 characters")
            if "target_id" in action:
                target = self._target_entity(
                    world_id, self._required_text(action, "target_id"), role
                )
                if (
                    target["kind"] != "AGENT"
                    or target["place_id"] != actor_place
                    or target["entity_id"] == actor_id
                ):
                    raise ActionRejected("listener must be another agent at this place")
                visibility = str(target["visibility"])
            return f"{actor['name']} says: {text.strip()}", visibility

        if kind == "MOVE":
            direction = action.get("direction")
            if direction is not None:
                offsets = {
                    "NORTH": (0, -1),
                    "EAST": (1, 0),
                    "SOUTH": (0, 1),
                    "WEST": (-1, 0),
                }
                if not isinstance(direction, str) or direction.upper() not in offsets:
                    raise ActionRejected(
                        "direction must be north, east, south, or west"
                    )
                dx, dy = offsets[direction.upper()]
                x, y = actor_x + dx, actor_y + dy
            else:
                x, y = self._int(action.get("x")), self._int(action.get("y"))
            place = self._db.execute(
                "SELECT width, height, terrain_json FROM places WHERE world_id=? AND place_id=?",
                (world_id, actor_place),
            ).fetchone()
            if place is None or not (0 <= x < int(place["width"]) and 0 <= y < int(place["height"])):
                raise ActionRejected("destination is outside this place")
            if abs(x - actor_x) + abs(y - actor_y) != 1:
                raise ActionRejected("MOVE must target one orthogonal step")
            if json.loads(place["terrain_json"])[y][x] == "#":
                raise ActionRejected("a wall blocks that step")
            self._db.execute(
                "UPDATE entities SET x=?, y=?, revision=revision+1 WHERE world_id=? AND entity_id=?",
                (x, y, world_id, actor_id),
            )
            facing = {
                (0, -1): "NORTH",
                (1, 0): "EAST",
                (0, 1): "SOUTH",
                (-1, 0): "WEST",
            }[(x - actor_x, y - actor_y)]
            self._db.execute(
                "UPDATE agents SET facing=? WHERE world_id=? AND agent_id=?",
                (facing, world_id, actor_id),
            )
            return f"{actor['name']} moved to {x},{y}.", visibility

        if kind == "FACE":
            direction = self._required_text(action, "direction").upper()
            if direction not in {"NORTH", "EAST", "SOUTH", "WEST"}:
                raise ActionRejected("direction must be north, east, south, or west")
            self._db.execute(
                "UPDATE agents SET facing=? WHERE world_id=? AND agent_id=?",
                (direction, world_id, actor_id),
            )
            return f"{actor['name']} faced {direction.lower()}.", visibility

        if kind == "TRAVERSE":
            portal_id = self._required_text(action, "portal_id")
            portal = self._target_entity(world_id, portal_id, role)
            if portal["kind"] != "PORTAL":
                raise ActionRejected("TRAVERSE requires a portal")
            visibility = str(portal["visibility"])
            link = self._db.execute(
                "SELECT * FROM portals WHERE world_id=? AND portal_entity_id=?",
                (world_id, portal_id),
            ).fetchone()
            if link is None or not link["is_open"]:
                raise ActionRejected("portal is closed or unavailable")
            if portal["place_id"] != actor_place or not self._near(
                actor_x, actor_y, int(portal["x"]), int(portal["y"])
            ):
                raise ActionRejected("portal is not within reach")
            self._db.execute(
                "UPDATE entities SET place_id=?, x=?, y=?, revision=revision+1 WHERE world_id=? AND entity_id=?",
                (
                    link["destination_place_id"],
                    link["destination_x"],
                    link["destination_y"],
                    world_id,
                    actor_id,
                ),
            )
            return f"{actor['name']} travelled to {link['destination_place_id']}.", visibility

        if kind == "TAKE":
            item_id = self._required_text(action, "item_id")
            quantity = self._int(action.get("quantity", 1))
            if quantity < 1:
                raise ActionRejected("quantity must be positive")
            item = self._target_entity(world_id, item_id, role)
            if item["kind"] != "ITEM":
                raise ActionRejected("TAKE requires an item")
            visibility = str(item["visibility"])
            item_location = self._item_location(world_id, item)
            if item_location is None or item_location["place_id"] != actor_place:
                raise ActionRejected("item is not in this place")
            if not self._near(actor_x, actor_y, item_location["x"], item_location["y"]):
                raise ActionRejected("item is not within reach")
            if quantity > int(item["quantity"]):
                raise ActionRejected("requested quantity exceeds the available stack")
            source_container_id = item["container_id"]
            if source_container_id:
                source = self._container(world_id, str(source_container_id))
                if not source["is_open"]:
                    raise ActionRejected("container is closed")
            inventory_id = f"inventory:{actor_id}"
            self._move_stack(item, inventory_id, quantity, idempotency_key)
            return f"{actor['name']} took {quantity} × {item['name']}.", visibility

        if kind == "DROP":
            item_id = self._required_text(action, "item_id")
            item = self._target_entity(world_id, item_id, role)
            if item["kind"] != "ITEM" or item["container_id"] != f"inventory:{actor_id}":
                raise ActionRejected("item is not in this agent's inventory")
            visibility = str(item["visibility"])
            self._db.execute(
                """UPDATE entities SET container_id=NULL, place_id=?, x=?, y=?, revision=revision+1
                   WHERE world_id=? AND entity_id=?""",
                (actor_place, actor_x, actor_y, world_id, item_id),
            )
            return f"{actor['name']} dropped {item['name']}.", visibility

        if kind == "PUT":
            item_id = self._required_text(action, "item_id")
            container_entity_id = self._required_text(action, "container_id")
            item = self._target_entity(world_id, item_id, role)
            target = self._target_entity(world_id, container_entity_id, role)
            if item["kind"] != "ITEM" or item["container_id"] != f"inventory:{actor_id}":
                raise ActionRejected("PUT item must be in this agent's inventory")
            visibility = self._combined_visibility(
                str(item["visibility"]), str(target["visibility"])
            )
            container_id = self._container_id_for_entity(world_id, container_entity_id)
            container = self._container(world_id, container_id)
            if not container["is_open"]:
                raise ActionRejected("target container is closed")
            if target["place_id"] != actor_place or not self._near(
                actor_x, actor_y, int(target["x"]), int(target["y"])
            ):
                raise ActionRejected("target container is not within reach")
            self._check_capacity(world_id, container_id, item, int(item["quantity"]))
            self._db.execute(
                """UPDATE entities SET container_id=?, revision=revision+1
                   WHERE world_id=? AND entity_id=?""",
                (container_id, world_id, item_id),
            )
            return f"{actor['name']} placed {item['name']} in {target['name']}.", visibility

        if kind in {"OPEN", "CLOSE"}:
            target_id = self._required_text(action, "target_id")
            target = self._target_entity(world_id, target_id, role)
            if target["place_id"] != actor_place or not self._near(
                actor_x, actor_y, int(target["x"]), int(target["y"])
            ):
                raise ActionRejected("target is not within reach")
            is_open = kind == "OPEN"
            if target["kind"] == "PORTAL":
                cursor = self._db.execute(
                    "UPDATE portals SET is_open=? WHERE world_id=? AND portal_entity_id=?",
                    (int(is_open), world_id, target_id),
                )
            else:
                cursor = self._db.execute(
                    "UPDATE containers SET is_open=? WHERE world_id=? AND entity_id=?",
                    (int(is_open), world_id, target_id),
                )
            if cursor.rowcount != 1:
                raise ActionRejected("target cannot be opened or closed")
            visibility = str(target["visibility"])
            state = json.loads(target["state_json"])
            state["open"] = is_open
            self._db.execute(
                "UPDATE entities SET state_json=?, revision=revision+1 WHERE world_id=? AND entity_id=?",
                (json.dumps(state, sort_keys=True), world_id, target_id),
            )
            return f"{actor['name']} {'opened' if is_open else 'closed'} {target['name']}.", visibility

        if kind == "EXAMINE":
            target_id = self._required_text(action, "target_id")
            target = self._target_entity(world_id, target_id, role)
            if target["kind"] == "ITEM" and target["container_id"]:
                source = self._container(world_id, str(target["container_id"]))
                if not source["is_open"] and role.upper() != "MASTER":
                    raise ActionRejected("item is hidden inside a closed container")
            location = self._item_location(world_id, target) if target["kind"] == "ITEM" else target
            if (
                target["kind"] == "ITEM"
                and target["container_id"] == f"inventory:{actor_id}"
            ):
                location = {"place_id": actor_place, "x": actor_x, "y": actor_y}
            reach = 1 + self._attributes(actor_id).get("perception", 0) // 7
            if (location is None or location["place_id"] != actor_place
                or abs(actor_x - location["x"]) + abs(actor_y - location["y"]) > reach):
                raise ActionRejected("target is not within sight")
            visibility = str(target["visibility"])
            if target["kind"] in ("SIGN", "LANTERN"):
                visibility = self._combined_visibility(visibility, "LOCAL")
            return f"{target['name']}: {target['description']}", visibility

        if kind == "USE":
            item_id = self._required_text(action, "item_id")
            item = self._target_entity(world_id, item_id, role)
            if item["kind"] != "ITEM" or item["container_id"] != f"inventory:{actor_id}":
                raise ActionRejected("USE requires an item in this agent's inventory")
            visibility = str(item["visibility"])
            state = json.loads(item["state_json"])
            state["uses"] = int(state.get("uses", 0)) + 1
            self._db.execute(
                "UPDATE entities SET state_json=?, revision=revision+1 WHERE world_id=? AND entity_id=?",
                (json.dumps(state, sort_keys=True), world_id, item_id),
            )
            return f"{actor['name']} used {item['name']}.", visibility

        if kind == "WAIT":
            return f"{actor['name']} waits.", visibility
        raise ActionRejected(f"unsupported action type: {kind}")

    def _insert_event(
        self,
        *,
        event_id: str,
        world_id: str,
        version: int,
        kind: str,
        actor_id: str,
        payload: dict[str, object],
        idempotency_key: str,
        fingerprint: str,
        visibility: str,
        summary: str,
    ) -> dict[str, object]:
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self._db.execute(
            """INSERT INTO world_events
               (event_id, world_id, world_version, kind, actor_id, payload_json,
                idempotency_key, fingerprint, visibility, summary, created_at, local_place_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event_id,
                world_id,
                version,
                kind,
                actor_id,
                payload_json,
                idempotency_key,
                fingerprint,
                visibility,
                summary,
                datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                payload["from"]["place_id"] if visibility == "LOCAL" else None,
            ),
        )
        self._db.execute(
            "INSERT INTO outbox(event_id, world_id) VALUES (?, ?)", (event_id, world_id)
        )
        row = self._db.execute(
            "SELECT * FROM world_events WHERE event_id=?", (event_id,)
        ).fetchone()
        return self._event_json(row)

    def events_after(
        self, viewer_id: str, after_seq: int = 0, *, limit: int = 50
    ) -> dict[str, object]:
        if isinstance(after_seq, bool) or after_seq < 0:
            raise ActionRejected("event cursor must be a non-negative integer")
        self.reconcile_activities()
        if isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ActionRejected("event page size must be between 1 and 200")
        with self._lock:
            viewer = self._agent_row("night-country", viewer_id)
            role = str(viewer["role"]).upper()
            place = self._entity_row("night-country", viewer_id)["place_id"]
            cursor = after_seq
            visible: list[dict[str, object]] = []
            while len(visible) < limit:
                batch_size = min(200, max(50, limit - len(visible)))
                rows = self._db.execute(
                    """SELECT * FROM world_events WHERE world_id=? AND event_seq>?
                       ORDER BY event_seq LIMIT ?""",
                    ("night-country", cursor, batch_size),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    cursor = int(row["event_seq"])
                    if (
                        role == "MASTER"
                        or row["visibility"] == "PUBLIC"
                        or (row["visibility"] == "LOCAL" and row["local_place_id"] == place)
                        or (
                            row["visibility"] == "OWNER_ONLY"
                            and row["actor_id"] == viewer_id
                        )
                    ):
                        visible.append(self._event_json(row))
                        if len(visible) >= limit:
                            break
                if len(visible) >= limit or len(rows) < batch_size:
                    break
            more = (
                self._db.execute(
                    "SELECT 1 FROM world_events WHERE world_id=? AND event_seq>? LIMIT 1",
                    ("night-country", cursor),
                ).fetchone()
                is not None
            )
            version = self._db.execute(
                "SELECT version FROM worlds WHERE world_id='night-country'"
            ).fetchone()[0]
            return {
                "events": visible,
                "next_cursor": cursor,
                "has_more": more,
                "world_version": version,
            }

    def _recent_events(self, world_id: str, viewer_id: str, role: str, place: str) -> list[dict[str, object]]:
        if role.upper() == "MASTER":
            rows = self._db.execute(
                "SELECT * FROM world_events WHERE world_id=? ORDER BY event_seq DESC LIMIT 30",
                (world_id,),
            ).fetchall()
        else:
            rows = self._db.execute(
                """SELECT * FROM world_events WHERE world_id=?
                   AND (visibility='PUBLIC' OR (visibility='OWNER_ONLY' AND actor_id=?)
                        OR (visibility='LOCAL' AND local_place_id=?))
                   ORDER BY event_seq DESC LIMIT 30""",
                (world_id, viewer_id, place),
            ).fetchall()
        return [self._event_json(row) for row in reversed(rows)]

    def _visible_entity_rows(
        self, world_id: str, place_id: str, viewer_id: str, role: str
    ) -> list[sqlite3.Row]:
        rows = self._db.execute(
            """SELECT e.*, e.x AS view_x, e.y AS view_y
               FROM entities e
               WHERE e.world_id=? AND e.place_id=? AND e.container_id IS NULL
                 AND (e.visibility NOT IN ('MASTER_ONLY', 'HIDDEN') OR ?='MASTER')
               UNION ALL
               SELECT e.*, c.x AS view_x, c.y AS view_y
               FROM entities e JOIN containers c
                 ON c.world_id=e.world_id AND c.container_id=e.container_id
               WHERE e.world_id=? AND c.place_id=? AND (c.is_open=1 OR ?='MASTER')
                 AND (e.visibility NOT IN ('MASTER_ONLY', 'HIDDEN') OR ?='MASTER')
               ORDER BY kind, entity_id""",
            (world_id, place_id, role.upper(), world_id, place_id, role.upper(), role.upper()),
        ).fetchall()
        return rows

    def _agent_summaries(
        self, world_id: str, place_id: str, role: str, viewer_id: str
    ) -> list[dict[str, object]]:
        condition = "" if role.upper() == "MASTER" else " AND e.visibility NOT IN ('MASTER_ONLY', 'HIDDEN')"
        rows = self._db.execute(
            """SELECT a.agent_id, a.role, a.facing, a.body_json, a.emotion_json, a.last_speech_json, e.name, e.place_id, e.x, e.y
               FROM agents a JOIN entities e
                 ON e.world_id=a.world_id AND e.entity_id=a.agent_id
               WHERE a.world_id=? AND e.place_id=?""" + condition + " ORDER BY e.name",
            (world_id, place_id),
        ).fetchall()
        result = []
        for row in rows:
            item = {
                key: row[key]
                for key in ("agent_id", "role", "name", "place_id", "x", "y")
            }
            item["facing"] = str(row["facing"])
            item["active_action"] = self._activity(
                row["agent_id"], datetime.now(timezone.utc)
            )
            mood = json.loads(row["emotion_json"])
            item["emotion"] = {"state": mood["state"]}
            speech = json.loads(row["last_speech_json"])
            item["speech"] = (
                speech
                if speech
                and speech["place_id"] == place_id
                and (speech["visibility"] == "PUBLIC" or role == "MASTER")
                else None
            )
            if role.upper() == "MASTER" or row["agent_id"] == viewer_id:
                turn = self._db.execute(
                    """SELECT event_seq,payload_json FROM world_events WHERE world_id=?
                    AND actor_id=? AND kind='AGENT_TURN' ORDER BY event_seq DESC LIMIT 1""",
                    (world_id, row["agent_id"]),
                ).fetchone()
                if turn and (
                    not item["speech"]
                    or turn["event_seq"] > item["speech"]["event_seq"]
                ):
                    item["speech"] = {
                        "text": json.loads(turn["payload_json"])["speech"],
                        "event_seq": turn["event_seq"],
                    }
                item["body"] = json.loads(row["body_json"])
                if row["role"] == "PARTICIPANT":
                    item["rpg"] = self._character_sheet(row["agent_id"])
                item["emotion"] = mood
                item["relationships"] = [
                    {
                        "agent_id": str(rel["target_id"]),
                        "trust": float(rel["trust"]),
                        "affinity": float(rel["affinity"]),
                    }
                    for rel in self._db.execute(
                        """SELECT r.target_id,r.trust,r.affinity FROM relationships r JOIN entities t
                           ON r.world_id=t.world_id AND r.target_id=t.entity_id WHERE r.world_id=? AND r.owner_id=?
                           AND (t.visibility='PUBLIC' OR ?='MASTER') ORDER BY r.target_id""",
                        (world_id, row["agent_id"], role),
                    )
                ]
                item["social_summary"] = {
                    "visible_relationship_count": len(item["relationships"])
                }
            else:
                item["social_summary"] = {"visibility": "PRIVATE"}
            result.append(item)
        return result

    def _inventory(self, world_id: str, agent_id: str, role: str) -> list[dict[str, object]]:
        rows = self._db.execute(
            """SELECT entity_id, name, quantity, weight_g, volume_ml, description
               FROM entities WHERE world_id=? AND container_id=?
                 AND (visibility NOT IN ('MASTER_ONLY', 'HIDDEN') OR ?='MASTER')
               ORDER BY name""",
            (world_id, f"inventory:{agent_id}", role.upper()),
        ).fetchall()
        return [{**dict(row), "unit_value": unit_value(row)} for row in rows]

    def _entity_json(self, row: sqlite3.Row) -> dict[str, object]:
        state = json.loads(row["state_json"])
        return {
            "entity_id": str(row["entity_id"]),
            "kind": str(row["kind"]),
            "name": str(row["name"]),
            "x": int(row["view_x"]),
            "y": int(row["view_y"]),
            "glyph": str(row["glyph"]),
            "state": state,
            "quantity": int(row["quantity"]),
            **({"unit_value": unit_value(row)} if row["kind"] == "ITEM" else {}),
            "description": str(row["description"]),
        }

    def _public_state(self, row: sqlite3.Row) -> str:
        state = json.loads(row["state_json"])
        if row["kind"] in {"CONTAINER", "PORTAL"}:
            return "open" if state.get("open", False) else "closed"
        if row["kind"] == "ITEM" and row["container_id"]:
            return "inside a nearby container"
        return str(state.get("public_state", "present"))

    @staticmethod
    def _available_actions(row: sqlite3.Row) -> tuple[str, ...]:
        kind = str(row["kind"])
        if kind == "AGENT":
            return ("MOVE", "FACE", "TAKE", "DROP", "PUT", "EXAMINE", "WAIT")
        if kind == "ITEM":
            return ("TAKE", "EXAMINE")
        if kind == "SIGN":
            return ("EXAMINE", "REVISE_SIGN", "DISMANTLE")
        if kind == "LANTERN":
            return ("EXAMINE", "SET_LANTERN", "DISMANTLE")
        if kind == "PORTAL":
            return ("OPEN", "CLOSE", "TRAVERSE", "EXAMINE")
        if kind == "CONTAINER":
            return ("OPEN", "CLOSE", "TAKE", "PUT", "EXAMINE")
        return ("EXAMINE",)

    def _item_location(self, world_id: str, item: sqlite3.Row) -> dict[str, object] | None:
        if item["container_id"] is None:
            if item["place_id"] is None:
                return None
            return {
                "place_id": str(item["place_id"]),
                "x": int(item["x"]),
                "y": int(item["y"]),
            }
        container = self._db.execute(
            "SELECT * FROM containers WHERE world_id=? AND container_id=?",
            (world_id, item["container_id"]),
        ).fetchone()
        if container is None or container["owner_id"] is not None:
            return None
        return {
            "place_id": str(container["place_id"]),
            "x": int(container["x"]),
            "y": int(container["y"]),
        }

    def _move_stack(self, item, destination, quantity, idempotency_key):
        world_id, item_id = item["world_id"], item["entity_id"]
        self._check_capacity(world_id, destination, item, quantity)
        if quantity == int(item["quantity"]):
            self._db.execute(
                """UPDATE entities SET container_id=?, place_id=NULL, x=NULL, y=NULL,
                   revision=revision+1 WHERE world_id=? AND entity_id=?""",
                (destination, world_id, item_id),
            )
        else:
            moved_id = f"itm_{sha256(idempotency_key.encode()).hexdigest()[:16]}"
            if self._db.execute(
                "SELECT 1 FROM entities WHERE world_id=? AND entity_id=?",
                (world_id, moved_id),
            ).fetchone():
                raise ActionRejected("split item id already exists")
            self._db.execute(
                "UPDATE entities SET quantity=quantity-?, revision=revision+1 WHERE world_id=? AND entity_id=?",
                (quantity, world_id, item_id),
            )
            self._db.execute(
                """INSERT INTO entities
                   (world_id, entity_id, kind, name, place_id, x, y, glyph,
                    visibility, description, state_json, weight_g, volume_ml,
                    quantity, revision, container_id)
                   SELECT world_id, ?, kind, name, NULL, NULL, NULL, glyph,
                          visibility, description, state_json, weight_g, volume_ml,
                          ?, 1, ? FROM entities WHERE world_id=? AND entity_id=?""",
                (moved_id, quantity, destination, world_id, item_id),
            )

    def _check_capacity(
        self, world_id: str, container_id: str, item: sqlite3.Row, quantity: int
    ) -> None:
        container = self._container(world_id, container_id)
        contents = self._db.execute(
            """SELECT COUNT(*) AS stacks, COALESCE(SUM(weight_g * quantity), 0) AS weight,
                    COALESCE(SUM(volume_ml * quantity), 0) AS volume
             FROM entities WHERE world_id=? AND container_id=?""",
            (world_id, container_id),
        ).fetchone()
        stacks = int(contents["stacks"])
        if item["container_id"] != container_id and stacks >= int(container["max_distinct_stacks"]):
            raise ActionRejected("container has no room for another item stack")
        if int(contents["weight"]) + int(item["weight_g"]) * quantity > int(container["max_weight_g"]):
            raise ActionRejected("container weight capacity would be exceeded")
        if int(contents["volume"]) + int(item["volume_ml"]) * quantity > int(container["max_volume_ml"]):
            raise ActionRejected("container volume capacity would be exceeded")

    def _container_id_for_entity(self, world_id: str, entity_id: str) -> str:
        row = self._db.execute(
            "SELECT container_id FROM containers WHERE world_id=? AND entity_id=?",
            (world_id, entity_id),
        ).fetchone()
        if row is None:
            raise ActionRejected("target is not a container")
        return str(row["container_id"])

    def _container(self, world_id: str, container_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM containers WHERE world_id=? AND container_id=?",
            (world_id, container_id),
        ).fetchone()
        if row is None:
            raise ActionRejected("container does not exist")
        return row

    def _target_entity(self, world_id: str, entity_id: str, role: str) -> sqlite3.Row:
        row = self._entity_row(world_id, entity_id)
        if role.upper() != "MASTER" and str(row["visibility"]).upper() in {"MASTER_ONLY", "HIDDEN"}:
            raise ActionRejected("entity is not visible to this agent")
        return row

    def _agent_row(self, world_id: str, agent_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM agents WHERE world_id=? AND agent_id=?",
            (world_id, agent_id),
        ).fetchone()
        if row is None:
            raise ActionRejected("unknown agent")
        return row

    def _entity_row(self, world_id: str, entity_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM entities WHERE world_id=? AND entity_id=?",
            (world_id, entity_id),
        ).fetchone()
        if row is None:
            raise ActionRejected("unknown entity")
        return row

    def _insert_place(
        self,
        place_id: str,
        name: str,
        parent_place_id: str | None,
        width: int,
        height: int,
        terrain: tuple[str, ...],
        description: str,
    ) -> None:
        self._db.execute(
            """INSERT INTO places
               (world_id, place_id, name, parent_place_id, width, height, terrain_json, description)
               VALUES ('night-country', ?, ?, ?, ?, ?, ?, ?)""",
            (place_id, name, parent_place_id, width, height, json.dumps(terrain), description),
        )

    def _insert_entity(
        self,
        world_id: str,
        entity_id: str,
        kind: str,
        name: str,
        place_id: str | None,
        x: int | None,
        y: int | None,
        glyph: str,
        visibility: str,
        description: str,
        state: dict[str, object] | None = None,
        *,
        container_id: str | None = None,
    ) -> None:
        state = state or {}
        self._db.execute(
            """INSERT INTO entities
               (world_id, entity_id, kind, name, place_id, x, y, glyph, visibility,
                description, state_json, weight_g, volume_ml, quantity, revision, container_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                world_id,
                entity_id,
                kind,
                name,
                place_id,
                x,
                y,
                glyph,
                visibility,
                description,
                json.dumps(state, ensure_ascii=False, sort_keys=True),
                int(state.get("weight_g", 0)),
                int(state.get("volume_ml", 0)),
                int(state.get("quantity", 1)),
                container_id,
            ),
        )

    def _insert_agent(self, agent_id: str, role: str, persona: str) -> None:
        self._db.execute(
            "INSERT INTO agents(world_id, agent_id, role, persona) VALUES ('night-country', ?, ?, ?)",
            (agent_id, role, persona),
        )
        if role == "PARTICIPANT":
            self._seed_resident(agent_id)
        self._db.execute(
            """INSERT INTO containers
               (world_id, container_id, entity_id, owner_id, place_id,
                max_weight_g, max_volume_ml, max_distinct_stacks, is_open)
               VALUES ('night-country', ?, NULL, ?, NULL, 12000, 16000, 24, 1)""",
            (f"inventory:{agent_id}", agent_id),
        )
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        peers = self._db.execute(
            "SELECT agent_id FROM agents WHERE world_id='night-country' AND agent_id<>?",
            (agent_id,),
        ).fetchall()
        for peer in peers:
            peer_id = str(peer["agent_id"])
            self._db.execute(
                """INSERT OR IGNORE INTO relationships(world_id,owner_id,target_id,updated_at)
                   VALUES ('night-country',?,?,?)""",
                (agent_id, peer_id, now),
            )
            self._db.execute(
                """INSERT OR IGNORE INTO relationships(world_id,owner_id,target_id,updated_at)
                   VALUES ('night-country',?,?,?)""",
                (peer_id, agent_id, now),
            )

    def _insert_portal(
        self,
        world_id: str,
        portal_id: str,
        name: str,
        source_place_id: str,
        x: int,
        y: int,
        destination_place_id: str,
        destination_x: int,
        destination_y: int,
    ) -> None:
        self._insert_entity(
            world_id,
            portal_id,
            "PORTAL",
            name,
            source_place_id,
            x,
            y,
            "O",
            "PUBLIC",
            "A stair connecting two places.",
            {"open": True},
        )
        self._db.execute(
            """INSERT INTO portals
               (world_id, portal_entity_id, source_place_id, destination_place_id,
                destination_x, destination_y, is_open)
               VALUES (?, ?, ?, ?, ?, ?, 1)""",
            (world_id, portal_id, source_place_id, destination_place_id, destination_x, destination_y),
        )

    @staticmethod
    def _normalize_action(action: dict[str, object]) -> dict[str, object]:
        if not isinstance(action, dict):
            raise ActionRejected("action must be an object")
        normalized = dict(action)
        action_type = normalized.get("type")
        if not isinstance(action_type, str) or not action_type.strip():
            raise ActionRejected("action type is required")
        normalized["type"] = action_type.strip().upper()
        return normalized

    @staticmethod
    def _required_text(action: dict[str, object], field: str) -> str:
        value = action.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 120:
            raise ActionRejected(f"{field} is required")
        return value.strip()

    @staticmethod
    def _int(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ActionRejected("coordinates and quantities must be integers")
        return value

    @staticmethod
    def _near(x1: int, y1: int, x2: int, y2: int) -> bool:
        return abs(x1 - x2) + abs(y1 - y2) <= 1

    @staticmethod
    def _combined_visibility(*levels: str) -> str:
        if any(level.upper() in {"MASTER_ONLY", "HIDDEN"} for level in levels):
            return "MASTER_ONLY"
        if "OWNER_ONLY" in levels:
            return "OWNER_ONLY"
        if "LOCAL" in levels:
            return "LOCAL"
        return "PUBLIC"

    @staticmethod
    def _fingerprint(payload: object) -> str:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _event_json(row: sqlite3.Row) -> dict[str, object]:
        return {
            "event_seq": int(row["event_seq"]),
            "event_id": str(row["event_id"]),
            "world_id": str(row["world_id"]),
            "world_version": int(row["world_version"]),
            "kind": str(row["kind"]),
            "actor_id": str(row["actor_id"]),
            "payload": json.loads(row["payload_json"]),
            "visibility": str(row["visibility"]),
            "summary": str(row["summary"]),
            "created_at": str(row["created_at"]),
        }

    def _initialize_schema(self) -> None:
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS worlds (
                    world_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    root_place_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS places (
                    world_id TEXT NOT NULL,
                    place_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    parent_place_id TEXT,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    terrain_json TEXT NOT NULL,
                    description TEXT NOT NULL,
                    PRIMARY KEY(world_id, place_id),
                    FOREIGN KEY(world_id) REFERENCES worlds(world_id) ON DELETE CASCADE,
                    FOREIGN KEY(world_id, parent_place_id) REFERENCES places(world_id, place_id)
                );
                CREATE TABLE IF NOT EXISTS entities (
                    world_id TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    place_id TEXT,
                    x INTEGER,
                    y INTEGER,
                    glyph TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    description TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    weight_g INTEGER NOT NULL DEFAULT 0,
                    volume_ml INTEGER NOT NULL DEFAULT 0,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    revision INTEGER NOT NULL DEFAULT 0,
                    container_id TEXT,
                    PRIMARY KEY(world_id, entity_id),
                    FOREIGN KEY(world_id) REFERENCES worlds(world_id) ON DELETE CASCADE,
                    FOREIGN KEY(world_id, place_id) REFERENCES places(world_id, place_id)
                );
                CREATE TABLE IF NOT EXISTS agents (
                    world_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    persona TEXT NOT NULL,
                    facing TEXT NOT NULL DEFAULT 'SOUTH',
                    body_json TEXT NOT NULL DEFAULT '{"energy":100,"hydration":100,"satiety":100,"hygiene":100,"social":100}',
                    emotion_json TEXT NOT NULL DEFAULT '{"state":"NEUTRAL","intensity":0.0}',
                    PRIMARY KEY(world_id, agent_id),
                    FOREIGN KEY(world_id, agent_id) REFERENCES entities(world_id, entity_id)
                );
                CREATE TABLE IF NOT EXISTS containers (
                    world_id TEXT NOT NULL,
                    container_id TEXT NOT NULL,
                    entity_id TEXT,
                    owner_id TEXT,
                    place_id TEXT,
                    x INTEGER,
                    y INTEGER,
                    max_weight_g INTEGER NOT NULL,
                    max_volume_ml INTEGER NOT NULL,
                    max_distinct_stacks INTEGER NOT NULL,
                    is_open INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(world_id, container_id),
                    UNIQUE(world_id, entity_id),
                    FOREIGN KEY(world_id, entity_id) REFERENCES entities(world_id, entity_id),
                    FOREIGN KEY(world_id, place_id) REFERENCES places(world_id, place_id)
                );
                CREATE TABLE IF NOT EXISTS portals (
                    world_id TEXT NOT NULL,
                    portal_entity_id TEXT NOT NULL,
                    source_place_id TEXT NOT NULL,
                    destination_place_id TEXT NOT NULL,
                    destination_x INTEGER NOT NULL,
                    destination_y INTEGER NOT NULL,
                    is_open INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(world_id, portal_entity_id),
                    FOREIGN KEY(world_id, portal_entity_id) REFERENCES entities(world_id, entity_id),
                    FOREIGN KEY(world_id, source_place_id) REFERENCES places(world_id, place_id),
                    FOREIGN KEY(world_id, destination_place_id) REFERENCES places(world_id, place_id)
                );
                CREATE TABLE IF NOT EXISTS world_events (
                    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    world_id TEXT NOT NULL,
                    world_version INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    local_place_id TEXT,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(world_id, idempotency_key),
                    FOREIGN KEY(world_id) REFERENCES worlds(world_id)
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    event_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    published_at TEXT,
                    FOREIGN KEY(event_id) REFERENCES world_events(event_id)
                );
                CREATE TABLE IF NOT EXISTS viewer_labels (
                    world_id TEXT NOT NULL,
                    viewer_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    PRIMARY KEY(world_id, viewer_id, entity_id),
                    FOREIGN KEY(world_id) REFERENCES worlds(world_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS memory_items (
                    memory_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    text TEXT NOT NULL,
                    source_event_id TEXT,
                    source_cursor INTEGER,
                    provenance_json TEXT NOT NULL,
                    trust_class TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, idempotency_key),
                    FOREIGN KEY(source_event_id) REFERENCES world_events(event_id)
                );
                CREATE INDEX IF NOT EXISTS memory_owner_layer_idx
                    ON memory_items(owner_id, layer, source_cursor DESC);
                CREATE TABLE IF NOT EXISTS memory_terms (
                    memory_id TEXT REFERENCES memory_items(memory_id) ON DELETE CASCADE,
                    term TEXT NOT NULL, PRIMARY KEY(memory_id,term));
                CREATE INDEX IF NOT EXISTS terms_lookup ON memory_terms(term,memory_id);
                CREATE TABLE IF NOT EXISTS cognition_runs (
                    run_key TEXT PRIMARY KEY, agent_id TEXT NOT NULL, version INTEGER NOT NULL,
                    completion TEXT NOT NULL, manifest TEXT NOT NULL, started_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS agent_compute (agent_id TEXT PRIMARY KEY, tier TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS session_inputs (
                    run_key TEXT PRIMARY KEY REFERENCES cognition_runs(run_key),
                    request TEXT NOT NULL, system_prompt TEXT NOT NULL, user_prompt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS session_turns (
                    seq INTEGER PRIMARY KEY, agent_id TEXT NOT NULL,
                    run_key TEXT NOT NULL UNIQUE REFERENCES cognition_runs(run_key), turn TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS session_by_agent ON session_turns(agent_id,seq);
                CREATE TABLE IF NOT EXISTS context_checkpoints (
                    agent_id TEXT NOT NULL, through_seq INTEGER NOT NULL, covered INTEGER NOT NULL,
                    summary TEXT NOT NULL, tokens_before INTEGER NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY(agent_id,through_seq));
                CREATE TABLE IF NOT EXISTS activities (
                    actor_id TEXT PRIMARY KEY, activity_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
                    status TEXT NOT NULL, duration INTEGER NOT NULL, elapsed REAL NOT NULL,
                    since TEXT NOT NULL,resume_at TEXT);
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    last_message_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    sender_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id,idempotency_key),
                    UNIQUE(conversation_id,sequence),
                    FOREIGN KEY(conversation_id) REFERENCES conversations(conversation_id)
                );
                CREATE TABLE IF NOT EXISTS relationships (
                    world_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    trust REAL NOT NULL DEFAULT 0.5,
                    affinity REAL NOT NULL DEFAULT 0.5,
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(world_id, owner_id, target_id),
                    FOREIGN KEY(world_id, owner_id) REFERENCES agents(world_id, agent_id),
                    FOREIGN KEY(world_id, target_id) REFERENCES agents(world_id, agent_id)
                );
                CREATE TABLE IF NOT EXISTS growth_requests (
                    request_id TEXT PRIMARY KEY,
                    requester_id TEXT NOT NULL,
                    origin_place_id TEXT NOT NULL,
                    requested_depth INTEGER NOT NULL,
                    max_new_places INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    event_seq INTEGER NOT NULL,
                    result_place_id TEXT,
                    UNIQUE(requester_id,idempotency_key)
                );
                """
            )
            with self._transaction():
                if "local_place_id" not in {r["name"] for r in self._db.execute("PRAGMA table_info(world_events)")}:
                    self._db.execute("ALTER TABLE world_events ADD COLUMN local_place_id TEXT")
                    for row in self._db.execute("SELECT event_seq,payload_json FROM world_events WHERE visibility='LOCAL'"):
                        self._db.execute(
                            "UPDATE world_events SET local_place_id=? WHERE event_seq=?",
                            (json.loads(row["payload_json"])["from"]["place_id"], row["event_seq"]),
                        )
            agent_columns = {
                str(row["name"])
                for row in self._db.execute("PRAGMA table_info(agents)")
            }
            for column, declaration in (
                ("last_speech_json", "TEXT NOT NULL DEFAULT 'null'"),
                ("facing", "TEXT NOT NULL DEFAULT 'SOUTH'"),
                (
                    "body_json",
                    'TEXT NOT NULL DEFAULT \'{"energy":100,"hydration":100,"satiety":100,"hygiene":100,"social":100}\'',
                ),
                (
                    "emotion_json",
                    'TEXT NOT NULL DEFAULT \'{"state":"NEUTRAL","intensity":0.0}\'',
                ),
            ):
                if column not in agent_columns:
                    self._db.execute(
                        f"ALTER TABLE agents ADD COLUMN {column} {declaration}"
                    )
            # M0/M1 worlds already have agents, so seed_demo will not run again.
            if "body_json" not in agent_columns:
                self._db.execute(
                    """INSERT OR IGNORE INTO relationships(world_id,owner_id,target_id,updated_at)
                    SELECT a.world_id,a.agent_id,b.agent_id,? FROM agents a JOIN agents b
                    ON a.world_id=b.world_id AND a.agent_id!=b.agent_id""",
                    (datetime.now(timezone.utc).isoformat(),),
                )

    def _transaction(self):
        return _Transaction(self._db, self._lock)


class _Transaction:
    def __init__(self, db: sqlite3.Connection, lock: RLock) -> None:
        self._db = db
        self._lock = lock

    def __enter__(self) -> None:
        self._lock.acquire()
        try:
            self._db.execute("BEGIN IMMEDIATE")
        except Exception:
            self._lock.release()
            raise

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            self._db.rollback() if exc_type else self._db.commit()
        finally:
            self._lock.release()
        return False
