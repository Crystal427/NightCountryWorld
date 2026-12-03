from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from uuid import uuid4
import json
from .errors import ActionRejected


class GrowthRules:
    def request_growth(
        self,
        *,
        viewer_id: str,
        origin_place_id: str,
        requested_depth: int,
        max_new_places: int,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        if isinstance(requested_depth, bool) or not 1 <= requested_depth <= 2:
            raise ActionRejected("requested_depth must be 1 or 2")
        if isinstance(max_new_places, bool) or not 1 <= max_new_places <= 2:
            raise ActionRejected("max_new_places must be 1 or 2")
        if (
            not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > 500
            or not isinstance(idempotency_key, str)
            or not idempotency_key
            or len(idempotency_key) > 160
        ):
            raise ActionRejected("reason and a short idempotency_key are required")
        with self._transaction():
            viewer = self._agent_row("night-country", viewer_id)
            origin = self._db.execute(
                "SELECT place_id FROM places WHERE world_id='night-country' AND place_id=?",
                (origin_place_id,),
            ).fetchone()
            actor = self._entity_row("night-country", viewer_id)
            if origin is None:
                raise ActionRejected("growth origin does not exist")
            if (
                str(viewer["role"]).upper() != "MASTER"
                and actor["place_id"] != origin_place_id
            ):
                raise ActionRejected(
                    "participants may request growth only at their current place"
                )
            existing = self._db.execute(
                "SELECT * FROM growth_requests WHERE requester_id=? AND idempotency_key=?",
                (viewer_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["origin_place_id"],
                    existing["reason"],
                    existing["requested_depth"],
                    existing["max_new_places"],
                ) != (origin_place_id, reason.strip(), requested_depth, max_new_places):
                    raise ActionRejected(
                        "growth idempotency key reused for a different request"
                    )
                return self._growth_request_json(existing)
            pending = self._db.execute(
                "SELECT COUNT(*) FROM growth_requests WHERE requester_id=? AND status='PENDING_REVIEW'",
                (viewer_id,),
            ).fetchone()[0]
            if pending >= 4:
                raise ActionRejected(
                    "review a pending growth request before submitting another"
                )
            request_id = f"growth_{uuid4().hex}"
            created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            version = int(
                self._db.execute(
                    "SELECT version FROM worlds WHERE world_id='night-country'"
                ).fetchone()["version"]
            )
            event = self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=version,
                kind="WORLD_GROWTH_REQUESTED",
                actor_id=viewer_id,
                payload={
                    "request_id": request_id,
                    "origin_place_id": origin_place_id,
                    "requested_depth": requested_depth,
                    "max_new_places": max_new_places,
                },
                idempotency_key=f"growth-request:{viewer_id}:{idempotency_key}",
                fingerprint=self._fingerprint(
                    {
                        "viewer_id": viewer_id,
                        "origin_place_id": origin_place_id,
                        "requested_depth": requested_depth,
                        "max_new_places": max_new_places,
                        "reason": reason.strip(),
                    }
                ),
                visibility="OWNER_ONLY",
                summary="A place growth request awaits review.",
            )
            self._db.execute(
                """INSERT INTO growth_requests
                   (request_id,requester_id,origin_place_id,requested_depth,max_new_places,reason,
                    status,idempotency_key,created_at,event_seq)
                   VALUES (?,?,?,?,?,?,'PENDING_REVIEW',?,?,?)""",
                (
                    request_id,
                    viewer_id,
                    origin_place_id,
                    requested_depth,
                    max_new_places,
                    reason.strip(),
                    idempotency_key,
                    created_at,
                    event["event_seq"],
                ),
            )
            row = self._db.execute(
                "SELECT * FROM growth_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            return self._growth_request_json(row)

    def growth_requests(self, viewer_id: str, after_seq: int = 0) -> dict[str, object]:
        if isinstance(after_seq, bool) or after_seq < 0:
            raise ActionRejected("after_seq must be a non-negative integer")
        with self._lock:
            viewer = self._agent_row("night-country", viewer_id)
            role = str(viewer["role"]).upper()
            cursor = after_seq
            visible = []
            while len(visible) < 50:
                rows = self._db.execute(
                    "SELECT * FROM growth_requests WHERE event_seq>? ORDER BY event_seq LIMIT 50",
                    (cursor,),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    cursor = int(row["event_seq"])
                    if role == "MASTER" or row["requester_id"] == viewer_id:
                        visible.append(self._growth_request_json(row))
                        if len(visible) == 50:
                            break
                if len(visible) == 50 or len(rows) < 50:
                    break
            more = (
                self._db.execute(
                    "SELECT 1 FROM growth_requests WHERE event_seq>? LIMIT 1", (cursor,)
                ).fetchone()
                is not None
            )
            return {
                "viewer": viewer_id,
                "requests": visible,
                "next_cursor": cursor,
                "has_more": more,
            }

    def approve_growth(
        self, *, viewer_id: str, request_id: str, place: dict[str, object]
    ) -> dict[str, object]:
        required = ("place_id", "name", "description", "width", "height", "terrain")
        if not isinstance(place, dict) or any(key not in place for key in required):
            raise ActionRejected(
                "growth proposal requires place_id, name, description, width, height, and terrain"
            )
        place_id = place["place_id"]
        name = place["name"]
        description = place["description"]
        width = place["width"]
        height = place["height"]
        terrain = place["terrain"]
        if (
            not isinstance(place_id, str)
            or not 1 <= len(place_id) <= 60
            or not all(c.isalnum() or c == "_" for c in place_id)
        ):
            raise ActionRejected(
                "place_id must contain only letters, numbers, and underscores"
            )
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ActionRejected("place name must be between 1 and 80 characters")
        if not isinstance(description, str) or len(description) > 500:
            raise ActionRejected("place description must be 500 characters or fewer")
        if (
            isinstance(width, bool)
            or not isinstance(width, int)
            or not 3 <= width <= 40
        ):
            raise ActionRejected("place width must be between 3 and 40")
        if (
            isinstance(height, bool)
            or not isinstance(height, int)
            or not 3 <= height <= 30
        ):
            raise ActionRejected("place height must be between 3 and 30")
        if (
            not isinstance(terrain, list)
            or len(terrain) != height
            or any(
                not isinstance(row, str) or len(row) != width or set(row) - {".", "#"}
                for row in terrain
            )
            or not any("." in row for row in terrain)
        ):
            raise ActionRejected(
                "terrain must be height rows of width characters using only '.' and '#'"
            )
        with self._transaction():
            master = self._agent_row("night-country", viewer_id)
            if str(master["role"]).upper() != "MASTER":
                raise ActionRejected("only MASTER may approve world growth")
            request = self._db.execute(
                "SELECT * FROM growth_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if request is None or request["status"] != "PENDING_REVIEW":
                raise ActionRejected("growth request is missing or no longer pending")
            count = int(
                self._db.execute(
                    "SELECT COUNT(*) AS count FROM places WHERE world_id='night-country'"
                ).fetchone()["count"]
            )
            if count >= 12:
                raise ActionRejected("world place budget is exhausted")
            if int(request["max_new_places"]) < 1:
                raise ActionRejected("growth request has no remaining place budget")
            if self._db.execute(
                "SELECT 1 FROM places WHERE world_id='night-country' AND place_id=?",
                (place_id,),
            ).fetchone():
                raise ActionRejected("place_id already exists")
            parent = self._db.execute(
                "SELECT * FROM places WHERE world_id='night-country' AND place_id=?",
                (request["origin_place_id"],),
            ).fetchone()
            if parent is None:
                raise ActionRejected("growth origin no longer exists")
            ancestors = self._db.execute(
                """WITH RECURSIVE chain(id) AS (
                SELECT ? UNION SELECT p.parent_place_id FROM places p JOIN chain ON p.place_id=chain.id
                WHERE p.world_id='night-country' AND p.parent_place_id IS NOT NULL)
                SELECT COUNT(*) FROM chain""",
                (parent["place_id"],),
            ).fetchone()[0]
            if ancestors > 4:
                raise ActionRejected("world depth budget is exhausted")
            parent_terrain = tuple(json.loads(parent["terrain_json"]))
            parent_tile = self._free_terrain_tile(
                str(request["origin_place_id"]), parent_terrain
            )
            child_terrain = tuple(terrain)
            child_tile = self._free_terrain_tile(None, child_terrain)
            todo = [child_tile]
            seen = set(todo)
            while todo:
                x, y = todo.pop()
                for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                    nx, ny = x + dx, y + dy
                    if (
                        0 <= nx < width
                        and 0 <= ny < height
                        and terrain[ny][nx] == "."
                        and (nx, ny) not in seen
                    ):
                        seen.add((nx, ny))
                        todo.append((nx, ny))
            if len(seen) != sum(row.count(".") for row in terrain):
                raise ActionRejected(
                    "all floor tiles must be reachable from the return portal"
                )
            self._insert_place(
                place_id,
                name.strip(),
                str(request["origin_place_id"]),
                width,
                height,
                child_terrain,
                description.strip(),
            )
            portal_suffix = uuid4().hex[:12]
            portal_out = f"growth_{portal_suffix}_out"
            portal_back = f"growth_{portal_suffix}_back"
            self._insert_portal(
                "night-country",
                portal_out,
                f"Path to {name.strip()}",
                str(request["origin_place_id"]),
                parent_tile[0],
                parent_tile[1],
                place_id,
                child_tile[0],
                child_tile[1],
            )
            self._insert_portal(
                "night-country",
                portal_back,
                f"Path to {parent['name']}",
                place_id,
                child_tile[0],
                child_tile[1],
                str(request["origin_place_id"]),
                parent_tile[0],
                parent_tile[1],
            )
            version = (
                int(
                    self._db.execute(
                        "SELECT version FROM worlds WHERE world_id='night-country'"
                    ).fetchone()["version"]
                )
                + 1
            )
            self._db.execute(
                "UPDATE worlds SET version=? WHERE world_id='night-country'", (version,)
            )
            event = self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=version,
                kind="WORLD_GROWN",
                actor_id="world",
                payload={
                    "request_id": request_id,
                    "place_id": place_id,
                    "parent_place_id": request["origin_place_id"],
                    "portal_ids": [portal_out, portal_back],
                },
                idempotency_key=f"growth-approved:{request_id}",
                fingerprint=self._fingerprint(place),
                visibility="PUBLIC",
                summary=f"A new place, {name.strip()}, joined the world.",
            )
            self._db.execute(
                "UPDATE growth_requests SET status='APPROVED', result_place_id=?,event_seq=? WHERE request_id=?",
                (place_id, event["event_seq"], request_id),
            )
            return {
                "request_id": request_id,
                "status": "APPROVED",
                "place_id": place_id,
                "portal_ids": [portal_out, portal_back],
                "event": event,
            }

    def reject_growth(self, viewer_id, request_id):
        with self._transaction():
            if self._agent_row("night-country", viewer_id)["role"] != "MASTER":
                raise ActionRejected("only MASTER may reject growth")
            row = self._db.execute(
                "SELECT * FROM growth_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if not row or row["status"] != "PENDING_REVIEW":
                raise ActionRejected("growth request is missing or no longer pending")
            event = self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=self._db.execute(
                    "SELECT version FROM worlds WHERE world_id='night-country'"
                ).fetchone()[0],
                kind="WORLD_GROWTH_REJECTED",
                actor_id=row["requester_id"],
                payload={"request_id": request_id},
                idempotency_key=f"growth-rejected:{request_id}",
                fingerprint=request_id,
                visibility="OWNER_ONLY",
                summary="The place growth request was declined.",
            )
            self._db.execute(
                "UPDATE growth_requests SET status='REJECTED',event_seq=? WHERE request_id=?",
                (event["event_seq"], request_id),
            )
            return {"request_id": request_id, "status": "REJECTED"}

    def _free_terrain_tile(
        self, place_id: str | None, terrain: tuple[str, ...]
    ) -> tuple[int, int]:
        occupied = set()
        if place_id is not None:
            occupied = {
                (int(row["x"]), int(row["y"]))
                for row in self._db.execute(
                    "SELECT x,y FROM entities WHERE world_id='night-country' AND place_id=?",
                    (place_id,),
                )
                if row["x"] is not None and row["y"] is not None
            }
        for y, row in enumerate(terrain):
            for x, tile in enumerate(row):
                if tile == "." and (x, y) not in occupied:
                    return x, y
        raise ActionRejected("no free floor tile is available for a portal")

    @staticmethod
    def _growth_request_json(row: sqlite3.Row) -> dict[str, object]:
        return {
            "request_id": str(row["request_id"]),
            "requester_id": str(row["requester_id"]),
            "origin_place_id": str(row["origin_place_id"]),
            "requested_depth": int(row["requested_depth"]),
            "max_new_places": int(row["max_new_places"]),
            "reason": str(row["reason"]),
            "status": str(row["status"]),
            "result_place_id": row["result_place_id"],
            "event_seq": int(row["event_seq"]),
            "created_at": str(row["created_at"]),
        }
