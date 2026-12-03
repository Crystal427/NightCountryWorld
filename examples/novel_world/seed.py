"""Offline initializer for the lanternflower example. No server or model calls."""

import argparse
import json
from pathlib import Path

from nightcountry_core.engine import WorldEngine


PACK = Path(__file__).resolve().parent


def read_pack(name):
    return json.loads((PACK / name).read_text(encoding="utf-8"))


def terrain_for(place, tileset):
    return tuple("".join(tileset[c]["terrain"] for c in row) for row in place["tile_rows"])


def _seed_places(engine, world):
    wid = world["world_id"]
    engine._db.execute(
        "INSERT INTO worlds(world_id, name, version, root_place_id) VALUES (?, ?, 0, ?)",
        (wid, world["name"], world["root_place_id"]),
    )
    names = {p["place_id"]: p["name"] for p in world["places"]}
    for p in world["places"]:
        engine._insert_place(
            p["place_id"], p["name"], p["parent_place_id"], p["width"], p["height"],
            terrain_for(p, world["tileset"]), p["description"],
        )
    for p in world["portals"]:
        destination = names[p["to_place_id"]]
        engine._insert_entity(
            wid, p["portal_id"], "PORTAL", f"往{destination}", p["from_place_id"],
            p["x"], p["y"], "O", "PUBLIC", f"这条路通往{destination}。",
            {"open": p["is_open"]},
        )
        engine._db.execute(
            """INSERT INTO portals(world_id, portal_entity_id, source_place_id,
               destination_place_id, destination_x, destination_y, is_open)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (wid, p["portal_id"], p["from_place_id"], p["to_place_id"],
             p["destination_x"], p["destination_y"], p["is_open"]),
        )


def _seed_people(engine, world, agents):
    wid = world["world_id"]
    for a in agents:
        s = a["spawn"]
        engine._insert_entity(
            wid, a["agent_id"], "AGENT", a["display_name"], s["place_id"], s["x"], s["y"],
            "A", "PUBLIC", a["description"],
        )
        profile = {k: a[k] for k in ("display_name", "persona", "goals", "routine")}
        engine._insert_agent(a["agent_id"], a["role"], json.dumps(profile, ensure_ascii=False))
    engine._insert_entity(
        wid, "MASTER", "AGENT", "观察席", world["root_place_id"], 1, 1, "A",
        "MASTER_ONLY", "非故事人物；仅供本地操作员检查。",
    )
    engine._insert_agent("MASTER", "MASTER", "只观察，不扮演村民。")


def _seed_objects(engine, wid, objects):
    for e in objects["entities"]:
        container = e["kind"] == "CONTAINER"
        engine._insert_entity(
            wid, e["entity_id"], e["kind"], e["name"], e["place_id"], e["x"], e["y"],
            e["glyph"], e["visibility"], e["description"],
            {"open": e["is_open"]} if container else {},
        )
        if container:
            cap = e["capacity"]
            engine._db.execute(
                """INSERT INTO containers(world_id, container_id, entity_id, place_id, x, y,
                   max_weight_g, max_volume_ml, max_distinct_stacks, is_open)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (wid, f"container:{e['entity_id']}", e["entity_id"], e["place_id"], e["x"],
                 e["y"], cap["max_weight_g"], cap["max_volume_ml"],
                 cap["max_distinct_stacks"], e["is_open"]),
            )
    for e in objects["items"]:
        engine._insert_entity(
            wid, e["entity_id"], "ITEM", e["name"], e.get("place_id"), e.get("x"), e.get("y"),
            "*", "PUBLIC", e["description"], {k: e[k] for k in ("weight_g", "volume_ml", "quantity")},
            container_id=e.get("container_id"),
        )


def _seed_private_state(engine, wid, agents):
    for a in agents:
        engine._db.execute(
            """UPDATE agents SET facing=?, body_json=?, emotion_json=?
               WHERE world_id=? AND agent_id=?""",
            (a["spawn"]["facing"], json.dumps(a["body"]), json.dumps(a["emotion"]), wid, a["agent_id"]),
        )
        for r in a["relationships"]:
            engine._db.execute(
                """UPDATE relationships SET trust=?, affinity=?, evidence_json=?
                   WHERE world_id=? AND owner_id=? AND target_id=?""",
                (r["trust"], r["affinity"], json.dumps([r["source_id"]]), wid, r["subject"], r["object"]),
            )


def _seed_memories(engine, pack_id, memories):
    # Backstory has literary evidence, not an event in this simulation.
    # Link later notes to the backend-assigned ID of their owner's episode.
    sources = {s["source_id"]: s for s in memories["sources"]}
    episodes = {}
    for item in sorted(memories["items"], key=lambda m: m["layer"] != "EPISODIC"):
        owner, source_id = item["owner_agent_id"], item["source_id"]
        source = sources[source_id]
        if source["owner_agent_id"] != owner or item["visibility"] != "OWNER":
            raise ValueError("backstory may not cross participant perspectives")
        provenance = [source_id, source["source_ref"]]
        if item["layer"] != "EPISODIC":
            provenance.append(episodes[(owner, source_id)])
        result = engine.store_memory(
            owner_id=owner, text=item["text"], layer=item["layer"], visibility="OWNER",
            provenance=provenance, idempotency_key=f"{pack_id}:{item['memory_id']}",
        )
        if item["layer"] == "EPISODIC":
            episodes[owner, source_id] = result["memory_id"]


def create_database(path):
    """Create a new local save. Never replace or merge into an existing save."""
    world, agents = read_pack("world.json"), read_pack("agents.json")
    objects, memories = read_pack("objects.json"), read_pack("memories.json")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=False)
    try:
        engine = WorldEngine(path)
        try:
            extended = hasattr(engine, "store_memory")
            with engine._transaction():
                _seed_places(engine, world)
                _seed_people(engine, world, agents)
                _seed_objects(engine, world["world_id"], objects)
                if extended:
                    _seed_private_state(engine, world["world_id"], agents)
            if extended:
                _seed_memories(engine, world["pack_id"], memories)
        finally:
            engine.close()
    except Exception:
        path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="new SQLite file")
    parser.add_argument("--viewer", default=read_pack("world.json")["opening"]["default_viewer"],
                        choices=[a["agent_id"] for a in read_pack("agents.json")] + ["MASTER"])
    args = parser.parse_args()
    try:
        create_database(args.db)
    except FileExistsError:
        parser.exit(2, "Choose a new --db path; existing saves are never overwritten.\n")
    engine = WorldEngine(args.db)
    try:
        print(engine.world_state(args.viewer)["ascii"])
    finally:
        engine.close()


if __name__ == "__main__":
    main()
