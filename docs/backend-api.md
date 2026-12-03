# Backend API contract: M2/M3

This contract extends the M0/M1 HTTP API. The backend runs as a single local process with SQLite; pass JSON bodies with `Content-Type: application/json`.

## Compatibility and identity

- The local server remains loopback-only. New read endpoints require a `viewer` agent ID; `/api/state?viewer=...` and `/api/events?viewer=...` retain their current `rhea` default for compatibility.
- A viewer ID selects an observation; it is not remote authentication. Participant reads include only their own private body, emotion, relationship, conversation, and memory, plus world data already visible to that participant. `MASTER` receives the operator view. Hidden entity/event filtering must happen before serialization.
- Actions, growth requests and conversation messages use idempotency keys. Start, pause and step are explicit operator commands; do not automatically retry them.
- Coordinates remain the authoritative map position. `facing` is one of `NORTH`, `EAST`, `SOUTH`, `WEST`; old `MOVE {x,y}` remains valid. New movement may use `MOVE {direction}` and `FACE {direction}`.

## Snapshot and animated state

`GET /api/state?viewer=rhea` returns the existing state fields plus additive structured fields used for body, dialogue, animation, and scheduler displays:

```json
{
  "world": {"world_id": "night-country", "version": 12},
  "viewer": {"agent_id": "rhea", "role": "PARTICIPANT"},
  "clock": {"real_utc": "2026-07-23T12:00:00Z", "sim_utc": "2026-07-23T12:00:00Z", "paused": true},
  "simulation": {"status": "PAUSED", "run_id": null, "model_call_budget": 0, "model_calls_used": 0},
  "event_cursor": 184,
  "place": {"place_id": "station", "name": "Last Stop", "description": "..."},
  "places": [{"place_id": "station", "parent_place_id": null, "depth": 0}],
  "portals": [{"portal_id": "station_to_archives", "from_place_id": "station", "to_place_id": "archives", "is_open": true}],
  "agents": [{
    "agent_id": "rhea", "place_id": "station", "x": 2, "y": 2, "facing": "NORTH",
    "speech": {"text": "The station is quiet.", "event_seq": 183},
    "emotion": {"state": "NEUTRAL", "intensity": 0.0},
    "body": {"energy": 100.0, "hydration": 100.0, "satiety": 100.0, "hygiene": 100.0, "social": 100.0},
    "social_summary": {"visible_relationship_count": 1}
  }],
  "ascii": "[MAP] ...",
  "entities": [], "inventory": [], "events": [], "wakes": []
}
```

`facing` changes on directional movement and a face-only intent. A completed cognition emits speech separately from its proposed world action. `speech` may therefore be present when the action is rejected.

Action events include `payload.from` and `payload.to` (place ID and coordinates). Public `SPEAK {text,target_id?}` is visible to others, while the model's turn narration and user-agent conversation stay private. Addressing a visible agent in the same place updates the relationship, records what the listener heard, and schedules a reply; it does not invoke the model until stepped or started. Emotion state is an observable expression; intensity, needs and relationship details are private. `place.terrain` contains the collision-map rows.

`READ` and `REST` accept `duration_seconds` (1–3600). A user message interrupts the agent's timed activity; after ten quiet minutes it resumes the remaining duration. `agents[].active_action` is null or contains kind, status, elapsed/duration seconds and resume time. Activity deadlines use wall time, including across restart, and reconcile on world reads/commands; pausing the autonomous worker does not cancel them.

## Turns, conversation, and accepted/rejected semantics

The existing `POST /api/agent-turn` stays synchronous and keeps `speech`, `proposed_action`, `accepted`, `outcome`, `wake`, and `state`. `accepted` describes the proposed world action only; it does not describe whether cognition ran successfully.

```json
{
  "speech": "I should wait here.",
  "proposed_action": {"type": "MOVE", "direction": "NORTH"},
  "accepted": false,
  "outcome": "move is not adjacent",
  "turn_event": {"event_seq": 185, "kind": "AGENT_TURN"},
  "wake": {"state": "PENDING", "schedule_id": "sch_..."},
  "state": {"world": {"world_id": "night-country", "version": 12}, "wakes": []}
}
```

For a due wake, scheduler state `SUCCEEDED` means the model turn completed and its result was persisted. It remains `SUCCEEDED` when `accepted` is false; the response/event must include both `accepted` and `outcome`. Provider/runtime failure is `FAILED` with a sanitized `failure_code`, and consumes the configured call budget.

Conversation routes:

- `POST /api/conversations/{agent_id}/messages` with `{"viewer":"rhea","text":"Are you safe?","idempotency_key":"msg-..."}` persists the message and performs one synchronous agent turn, matching the existing manual-turn behavior. The response contains the persisted `message`, `turn`, and latest eight authorized messages in `conversation` (use the paginated GET for full history); retrying the same key does not invoke the model again.
- `GET /api/conversations/{agent_id}?viewer=rhea&after_seq=0` returns authorized messages in sequence order, `next_cursor`, and `has_more`. The owner and `MASTER` can read the full conversation; other participant views are filtered.

## Simulation controls and finite spend

Bounded simulations start paused after process start or restart. `POST /api/simulation/start` requires an explicit finite budget; accepted range is 1–20 model calls per run, and failures consume a call. This legacy route cannot start or resume the persistent loop.

```json
{"model_call_budget": 8}
```

Response: `{"simulation":{"status":"RUNNING","run_id":"run_...","model_call_budget":8,"model_calls_used":0,"budget_remaining":8}}`.

- `POST /api/simulation/pause` persists `PAUSED`, prevents new claims, and allows an already in-flight turn to settle.
- `POST /api/simulation/step` with `{"max_turns":1}` runs at most the requested bounded number of due turns while paused; valid range is 1–2.
- The existing `POST /api/scheduler/queue-demo` and `/api/scheduler/run-due` remain available for explicit demonstrations.
- `GET /api/state` reports current run status, remaining budget, wall/simulation time, and active action progress.

## Persistent resident loop

All routes are scoped to the current world. Prefix mutations with `/api/v1/operator/daemon/` and send JSON with an operator bearer or paired operator session.

| POST command | Body | Effect |
|---|---|---|
| `start` | `{}` or `{"min_rest_seconds":300,"max_rest_seconds":1800}` | New run. One initial wake per resident, no call limit. Integer bounds: 1–86400 s. |
| `pause`, `resume` | `{}` | Suspend admission / continue the same run and counters. |
| `stop` | `{}` | End the run and cancel its future wakes; manual jobs are independent. |
| `importance` | `{"agent_id":"mara","tier":"supporting"}` | Persist allocation for the next turn. |

The default 5–30 minute range splits into tier bands: core (5–15 min), supporting (10–25 min) and background (20–30 min). A model's `next_wake_seconds` (or legacy minutes) is clamped to its band. Earliest due runs first so a slow model cannot permanently starve a background resident; ties use tier priority. Rest starts from the completed turn, not the beginning of the provider call. A failed attempt is terminal but gets a new wake after the tier's maximum delay. Directed speech is remembered for the listener's own turn rather than spinning up another daemon chain.

`GET /api/simulation/status` returns the run, allocated rest ranges, priorities, estimated token budgets, and per-resident checkpoint counts, not prompts or summaries. Paused/stopped state survives restarts; a running daemon resumes only after socket bind with a configured model and an open admission circuit. Run one server process per save. No catch-up burst for missed intervals. Restored backups keep the circuit paused.

### Context checkpoints

Following [Pi's compaction design](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md), each agent has its own append-only transcript and checkpoint boundaries. SQLite stores the actual system/user prompts, model decisions, and linked authoritative events separately from prompt-sized turn projections. Before each new model decision, the runtime estimates the projected history cost. At the tier's history threshold, it folds the older prefix into a structured checkpoint carrying forward the prior goal, next step, model-authored takeaways, observed state, progress and references. The newest whole turn projection always survives. The checkpoint builder is deterministic and needs no separate provider call; histories predating this feature remain in their original event, memory and conversation tables.

The model receives that historical summary plus chronological recent turns under a hard **estimated** input budget, not a provider billing count. If a long request leaves little room, only the prompt copy excerpts narrative text and limits older references; it never shortens a reference ID or rewrites the stored turn or checkpoint. Fresh world state still decides what can happen. The last manifest records projected history and total prompt estimates.

| Endpoint | Access | Returns |
|---|---|---|
| `GET /api/context?viewer=rhea` | Local observation | Allocation, checkpoint boundary/trigger, token and turn counts |
| `GET /api/v1/context/rhea` | Rhea or operator | Same metrics plus private summary and projected tail |
| `POST /api/v1/context/rhea/compact` with `{}` | Rhea or operator | Manual checkpoint; no-op if fewer than two recent turns |

## Polling and SSE event cursor

`GET /api/events?viewer=rhea&after_seq=180&limit=50` extends the current `{"events":[...]}` response with `next_cursor` and `has_more`. New polling endpoint: `GET /api/updates?viewer=rhea&after_seq=180&wait_ms=5000` (`wait_ms` is clamped to 0–25,000). Streaming endpoint: `GET /api/stream?viewer=rhea&after_seq=180` sends SSE `event: update` frames with the same payload shape.

```json
{
  "viewer": "rhea",
  "events": [{
    "event_seq": 184, "event_id": "evt_...", "world_id": "night-country",
    "kind": "AGENT_TURN", "actor_id": "rhea", "visibility": "OWNER_ONLY",
    "created_at": "2026-07-23T12:00:00Z",
    "payload": {"speech": "The station is quiet.", "proposed_action": {"type": "WAIT"}, "accepted": true, "outcome": "waited"}
  }],
  "next_cursor": 190,
  "has_more": false,
  "world_version": 12
}
```

The cursor is the greatest global event sequence scanned, **not** the last visible event. The server advances it across filtered rows and returns all visible events found in each scanned page. Clients must send `next_cursor` on the next poll/reconnect. This permits hidden events to remain hidden without causing later visible events to be skipped. Every poll, stream, and event request carries `viewer`; each connection keeps that viewer's filtered stream.

## Memory and context

`GET /api/memory?viewer=rhea&query=the%20archives&limit=10&token_budget=1200` returns only memory owned by the viewer or explicitly public to them:

```json
{
  "viewer": "rhea", "world_version": 12,
  "items": [{"memory_id":"mem_...","layer":"EPISODIC","text":"...","source_event_seq":184,"source_event_id":"evt_...","trust_class":"WORLD_EVENT","visibility":"OWNER"}],
  "context_manifest": {"token_budget":1200,"tokens_estimated":310,"included_memory_ids":["mem_..."],"omitted_count":2}
}
```

`viewer` is mandatory for memory reads. Memory and retrieval are evidence/context only: current location, inventory, portal state, permissions, and action outcomes always come from the authoritative world engine. SQLite source-linked records are authoritative; an optional LightRAG-compatible adapter is a rebuildable projection, not the source of truth. No real LightRAG integration is claimed by this contract.

- Each turn stores a bounded working continuation (last eight per agent) and a source-linked episode. Every four episodes, a deterministic reflection extracts distinct observed outcomes into semantic memory. Manual reflection: `POST /api/memory/reflect {"viewer":"rhea","source_cursor":184}`.
- `layer=WORKING|EPISODIC|SEMANTIC|REFLECTION|DURABLE` narrows retrieval. The deterministic keyword/bigram index can be rebuilt from source rows via `POST /api/memory/rebuild {"viewer":"keeper"}`. No external index, embeddings or extra model calls are required.
- `last_turn_manifest` reports the actual prompt's world revision, event cursor, included memory IDs, omissions and estimated tokens (not provider billing). The compiler reserves room for current world/self and player input before adding conversation and recalled evidence.
- `GET /api/memory/notebook?viewer=rhea&owner=rhea` returns a read-only bundle of Markdown strings in `files`: a short `MEMORY.md` index, layer topics, and source/date-tagged entries with wiki links. It projects the latest 100 authorized entries (`truncated` signals more); SQLite remains authoritative. Format reference: [Agent Memory Repo specification](https://github.com/AgentMemoryRepo/agentmemoryrepo/blob/main/SPEC.md). Nothing is pushed to Git.

## Guarded world growth

- `POST /api/world/growth/requests` accepts `{"viewer":"rhea","origin_place_id":"station","requested_depth":1,"max_new_places":2,"reason":"find a way out","idempotency_key":"growth-..."}`. It records a bounded request; it does not directly mutate the place tree or invoke a model without an active run budget.
- `GET /api/world/growth/requests?viewer=rhea&after_seq=0` returns only requests visible to the viewer and a cursor.
- `POST /api/world/growth/requests/{request_id}/approve` is `MASTER`-only and budget-gated. Approval rechecks place-count/depth policy, uniqueness, tree acyclicity, reachability, and required portal links in one transaction. Rejection records a terminal request state. The single local server is not an authenticated multi-user service.
- Approval body: `{"viewer":"keeper","place":{"place_id":"grove","name":"Grove","description":"Mossy floor","width":5,"height":3,"terrain":["#####","#...#","#####"]}}`. One approval creates one child, with a global limit of 12 places and four edges from the root. No model call is made. To decline, post `{"viewer":"keeper"}` to the request's `/reject` route.
