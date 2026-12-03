from __future__ import annotations

import sqlite3
import html
from datetime import datetime, timezone
from uuid import uuid4
import json
from .context import cost, terms
from .errors import ActionRejected


class MemoryRules:
    def memory_notebook(self, viewer_id: str, owner_id: str) -> dict:
        """Read-only Agent Memory Repo-style Markdown projection, never a Git push."""
        with self._lock:
            viewer = self._agent_row("night-country", viewer_id)
            self._agent_row("night-country", owner_id)
            rows = self._db.execute(
                """SELECT * FROM memory_items WHERE owner_id=?
                AND (visibility='PUBLIC' OR owner_id=? OR ?='MASTER') ORDER BY rowid DESC LIMIT 101""",
                (owner_id, viewer_id, viewer["role"]),
            ).fetchall()
            entries = {r["memory_id"]: r for r in rows[:100]}
            files = {}
            topics = {}
            for key, row in entries.items():
                topic = row["layer"].lower()
                topics.setdefault(topic, []).append(f"- [[entries/{key}]]")
                # Escape entry text so it cannot forge links, metadata or headings.
                body = (
                    html.escape(" ".join(row["text"].split()))
                    .replace("[", "&#91;")
                    .replace("]", "&#93;")
                )
                sources = [
                    f"[[entries/{item}]]"
                    for item in json.loads(row["provenance_json"])
                    if item in entries
                ]
                source = (
                    row["source_event_id"] or ", ".join(sources) or "agent reflection"
                )
                files[f"entries/{key}.md"] = (
                    f"- {body} [source: {source}; added: {row['created_at'][:10]}]\n"
                )
            for topic, links in topics.items():
                files[f"topics/{topic}.md"] = (
                    f"# {topic.title()}\n\n" + "\n".join(links) + "\n"
                )
            files["MEMORY.md"] = f"# Memory: {owner_id}\n\n## Index\n" + "".join(
                f"- [[topics/{topic}]]\n" for topic in sorted(topics)
            )
            return {
                "owner_id": owner_id,
                "entrypoint": "MEMORY.md",
                "files": files,
                "truncated": len(rows) > 100,
            }

    def store_memory(
        self,
        *,
        owner_id: str,
        text: str,
        layer: str,
        idempotency_key: str,
        source_event_id: str | None = None,
        source_cursor: int | None = None,
        provenance: list[str] | None = None,
        visibility: str = "OWNER",
    ) -> dict[str, object]:
        if not text.strip() or len(text) > 4000:
            raise ActionRejected("memory text must be between 1 and 4,000 characters")
        if layer not in {"WORKING", "EPISODIC", "SEMANTIC", "REFLECTION", "DURABLE"}:
            raise ActionRejected("unsupported memory layer")
        if visibility not in {"OWNER", "PUBLIC"}:
            raise ActionRejected("unsupported memory visibility")
        with self._transaction():
            self._agent_row("night-country", owner_id)
            existing = self._db.execute(
                "SELECT * FROM memory_items WHERE owner_id=? AND idempotency_key=?",
                (owner_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["layer"] != layer
                    or existing["text"] != text.strip()
                    or existing["source_event_id"] != source_event_id
                ):
                    raise ActionRejected(
                        "memory idempotency key reused for different content"
                    )
                return self._memory_json(existing)
            if source_event_id is not None:
                source = self._db.execute(
                    "SELECT * FROM world_events WHERE event_id=? AND world_id='night-country'",
                    (source_event_id,),
                ).fetchone()
                if source is None:
                    raise ActionRejected("memory source event does not exist")
                if source["visibility"] != "PUBLIC" and (
                    visibility == "PUBLIC"
                    or (
                        source["actor_id"] != owner_id
                        and self._agent_row("night-country", owner_id)["role"]
                        != "MASTER"
                    )
                ):
                    raise ActionRejected("memory cannot widen source visibility")
                source_cursor = int(source["event_seq"])
            self._db.execute(
                """INSERT INTO memory_items
                   (memory_id,owner_id,layer,text,source_event_id,source_cursor,provenance_json,
                    trust_class,visibility,idempotency_key,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    f"mem_{uuid4().hex}",
                    owner_id,
                    layer,
                    text.strip(),
                    source_event_id,
                    source_cursor,
                    json.dumps(
                        provenance or ([source_event_id] if source_event_id else [])
                    ),
                    "WORLD_EVENT" if source_event_id else "AGENT_REFLECTION",
                    visibility,
                    idempotency_key,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            row = self._db.execute(
                "SELECT * FROM memory_items WHERE owner_id=? AND idempotency_key=?",
                (owner_id, idempotency_key),
            ).fetchone()
            self._index_memory(row)
            if layer == "WORKING":
                self._db.execute(
                    """DELETE FROM memory_items WHERE owner_id=? AND layer='WORKING'
                    AND rowid NOT IN (SELECT rowid FROM memory_items WHERE owner_id=? AND layer='WORKING'
                                      ORDER BY source_cursor DESC, rowid DESC LIMIT 8)""",
                    (owner_id, owner_id),
                )
            return self._memory_json(row)

    def recall_memory(
        self,
        viewer_id: str,
        query: str = "",
        *,
        limit: int = 10,
        token_budget: int = 1200,
        layer: str | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ActionRejected("memory limit must be between 1 and 50")
        if isinstance(token_budget, bool) or not 1 <= token_budget <= 4000:
            raise ActionRejected("memory token budget must be between 1 and 4,000")
        with self._lock:
            viewer = self._agent_row("night-country", viewer_id)
            words = sorted(terms(query[:2000]))[:64]
            access = "(m.owner_id=? OR m.visibility='PUBLIC' OR ?='MASTER') AND (? IS NULL OR m.layer=?)"
            params = [viewer_id, viewer["role"], layer, layer]
            if words:
                marks = ",".join("?" for _ in words)
                ranked = self._db.execute(
                    f"""SELECT m.* FROM memory_terms t JOIN memory_items m USING(memory_id)
                    WHERE t.term IN ({marks}) AND {access} GROUP BY m.memory_id
                    ORDER BY COUNT(*) DESC,m.rowid DESC LIMIT 500""",
                    [*words, *params],
                ).fetchall()
            else:
                ranked = self._db.execute(
                    f"SELECT m.* FROM memory_items m WHERE {access} ORDER BY m.rowid DESC LIMIT 500",
                    params,
                ).fetchall()
            selected: list[dict[str, object]] = []
            used_tokens = 0
            for row in ranked:
                item = self._memory_json(row)
                item_tokens = cost(item["text"])
                if used_tokens + item_tokens > token_budget:
                    continue
                selected.append(item)
                used_tokens += item_tokens
                if len(selected) >= limit:
                    break
            version = self._db.execute(
                "SELECT version FROM worlds WHERE world_id='night-country'"
            ).fetchone()
            return {
                "viewer": viewer_id,
                "world_version": int(version["version"]),
                "items": selected,
                "context_manifest": {
                    "token_budget": token_budget,
                    "tokens_estimated": used_tokens,
                    "included_memory_ids": [item["memory_id"] for item in selected],
                    "omitted_count": max(0, len(ranked) - len(selected)),
                },
            }

    def _index_memory(self, row):
        self._db.executemany(
            "INSERT OR IGNORE INTO memory_terms(memory_id,term) VALUES (?,?)",
            [(row["memory_id"], word) for word in terms(row["text"])],
        )

    def rebuild_memory_index(self, viewer_id: str) -> int:
        with self._transaction():
            if self._agent_row("night-country", viewer_id)["role"] != "MASTER":
                raise ActionRejected("only MASTER may rebuild the memory index")
            self._db.execute("DELETE FROM memory_terms")
            count = 0
            for row in self._db.execute("SELECT memory_id,text FROM memory_items"):
                self._index_memory(row)
                count += 1
            return count

    def reflect_if_due(self, owner_id, cursor):
        with self._lock:
            pending = self._db.execute(
                """SELECT COUNT(*) FROM memory_items WHERE owner_id=?
                AND layer='EPISODIC' AND source_cursor<=? AND source_cursor>(
                    SELECT COALESCE(MAX(source_cursor),0) FROM memory_items WHERE owner_id=? AND layer='REFLECTION')""",
                (owner_id, cursor, owner_id),
            ).fetchone()[0]
        if pending >= 4:
            self.reflect_memory(owner_id, cursor)

    def reflect_memory(self, owner_id: str, source_cursor: int) -> dict[str, object]:
        if isinstance(source_cursor, bool) or source_cursor < 0:
            raise ActionRejected("source_cursor must be a non-negative integer")
        with self._lock:
            self._agent_row("night-country", owner_id)
            current = self._db.execute(
                "SELECT COALESCE(MAX(event_seq),0) FROM world_events"
            ).fetchone()[0]
            if source_cursor > current:
                raise ActionRejected("reflection cursor is ahead of the event log")
            rows = self._db.execute(
                """SELECT * FROM memory_items WHERE owner_id=? AND layer='EPISODIC'
                   AND source_cursor<=? ORDER BY source_cursor DESC LIMIT 5""",
                (owner_id, source_cursor),
            ).fetchall()
        if not rows:
            raise ActionRejected("there are no episodes to reflect on")
        text = "Recent experiences:\n" + "\n".join(
            f"- {str(row['text'])[:300]}" for row in rows
        )
        reflection = self.store_memory(
            owner_id=owner_id,
            text=text[:4000],
            layer="REFLECTION",
            idempotency_key=f"reflection:{source_cursor}",
            source_cursor=source_cursor,
            provenance=[str(row["memory_id"]) for row in rows],
        )
        # Persist a compact, evidence-linked takeaway apart from verbatim episodes.
        outcomes = list(
            dict.fromkeys(
                str(row["text"]).rsplit("Outcome: ", 1)[-1][:160] for row in rows
            )
        )
        self.store_memory(
            owner_id=owner_id,
            layer="SEMANTIC",
            text="Previously observed outcomes (not current facts): "
            + "; ".join(outcomes),
            source_cursor=source_cursor,
            provenance=[reflection["memory_id"]],
            idempotency_key=f"semantic:{source_cursor}",
        )
        return reflection

    def cognition_checkpoint(self, key: str):
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM cognition_runs WHERE run_key=?", (key,)
            ).fetchone()
            return dict(row) if row else None

    def checkpoint_decision(
        self, key, agent_id, version, completion, manifest, started_at, *, inputs=None
    ):
        # Persist model output BEFORE applying any world effect. A reclaimed wake
        # replays this decision with the same action key and observation revision.
        with self._transaction():
            self._db.execute(
                """INSERT INTO cognition_runs VALUES (?,?,?,?,?,?) ON CONFLICT(run_key) DO UPDATE SET
                completion=excluded.completion WHERE cognition_runs.completion='null' AND excluded.completion!='null'""",
                (
                    key,
                    agent_id,
                    version,
                    json.dumps(completion),
                    json.dumps(manifest),
                    started_at,
                ),
            )
            if inputs is not None:
                self._db.execute(
                    "INSERT OR IGNORE INTO session_inputs VALUES (?,?,?,?)", (key, *inputs)
                )
            return self.cognition_checkpoint(key)

    def latest_context(self, viewer_id):
        with self._lock:
            self._agent_row("night-country", viewer_id)
            row = self._db.execute(
                "SELECT manifest FROM cognition_runs WHERE agent_id=? ORDER BY rowid DESC LIMIT 1",
                (viewer_id,),
            ).fetchone()
            return json.loads(row["manifest"]) if row else None

    @staticmethod
    def _memory_json(row: sqlite3.Row) -> dict[str, object]:
        return {
            "memory_id": str(row["memory_id"]),
            "owner_id": str(row["owner_id"]),
            "layer": str(row["layer"]),
            "text": str(row["text"]),
            "source_event_id": row["source_event_id"],
            "source_event_seq": row["source_cursor"],
            "provenance": json.loads(row["provenance_json"]),
            "trust_class": str(row["trust_class"]),
            "visibility": str(row["visibility"]),
            "created_at": str(row["created_at"]),
        }
