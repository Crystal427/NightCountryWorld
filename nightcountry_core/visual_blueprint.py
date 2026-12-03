"""Pure projection of a bounded place blueprint into matching semantic SVG / PNG."""

from __future__ import annotations

import html
import json
import re
import struct
import zlib
from collections import deque
from hashlib import sha256

TILE = 20
COLORS = {
    "spawn": "#a4d297",
    "portal": "#89c9d0",
    "furniture": "#c49a67",
    "item": "#e6c472",
}
STARTER = {
    "name": "Platform reading room",
    "terrain": [
        "############",
        "#..........#",
        "#..........#",
        "#..##......#",
        "#..........#",
        "#..........#",
        "#..........#",
        "############",
    ],
    "entities": [
        {"id": "entry", "name": "Arrival", "kind": "spawn", "x": 1, "y": 1},
        {
            "id": "archive-door",
            "name": "Archive door",
            "kind": "portal",
            "x": 10,
            "y": 6,
        },
        {
            "id": "reading-desk",
            "name": "Reading desk",
            "kind": "furniture",
            "x": 7,
            "y": 3,
        },
        {"id": "lamp", "name": "Lantern", "kind": "item", "x": 4, "y": 5},
    ],
}


def normalize(value):
    if not isinstance(value, dict):
        raise ValueError("Blueprint must be an object.")
    name, rows, items = (value.get(k) for k in ("name", "terrain", "entities"))
    if (
        not isinstance(name, str)
        or not name.isprintable()
        or not 1 <= len(name.strip()) <= 80
    ):
        raise ValueError("Name must be 1–80 characters.")
    if (
        not isinstance(rows, list)
        or not 3 <= len(rows) <= 24
        or not isinstance(rows[0], str)
    ):
        raise ValueError("Provide 3–24 rows of terrain.")
    width = len(rows[0])
    if not 3 <= width <= 32 or any(
        not isinstance(r, str) or len(r) != width or not re.fullmatch(r"[.#]+", r)
        for r in rows
    ):
        raise ValueError(
            "Terrain must be a rectangle 3–32 tiles wide, using only # and ."
        )
    if not isinstance(items, list) or len(items) > 48:
        raise ValueError("Provide a list of at most 48 entities.")
    ids, cleaned = set(), []
    for obj in items:
        if not isinstance(obj, dict):
            raise ValueError("Each entity must be an object.")
        key, kind, label, x, y = (obj.get(k) for k in ("id", "kind", "name", "x", "y"))
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", key)
            or key in ids
        ):
            raise ValueError("Use distinct short alphanumeric entity IDs.")
        if (
            not isinstance(kind, str)
            or kind not in COLORS
            or not isinstance(label, str)
            or not label.isprintable()
            or not 1 <= len(label) <= 80
        ):
            raise ValueError("Each entity needs a name and a supported kind.")
        if (
            type(x) is not int
            or type(y) is not int
            or not (0 <= x < width and 0 <= y < len(rows))
        ):
            raise ValueError("Entity coordinates must lie inside the blueprint.")
        ids.add(key)
        cleaned.append(dict(id=key, kind=kind, name=label, x=x, y=y))
    return dict(name=name.strip(), terrain=rows[:], entities=cleaned)


def inspect_layout(bp):
    rows, issues = bp["terrain"], []
    floor = {
        (x, y) for y, row in enumerate(rows) for x, c in enumerate(row) if c == "."
    }
    positions, starts, doors, furniture = {}, [], [], []
    for obj in bp["entities"]:
        p = (obj["x"], obj["y"])
        if p not in floor:
            issues.append(f"{obj['id']} is inside a wall.")
        if p in positions:
            issues.append(f"{obj['id']} overlaps {positions[p]}.")
        positions[p] = obj["id"]
        if obj["kind"] == "spawn":
            starts.append(p)
        if obj["kind"] == "portal":
            doors.append((p, obj["id"]))
        if obj["kind"] == "furniture":
            furniture.append(p)
    if len(starts) != 1:
        issues.append("Exactly one arrival tile is required.")
    if not doors:
        issues.append("At least one portal is required.")
    walkable = floor - set(furniture)
    seen = set(starts[:1]) & walkable
    todo = deque(seen)
    while todo:
        x, y = todo.popleft()
        for p in [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)]:
            if p in walkable and p not in seen:
                seen.add(p)
                todo.append(p)
    for p, key in doors:
        if p not in seen:
            issues.append(f"Portal {key} is unreachable from the arrival tile.")
    if seen != walkable:
        issues.append(f"{len(walkable-seen)} walkable tiles are disconnected.")
    return dict(
        passed=not issues, issues=issues, reachable=len(seen), walkable=len(walkable)
    )


def project(bp):
    """One clipped integer-rectangle display list; both projections paint it in the same order."""
    width, height = len(bp["terrain"][0]) * TILE, len(bp["terrain"]) * TILE
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" shape-rendering="crispEdges" role="img">',
        f'<title>{html.escape(bp["name"])}</title>',
    ]
    pixels = [bytearray(width * 3) for _ in range(height)]

    def rect(x, y, w, h, c):
        svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}"/>')
        color = bytes.fromhex(c[1:]) * w
        for line in pixels[y : y + h]:
            line[x * 3 : (x + w) * 3] = color

    for y, row in enumerate(bp["terrain"]):
        for x, tile in enumerate(row):
            a, b = x * TILE, y * TILE
            if tile == "#":
                rect(a, b, 20, 20, "#344741")
                rect(a, b, 20, 3, "#55665a")
                rect(a, b + 17, 20, 3, "#22322e")
                rect(a + (7 if y % 2 else 13), b + 3, 1, 14, "#42544a")
            else:
                rect(a, b, 20, 20, "#72725b" if (x + y) % 3 else "#79765e")
                rect(a, b + 10, 20, 1, "#656850")
                rect(a, b + 19, 20, 1, "#5e634c")
    for obj in bp["entities"]:
        key, kind = obj["id"], obj["kind"]
        a, b = obj["x"] * TILE, obj["y"] * TILE
        svg.append(
            f'<g data-entity-id="{key}" data-kind="{kind}"><title>{html.escape(obj["name"])}</title>'
        )
        c = COLORS[kind]
        if kind == "furniture":
            rect(a + 2, b + 6, 16, 9, "#413a32")
            rect(a + 3, b + 4, 14, 7, c)
            rect(a + 4, b + 14, 2, 3, c)
            rect(a + 14, b + 14, 2, 3, c)
        elif kind == "portal":
            rect(a + 3, b + 2, 14, 16, c)
            rect(a + 6, b + 5, 8, 13, "#355954")
            rect(a + 11, b + 11, 2, 2, c)
        elif kind == "spawn":
            rect(a + 7, b + 2, 6, 6, "#efd6a6")
            rect(a + 5, b + 8, 10, 8, c)
            rect(a + 6, b + 16, 3, 3, "#343d33")
            rect(a + 11, b + 16, 3, 3, "#343d33")
        else:
            rect(a + 8, b + 4, 4, 12, c)
            rect(a + 4, b + 8, 12, 4, c)
        svg.append("</g>")
    svg.append("</svg>")

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + p for p in pixels)))
        + chunk(b"IEND", b"")
    )
    return "".join(svg), png


def digest(bp):
    return sha256(
        json.dumps(bp, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
