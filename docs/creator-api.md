# World Creator

Open **World Creator** in the local workspace. Start from the reading room, ask the planner to draft a room, or edit blueprint JSON. Switching between SVG and snapshot does not run a model. Plan and review are explicit, single-call commands; there are no background iterations.

## Source and projections

SQLite stores the blueprint: a name, a rectangular terrain grid (`#` wall, `.` floor) and entities with a unique ID, kind, label and zero-based coordinates. One renderer paints this data as a semantic SVG (each entity has a `data-entity-id`) and a matching RGB PNG. Neither projection is editable world state. Agent labels are escaped, not interpreted as markup.

Image review sends that same PNG, its digest, the blueprint and geometry findings to the configured model. If the endpoint rejects images, no review is recorded. **Tile grid** is an explicit text-only review, not a claim of pixel inspection. Review mode, verdict, model, blueprint revision, and snapshot digest stay on the review. Geometry independently checks wall/footprint conflicts and four-neighbor connectivity from the spawn with furniture blocking movement.

## Local JSON API

- `GET /api/creator/templates` returns the latest 100 templates and a starter preview.
- `POST /api/creator/templates` creates a draft from `blueprint`; `POST /api/creator/templates/plan` creates one from a `brief`.
- `GET /api/creator/templates/{id}` returns the blueprint, version, SVG, PNG data URL, checks and current review.
- `POST /api/creator/templates/{id}/{save|plan|review|approve|publish}` edits or advances the draft. Supply the current `revision`; save takes a blueprint, plan takes a brief, and review takes `mode: "image" | "grid"`.
- Every POST requires a fresh `idempotency_key` per user command. Replaying a successful command returns its original result. Requests against stale revisions conflict. Review results may not overwrite a concurrent edit.
- New revisions clear review and approval. A passing review and clean geometry are required for approval; only an approved revision can be published. Published templates are immutable **library assets**, not live places. Creating a live place remains a separate world-engine operation.

The other pages use the existing viewer-scoped M2/M3 APIs and optional same-origin M4/M6 control routes. A viewer selection does not authenticate a control request. This UI neither requests nor stores operator tokens; protected controls require a deployment that supplies the proper server-side identity. Missing routes and missing grants are shown explicitly. The built-in server is for trusted local use.
