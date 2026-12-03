"""One authority, control ledger, and scheduler per local save; no global active-world flag."""

from pathlib import Path

from .browser_access import BrowserAccess
from .creator import TemplateStudio
from .engine import WorldEngine
from .glm import GLMClient
from .operations import Operations
from .runtime import AgentRuntime
from .scheduler import SQLiteScheduler
from .simulation import SimulationController


class WorldHost:
    def __init__(self, key, path):
        self.key = key
        self.tile_rows = {}
        if key == "lanternflower":
            from examples.novel_world.seed import create_database, read_pack

            pack = read_pack("world.json")
            if not Path(path).exists():
                create_database(path)
            self.tile_rows = {p["place_id"]: p["tile_rows"] for p in pack["places"]}
            self.label = "Lanternflower Town"
        else:
            self.label = "The Last Stop"
        self.engine = WorldEngine(path)
        if key == "station":
            self.engine.seed_demo()
        people = self.engine.active_participants()
        if not people:
            self.engine.close()
            raise ValueError("World save has no visible participants.")
        self.default_viewer = people[0]
        defaults = ({a["agent_id"]: a.get("importance", "supporting") for a in read_pack("agents.json")}
                    if key == "lanternflower" else {"rhea": "core"})
        for owner in people:
            self.engine.set_importance(owner, defaults.get(owner, "supporting"), only_missing=True)
        if key == "lanternflower" and pack["opening"]["default_viewer"] not in people:
            self.engine.close()
            raise ValueError("Lanternflower path belongs to a different save.")
        self.scheduler = SQLiteScheduler(path)
        self.client = GLMClient()
        self.runtime = AgentRuntime(self.engine, self.client, self.scheduler)
        self.simulation = SimulationController(path, self.runtime, self.scheduler)
        self.ops = Operations(path, self.engine, self.client, self.simulation)
        self.runtime.evolution = self.ops.evolution
        self.runtime.circuit_paused = self.ops.store.paused
        self.access = BrowserAccess()
        self.creator = TemplateStudio(
            path, self.client, circuit_paused=self.ops.store.paused
        )

    def description(self):
        agents = []
        for aid in self.engine.active_participants():
            profile = self.engine.agent_profile(aid)
            agents.append({k: profile[k] for k in ("agent_id", "name", "role")})
        return {
            "key": self.key,
            "name": self.label,
            "default_viewer": self.default_viewer,
            "participants": agents,
        }

    def state_for(self, viewer_id):
        state = self.runtime.world_state_for(viewer_id)
        state["simulation"] = self.simulation.state()
        state["clock"] = self.simulation.clock()
        state["memory"] = {"last_turn_manifest": self.engine.latest_context(viewer_id)}
        rows = self.tile_rows.get(state["place"]["place_id"])
        if (
            rows
            and len(rows) == state["place"]["height"]
            and all(len(r) == state["place"]["width"] for r in rows)
        ):
            state["place"]["tile_rows"] = rows
        return state

    def close(self):
        self.simulation.close()
        self.creator.close()
        self.engine.close()
        self.scheduler.close()
