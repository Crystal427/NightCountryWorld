"""Run from the repository root: python3 -m unittest examples.novel_world.test_pack -v"""

import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from nightcountry_core.engine import WorldEngine
from examples.novel_world.atlas import render
from examples.novel_world.seed import PACK, create_database, read_pack, terrain_for


class BlueprintTests(unittest.TestCase):
    def test_operator_atlas_matches_terrain_and_portals(self):
        self.assertEqual((PACK / "atlas.svg").read_text().strip(), render(read_pack("world.json")))

    def test_initial_stacks_have_one_location_and_fit_their_container(self):
        objects = read_pack("objects.json")
        limits = {
            f"container:{e['entity_id']}": e["capacity"]
            for e in objects["entities"] if e["kind"] == "CONTAINER"
        }
        limits.update({
            f"inventory:{a['agent_id']}": {"max_weight_g": 12000, "max_volume_ml": 16000,
                                          "max_distinct_stacks": 24}
            for a in read_pack("agents.json")
        })
        stacks = defaultdict(list)
        for item in objects["items"]:
            self.assertNotEqual("place_id" in item, "container_id" in item)
            self.assertTrue(all(item[key] > 0 for key in ("quantity", "weight_g", "volume_ml")))
            if "container_id" in item:
                stacks[item["container_id"]].append(item)
        for container, items in stacks.items():
            cap = limits[container]
            self.assertLessEqual(len(items), cap["max_distinct_stacks"])
            for unit in ("weight_g", "volume_ml"):
                self.assertLessEqual(sum(i[unit] * i["quantity"] for i in items), cap[f"max_{unit}"])

    def test_walkable_graph_includes_every_spawn_interactable_and_return_trip(self):
        world = read_pack("world.json")
        places = {}
        floors = set()
        for p in world["places"]:
            pid = p["place_id"]
            self.assertNotIn(pid, places)
            places[pid] = p
            rows = terrain_for(p, world["tileset"])
            self.assertEqual(len(rows), p["height"])
            for y, row in enumerate(rows):
                self.assertEqual(len(row), p["width"])
                floors.update((pid, x, y) for x, tile in enumerate(row) if tile == ".")
        for pid in places:
            ancestors = set()
            while pid != world["root_place_id"]:
                self.assertNotIn(pid, ancestors)
                ancestors.add(pid)
                pid = places[pid]["parent_place_id"]
            self.assertIsNone(places[pid]["parent_place_id"])

        gates = {}
        for p in world["portals"]:
            start = (p["from_place_id"], p["x"], p["y"])
            end = (p["to_place_id"], p["destination_x"], p["destination_y"])
            self.assertIn(start, floors)
            self.assertIn(end, floors)
            self.assertNotIn(start, gates)
            self.assertTrue(p["is_open"])
            gates[start] = end
        for start, end in gates.items():
            self.assertEqual(gates[end], start)

        agents = read_pack("agents.json")
        objects = read_pack("objects.json")
        occupied = set(gates)
        for a in agents:
            self.assertIn(a["identity"]["home_place_id"], places)
            for stop in a["routine"]:
                self.assertIn(stop["place_id"], places)
        for e in [a["spawn"] for a in agents] + objects["entities"] + objects["items"]:
            if "place_id" in e:
                cell = (e["place_id"], e["x"], e["y"])
                self.assertNotIn(cell, occupied)
                self.assertIn(cell, floors)
                occupied.add(cell)
        first = next(a["spawn"] for a in agents if a["agent_id"] == world["opening"]["default_viewer"])
        queue = [(first["place_id"], first["x"], first["y"])]
        seen = set()
        while queue:
            cell = queue.pop()
            if cell in seen:
                continue
            seen.add(cell)
            pid, x, y = cell
            for nx, ny in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if (pid, nx, ny) in floors:
                    queue.append((pid, nx, ny))
            if cell in gates:
                queue.append(gates[cell])
        self.assertEqual(seen, floors)

    def test_private_memories_and_relationships_resolve_to_the_owners_evidence(self):
        agents = read_pack("agents.json")
        agent_ids = {a["agent_id"] for a in agents}
        memories = read_pack("memories.json")
        sources = {s["source_id"]: s for s in memories["sources"]}
        self.assertEqual(len(sources), len(memories["sources"]))
        self.assertEqual(len({m["memory_id"] for m in memories["items"]}), len(memories["items"]))
        layers = defaultdict(set)
        episodes = set()
        for m in memories["items"]:
            s = sources[m["source_id"]]
            self.assertEqual((m["owner_agent_id"], "OWNER"), (s["owner_agent_id"], s["visibility"]))
            self.assertEqual(m["visibility"], "OWNER")
            self.assertIsNone(m["source_event_seq"])
            self.assertRegex(s["source_ref"], r"^2965\.txt:L\d+")
            layers[m["owner_agent_id"]].add(m["layer"])
            if m["layer"] == "EPISODIC":
                episodes.add(m["source_id"])
        self.assertEqual(episodes, set(sources))
        self.assertEqual(layers.keys(), agent_ids)
        for a in agents:
            aid = a["agent_id"]
            self.assertEqual(layers[aid], {"EPISODIC", "DURABLE", "REFLECTION"})
            self.assertEqual(set(a["body"]), {"energy", "hydration", "satiety", "hygiene", "social"})
            self.assertTrue(all(0 <= val <= 100 for val in a["body"].values()))
            self.assertTrue(0 <= a["emotion"]["intensity"] <= 1)
            self.assertIn(a["spawn"]["facing"], ("NORTH", "EAST", "SOUTH", "WEST"))
            for r in a["relationships"]:
                self.assertEqual(r["subject"], aid)
                self.assertEqual(sources[r["source_id"]]["owner_agent_id"], aid)
                self.assertIn(r["object"], agent_ids - {aid})
                self.assertTrue(0 <= r["trust"] <= 1 and 0 <= r["affinity"] <= 1)


class SeededWorldTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "town.sqlite3"
        create_database(self.path)
        self.engine = WorldEngine(self.path)
        self.addCleanup(self.engine.close)

    def test_new_save_only_and_viewer_specific_opening(self):
        with self.assertRaises(FileExistsError):
            create_database(self.path)
        for agent in read_pack("agents.json"):
            aid = agent["agent_id"]
            state = self.engine.world_state(aid)
            self.assertIn(f"viewer_id={aid}", state["ascii"])
            self.assertEqual(state["place"]["place_id"], agent["spawn"]["place_id"])
            self.assertNotIn("MASTER", [e["entity_id"] for e in state["entities"]])
            self.assertEqual({i["entity_id"] for i in state["inventory"]}, {
                i["entity_id"] for i in read_pack("objects.json")["items"]
                if i.get("container_id") == f"inventory:{aid}"
            })
        self.assertEqual(self.engine.world_state("MASTER")["viewer"]["role"], "MASTER")

    def test_first_trip_from_chapel_and_back(self):
        def act(i, **action):
            return self.engine.apply_action(
                actor_id="keisuke", action=action, expected_version=i, idempotency_key=f"walk:{i}",
            )
        for i, y in enumerate((4, 5, 6)):
            act(i, type="MOVE", x=6, y=y)
        event = act(3, type="TRAVERSE", portal_id="chapel_to_square")
        self.assertEqual(act(3, type="TRAVERSE", portal_id="chapel_to_square"), event)
        state = self.engine.world_state("keisuke")
        self.assertEqual(state["place"]["place_id"], "square")
        self.assertNotIn("MASTER", [e["entity_id"] for e in state["entities"]])
        act(4, type="TRAVERSE", portal_id="square_to_chapel")
        self.assertEqual(self.engine.world_state("keisuke")["place"]["place_id"], "chapel")

    @unittest.skipUnless(hasattr(WorldEngine, "store_memory"), "requires the M2/M3 backend")
    def test_extended_import_respects_private_state_and_notebook_links(self):
        for a in read_pack("agents.json"):
            aid = a["agent_id"]
            entries = self.engine.recall_memory(aid)["items"]
            expected = [m for m in read_pack("memories.json")["items"] if m["owner_agent_id"] == aid]
            self.assertEqual({m["text"] for m in entries}, {m["text"] for m in expected})
            self.assertTrue(all(m["owner_id"] == aid and m["source_event_id"] is None for m in entries))
            episodes = {m["memory_id"] for m in entries if m["layer"] == "EPISODIC"}
            for m in entries:
                if m["layer"] != "EPISODIC":
                    self.assertTrue(episodes.intersection(m["provenance"]))
            other = "nido" if aid != "nido" else "keisuke"
            hidden = self.engine.memory_notebook(other, aid)["files"]
            self.assertEqual(set(hidden), {"MEMORY.md"})
            observed = {agent["agent_id"]: agent for agent in self.engine.world_state(aid)["agents"]}
            self.assertEqual(observed[aid]["body"], a["body"])
            self.assertEqual(observed[aid]["emotion"], a["emotion"])
            self.assertEqual(observed[aid]["facing"], a["spawn"]["facing"])
            for person in observed.values():
                if person["agent_id"] != aid:
                    self.assertNotIn("body", person)
                    self.assertNotIn("relationships", person)
            links = {r["agent_id"]: (r["trust"], r["affinity"]) for r in observed[aid]["relationships"]}
            for r in a["relationships"]:
                self.assertEqual(links[r["object"]], (r["trust"], r["affinity"]))


if __name__ == "__main__":
    unittest.main()
