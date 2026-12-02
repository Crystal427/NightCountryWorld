# Architecture and first-version scope

## Reference architecture

The design follows the separation used by KohakuTerrarium rather than copying its implementation:

- [AGENTS.md](https://github.com/Kohaku-Lab/KohakuTerrarium/blob/main/AGENTS.md) defines a **Creature** as an agent's controller and modules, hosted by a **Terrarium** runtime that owns graph structure and has no LLM of its own.
- [Framework internals](https://github.com/Kohaku-Lab/KohakuTerrarium/blob/main/docs/en/dev/internals.md) maps the controller/event/executor flow under `core/`, graph runtime under `terrarium/`, and management/adapters above those layers.
- [Terrariums guide](https://github.com/Kohaku-Lab/KohakuTerrarium/blob/main/docs/en/guides/terrariums.md) documents creature lifecycle, topology, channels, and output wiring.
- [Package runtime hierarchy](https://github.com/Kohaku-Lab/KohakuTerrarium/blob/main/src/kohakuterrarium/README.md) lists the actual `core/`, `terrarium/`, `studio/`, and adapter package boundaries.

Night Country keeps the same key boundary: `AgentRuntime` in `nightcountry_core/runtime.py` builds a filtered observation and calls the GLM provider, while `WorldEngine` in `nightcountry_core/engine.py` owns persisted state, authorization, revisions, and action results. `server.py` is a local HTTP/UI adapter. This first slice has selectable independent agents sharing one world; it does **not** yet implement Terrarium-style channel graphs, hot-plug, or sub-agent modules.

## Plan mapping: attached `Night_Country_Agent_World_Plan_v1.zip`

| Plan seam / M0–M1 item | First-version implementation |
|---|---|
| Authoritative world and rule kernel | `nightcountry_core/engine.py`: SQLite world revision, places, agents, entities, containers, portals, action validation, and transactional state updates. |
| MOVE / TRAVERSE / EXAMINE / TAKE / DROP / PUT / OPEN / CLOSE / USE | `WorldEngine.apply_action`; stale revisions and idempotency keys protect writes. |
| WorldEvent / outbox | `world_events` and `outbox` rows are committed with accepted actions; the event timeline reads persisted events. |
| ASCII Space Protocol v1 | `nightcountry_core/ascii_space.py` renders deterministic viewer-filtered projections; viewer labels persist in SQLite. |
| M0 scheduler seam | `nightcountry_core/scheduler.py` stores idempotent jobs and leases in SQLite; scheduler steps are explicit, bounded, and never run in a background loop. |
| Agent runtime/model spike | `AgentRuntime` plus `GLMClient` use persona + current observation; only the world engine can accept the proposed action. |
| Vertical GUI/API tracer bullet | `server.py` and `web/` expose the local map, inventory, events, manual turns, and due-wake controls. |

## Deferred roadmap

- **Remainder of M1:** general blueprint/world authoring, place growth, broader object/container rules, replay/checksum tooling, and scalable event dispatch.
- **M2:** autonomous scheduler workers, world-clock/action-duration simulation, richer turn interruption/recovery, configurable agent tiers, and external participant sessions. Due wakes currently run only after an explicit operator step.
- **M3:** durable per-agent memory, context compiler, ACL-aware retrieval, and LightRAG adapter.
- **M4:** tool gateway, plugin manifests, sandboxing, web/file research, approval flows, and artifact snapshots.
- **M5–M6:** multi-user/authenticated service, complete builder/inspector GUI, production operations, PostgreSQL/distributed queue, observability, Evolver, and deployment hardening.
