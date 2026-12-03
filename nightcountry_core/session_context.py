"""Append-only context checkpoints. The archive stays on disk; only the projection is folded."""

import json

from .context import compact, cost
from .allocation import allocation, TIERS


RECENT_TOKENS = 560
WAKE_REQUEST = "Your persisted wake is due. Check your current observation and take one thoughtful step."


def _recent(values, limit):
    return list(dict.fromkeys(reversed(values)))[:limit][::-1]


def fold(previous, turns):
    summary = dict(previous or {"goal": "Observe the world and choose a next step."})
    for t in turns:
        if t["goal"]:
            summary["goal"] = t["goal"]
        summary["last_observation"] = t["state"]
        if t.get("next_step"):
            summary["next_step"] = t["next_step"]
        if t.get("takeaway"):
            notes = [
                n for n in summary.get("takeaways", []) if n["note"] != t["takeaway"]
            ]
            summary["takeaways"] = (
                notes + [{"note": t["takeaway"], "event": t["event"]}]
            )[-4:]
        summary["progress"] = (
            summary.get("progress", [])
            + [
                {
                    "event": t["event"],
                    "action": t["action"],
                    "arguments": t.get("arguments", {}),
                    "accepted": t["accepted"],
                    "outcome": t["outcome"][:140],
                    "said": t["speech"][:100],
                }
            ]
        )[-4:]
        for key in ("entity_refs", "memory_refs"):
            summary[key] = _recent(summary.get(key, []) + t[key], 8)
    return summary


class SessionContext:
    def importance(self, owner):
        with self._lock:
            row = self._db.execute(
                "SELECT tier FROM agent_compute WHERE agent_id=?", (owner,)
            ).fetchone()
            return row["tier"] if row else "supporting"

    def set_importance(self, owner, tier, *, only_missing=False):
        if not isinstance(tier, str) or tier not in TIERS:
            raise ValueError("tier must be core, supporting or background")
        with self._transaction():
            self._agent_row("night-country", owner)
            self._db.execute(
                "INSERT INTO agent_compute VALUES (?,?) ON CONFLICT(agent_id) "
                + (
                    "DO NOTHING" if only_missing else "DO UPDATE SET tier=excluded.tier"
                ),
                (owner, tier),
            )

    def append_session_turn(self, owner, run_key, turn):
        with self._transaction():
            self._db.execute(
                """INSERT INTO session_turns(agent_id,run_key,turn) VALUES (?,?,?)
                   ON CONFLICT(run_key) DO NOTHING""",
                (owner, run_key, compact(turn)),
            )

    def session_projection(self, owner, *, prepare=False, manual=False):
        """Fold whole turns since the latest cut; never rewrite turns or previous summaries."""
        with self._transaction() if prepare or manual else self._lock:
            self._agent_row("night-country", owner)
            threshold = allocation(self.importance(owner))["threshold_tokens"]
            checkpoint = self._db.execute(
                "SELECT * FROM context_checkpoints WHERE agent_id=? ORDER BY through_seq DESC LIMIT 1",
                (owner,),
            ).fetchone()
            through = checkpoint["through_seq"] if checkpoint else 0
            covered = checkpoint["covered"] if checkpoint else 0
            summary = json.loads(checkpoint["summary"]) if checkpoint else None
            last_trigger = checkpoint["reason"] if checkpoint else None
            tokens_before = checkpoint["tokens_before"] if checkpoint else None
            rows = self._db.execute(
                "SELECT seq,turn FROM session_turns WHERE agent_id=? AND seq>? ORDER BY seq",
                (owner, through),
            ).fetchall()
            tail = [json.loads(row["turn"]) for row in rows]
            before = cost(compact([summary, tail]))
            if len(tail) > 1 and (manual or prepare and before > threshold):
                cut = len(tail) - 1
                kept = cost(rows[cut]["turn"])
                while (
                    cut > 1
                    and (size := cost(rows[cut - 1]["turn"])) + kept <= RECENT_TOKENS
                ):
                    cut -= 1
                    kept += size
                summary = fold(summary, tail[:cut])
                last_trigger = "manual" if manual else "threshold"
                tokens_before = before
                through, covered = rows[cut - 1]["seq"], covered + cut
                tail = tail[cut:]
                self._db.execute(
                    """INSERT INTO context_checkpoints(agent_id,through_seq,covered,summary,tokens_before,reason)
                       VALUES (?,?,?,?,?,?)""",
                    (owner, through, covered, compact(summary), before, last_trigger),
                )
            return {
                "summary": summary,
                "recent_turns": tail,
                "through_seq": through,
                "summarized_turns": covered,
                "history_turns": covered + len(tail),
                "history_tokens_estimated": cost(compact([summary, tail])),
                "threshold_tokens": threshold,
                "last_trigger": last_trigger,
                "tokens_before_checkpoint": tokens_before,
            }
