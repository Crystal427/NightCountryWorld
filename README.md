# Night Country World

A runnable, local-first backend for a persistent multi-agent world. It combines authoritative world state, rule-checked actions, append-only events/outbox, a deterministic ASCII projection, a persisted wake scheduler and GLM-powered participant turns.

The runtime follows KohakuTerrarium's separation of concerns: each participant has its own persona and model-driven turn runner; the world engine owns topology, state, permissions, and action outcomes and does not call an LLM itself.

## Run it

Requirements: Python 3.10+ (standard library only).

```bash
export GLM_API_KEY="paste-your-GLM-Coding-Plan-key-here"
export GLM_BASE_URL="https://open.bigmodel.cn/api/coding/paas/v4"
export GLM_MODEL="glm-5.4"
python3 -m nightcountry_core --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. The world demo also runs without an API key; GLM agent turns remain disabled until `GLM_API_KEY` is present in the server process environment. The key is never sent to the browser, written to the database, or included in logs. The database defaults to `data/night_country.sqlite3` and is ignored by Git; use `--db path/to/world.sqlite3` to choose another local file.

The unauthenticated server accepts loopback binds only (`127.0.0.1`, `localhost`, or `::1`). Do not forward it publicly without an authenticating proxy.

## Try the vertical slice

In **Live Town → Town Commons**, inspect local groups and their signed plans,
read the place noticeboard, or see what residents built. The [community action guide](docs/community.md)
includes a five-turn GLM festival demo that creates a new, replayable Lanternflower save.

The **Field Inspector** and **Agents & Layered Memory → Character sheet** show the selected resident’s
crowns, attributes, quest journal and recent wallet entries. Try “Buy one travel ration” at The Last Stop,
or ask a resident to post a funded commission. See the [economy and quest rules](docs/economy.md).

- Choose Rhea or Mara to change the participant observation.
- Use the directional controls to propose one-step movement; the world rules reject walls, non-adjacent moves, and stale revisions.
- Ask an agent to inspect the station, take the mug, or travel to the lower archives. Its observation is visibility-filtered, and every proposed action is validated by the engine before it changes state.
- Inspect the deterministic ASCII view, inventory, event timeline, world revision, and the persisted next wake.
- Use a manual step for up to two wakes, a bounded run for a fixed budget, or **Evolver & Ops → Start persistent loop** for recurring calls until stopped. New saves do not spend automatically.

## Autonomous simulation and memory

The [backend API guide](docs/backend-api.md) covers runtime controls, viewer-filtered SSE, timed actions, speech, reviewed place growth, layered memory and linked Markdown notebooks. With the local server running, opt in to **one** bounded autonomous turn:

```bash
curl -s -H 'Content-Type: application/json' -d '{"model_call_budget":1}' http://127.0.0.1:8000/api/simulation/start
curl -s 'http://127.0.0.1:8000/api/state?viewer=rhea'
```

## Tests

### Keeping a world alive

With a model configured, pair an operator session in **Evolver & Ops**, choose rest bounds, and start the resident loop. It persists across browser closes and server restarts. Pause preserves the run and its due times; stop ends it. Either lets one already-admitted turn finish. The operator circuit still overrides the loop. With the circuit closed to model calls or a missing key, recovery stays paused.

Each resident has a compute tier. Core residents wake sooner and have more context than background residents; all located participants keep their own turn history. **Agents & Layered Memory → Session context** shows the allocation, last prompt estimate and compaction status. A paired resident or operator can inspect the private checkpoint and compact older turns without a model call. See the [daemon API](docs/backend-api.md#persistent-resident-loop).

For one real daemon turn on a disposable compacted save, supply `GLM_API_KEY` in the environment and run `NIGHT_COUNTRY_LIVE_DAEMON=1 python3 -m unittest discover -s tests -p test_resident_loop_live.py -v`. No real world save or long-running loop is left behind.

The [tool, research and evolution API guide](docs/control-api.md) documents optional scoped tools, cited research, disabled-by-default plugins, reviewed per-agent routine canaries, metrics, and snapshot recovery. These operator features are backend-only. Set `NIGHT_COUNTRY_LIVE_M46=1` with your existing GLM configuration to include the four-call tool planning, evidence synthesis, candidate generation and canary turn test.

```bash
python3 -m unittest discover -s tests -v
```

The local suite uses only the Python standard library and includes transaction, visibility, persistence, scheduling, HTTP, and GLM request-shape coverage. If `GLM_API_KEY` is set in the test process, the suite also makes one real request to the configured GLM endpoint using `glm-5.4`; it skips that live check otherwise. Set `NIGHT_COUNTRY_LIVE_M23=1` as well to exercise a real HTTP conversation and a one-call autonomous run (two additional model calls). Provide credentials via the environment, never in test files or command output.

## First-version boundaries

SQLite is the authoritative store for this single local world; accepted actions increment a revision and atomically append a world event plus outbox row. The delivered slice includes places and portals, participants, item containers/inventories, role-filtered observation, and durable wake scheduling. Research is a bounded source broker, not a general browsing agent; plugins run reviewed declarative recipes, not third-party Python. Distributed event dispatch, external GraphRAG, multi-user hosting and production load certification are not included.

GLM configuration is environment-based:

| Variable | Default |
|---|---|
| `GLM_API_KEY` | unset (agent turns disabled) |
| `GLM_BASE_URL` | `https://open.bigmodel.cn/api/coding/paas/v4` |
| `GLM_MODEL` | `glm-5.4` |

### Two world saves, one workspace

Run `python3 -m nightcountry_core --db data/station.sqlite3` and open the address printed at startup. The sidebar switches between **The Last Stop** and **Lanternflower Town / 灯花还未升起** (10 places, 7 residents). Each URL chooses one save, including its own events, notebooks, schedules, studio templates and control ledger. Switching does not terminate a bounded run; use **Pause** to stop one. Use `--lanternflower-db PATH` for an existing Lanternflower save or `--single-world` for one legacy save. Unprefixed API routes still address the first save. The listener only accepts its loopback authority; behind an authenticated reverse proxy, configure its exact authority with `--trusted-host` (repeatable).

The five pages share the same authority. Creator templates are library assets, not live map edits. The novel town's decorative tiles come from the authored pack; entity positions, visibility, collisions and traversal come from SQLite.

**Tools / Ops access:** anonymous users can see health, not protected manifests, research, policies, metrics or release gates. Observing a resident is not a login. To connect the UI, an authorized local client sends an empty JSON object to `POST /worlds/{world}/api/v1/session/pair` with its existing bearer in the Authorization header, then supplies the single-use, two-minute pairing code to that world's access panel. Never paste the actual bearer into the browser. The 15-minute session uses a Secure, HttpOnly cookie, rechecks grants on every call, and cannot issue tokens or grants. Use HTTPS or a loopback browser origin. See [Control API](docs/control-api.md) for participant grants and operator setup.

Run the integrated checks:
```sh
python3 -m unittest discover -s tests -v
python3 -m unittest examples.novel_world.test_pack -v
node --test tests/*.test.cjs
```
