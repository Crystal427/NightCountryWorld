# Local control API (M4/M6)

All paths below are relative to `/api/v1/`. The original world and simulation API is unchanged; it still selects a local perspective by viewer ID. **Do not expose it to untrusted clients.** This control API uses a separate bearer identity and never accepts an agent ID from the model. Credentials belong on the backend, not in frontend code or URLs.

## Access and tools

Set `NIGHT_COUNTRY_OPERATOR_TOKEN` to a randomly generated secret (at least 24 characters) in the server environment. Without it new installations have no privileged access. Use `Authorization: Bearer <token>` and JSON bodies. Do not log token responses.

| Method and route | Identity | Body or response |
|---|---|---|
| GET health | public | `{status:"ready",api_version:"1"}` after a database read |
| POST operator/tokens | operator | `{subject:"rhea",ttl_seconds:3600}` → short-lived token, returned once; rotation invalidates previous tokens |
| POST operator/grants | operator | `{subject:"rhea",capability:"knowledge.read",ttl_seconds:3600}`; zero revokes |
| GET tools | participant | `{tools:[{tool_id,version,capability,effect_class,arguments}]}` filtered to current grants |
| POST tools/invoke | participant | `{tool_id,arguments,idempotency_key}` → `{run_id,kind,result}` |
| POST tools/plan | participant | `{request,idempotency_key}`; one GLM call selects at most one granted local read tool |
| GET plugins | operator | `{catalog:[{manifest,recipe}],installed,enabled_for}` |
| POST operator/plugins/install | operator | Pass one catalog entry; initially disabled, no arbitrary imports, scripts or downloads |
| POST operator/plugins/enable | operator | `{subject:"rhea"}`, one canary agent; enabling does **not** grant capabilities |
| POST operator/plugins/promote, rollback | operator | `{}`; expand a canary to granted participants, or restore its original scope |
| POST operator/plugins/disable, remove | operator | `{}`; disable before removal |

| Tool | Grant | Arguments |
|---|---|---|
| world.observe | world.observe | `{}` |
| knowledge.query | knowledge.read | `{query,limit?}`: bundled source notes |
| public.metadata | public.metadata | `{query,limit?}`: optional fixed-origin Crossref metadata broker |
| research.report | research.synthesize + knowledge.read + enabled plugin | `{query,limit?,provider?}`: installed (default) or crossref (also needs public.metadata) |
| artifacts.read | artifacts.read | `{id}`: immutable report by opaque owner-scoped ID, **not a host path** |
| notes.write | notes.write | `{name,text}`: immutable private note, plain .md/.txt basename, at most 2,000 characters, no host file access |

The broker is off unless `NIGHT_COUNTRY_PUBLIC_RESEARCH=1`. It makes one TLS request to a fixed Crossref endpoint, never follows a redirect or fetches a result URL, and labels metadata as metadata. A report uses at most three immutable source snapshots and one GLM synthesis call. It contains `summary`, `artifact_id`, and `citations` with source IDs, URLs, excerpts, hashes and retrieval times. Empty evidence or an unknown citation fails the run. Source content cannot dispatch tools. `model.plan` is a separate grant. Model jobs are capped at six per operation/agent/hour and all jobs share a four-in-flight cap.

## Evolution

1. Grant `evolution.propose` to the participant. POST `evolution/propose` with `{candidate:{style:"observant",wake_minutes:12},idempotency_key}`, or `evolution/generate` with `{goal,idempotency_key}` for one GLM-generated candidate. Neither modifies live policy.
2. GET `evolution/{id}` (owner or operator) for prior value, base revision, candidate, state and shadow report. GET `policy` for the caller's active policy.
3. Operator POSTs `operator/evolution/{id}/{review|approve|apply}`, sequentially, each with `{}`. Review compares old and candidate routines against disposable SQLite fixture worlds; it checks legal actions, visibility and a wake-rate bound. It is not an LLM quality benchmark. Apply checks the original revision and activates a single-agent, 24-hour canary.
4. The turn manifest pins the active routine revision. Two distinct rejected actions trigger rollback. After three samples and at least 80% acceptance, the operator may `promote`. `reject` before deployment or `rollback` the current canary/promoted revision. Expiry restores the prior policy on its next use. Nothing rewrites persona, grants, code, world events or inventory.

Styles are reviewed hints (`balanced`, `observant`, `sociable`); default wake intervals are 5–30 minutes and never override hard spend limits. A rollback is a **new revision**, not deletion of history.

## Operations and limits

GET `trace?after_seq=0` for a cursor-ordered metadata-only audit, private to each participant; the operator sees all. GET `metrics` (operator) for job totals, denials, recent p95 duration, pending wakes, simulation budget and circuit state. POST `operator/circuit` with `{paused:true}` to close admission to new work. In-flight calls are not forcibly cancelled.

The runtime uses one server process per database. Failed or interrupted model operations cannot run again under the same key; grant checks precede cache replay. Errors use 401 for invalid tokens, 403 for missing grants, 409 for stale revisions/state, 422 for failed evidence/policy validation, and 429 for budgets. Request bodies, tokens and model prompts are not copied into the audit.

GET `trace/{run_id}` links a planner run to its tool run, a research run to its artifact, or an evolver run to its proposal. GET `trace/{proposal_id}` lists sampled cognition turn event IDs and acceptance, not private prompt content. Both require owner or operator identity.

This implementation ships a **data-only, digest-checked plugin recipe**, not a Python or shell sandbox. No arbitrary code, URL fetch, host filesystem API, code migration or production deployment is supported. Networked multi-user authentication for the legacy API and a real-time multiweek production soak remain outside this local backend.

**Backup drill:** run `python3 -m nightcountry_core.backup CURRENT_DB NEW_BACKUP` to take an online SQLite snapshot; save the printed SHA-256 separately. Use `python3 -m nightcountry_core.backup NEW_BACKUP NEW_DB --restore-sha256 EXPECTED_HASH` to verify and restore to a fresh path. Restore invalidates participant tokens and pauses model calls; reissue tokens, inspect the world, then explicitly reopen the circuit. Backups contain private participant data; both commands create mode-0600 files and refuse to overwrite anything.
