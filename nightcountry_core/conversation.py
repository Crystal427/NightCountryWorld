from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from .errors import ActionRejected


class ConversationRules:
    def append_conversation_message(
        self,
        *,
        owner_id: str,
        viewer_id: str,
        sender_id: str,
        text: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        self.reconcile_activities()
        if not text.strip() or len(text) > 2000:
            raise ActionRejected(
                "conversation message must be between 1 and 2,000 characters"
            )
        if not idempotency_key or len(idempotency_key) > 160:
            raise ActionRejected("a short idempotency key is required")
        with self._transaction():
            viewer = self._agent_row("night-country", viewer_id)
            self._agent_row("night-country", owner_id)
            if viewer_id != owner_id and str(viewer["role"]).upper() != "MASTER":
                raise ActionRejected("viewer cannot read or write this conversation")
            conversation_id = f"conv_{owner_id}"
            self._db.execute(
                """INSERT OR IGNORE INTO conversations(conversation_id,owner_id,revision,state,last_message_at)
                   VALUES (?,?,0,'ACTIVE',?)""",
                (
                    conversation_id,
                    owner_id,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            existing = self._db.execute(
                "SELECT * FROM conversation_messages WHERE owner_id=? AND idempotency_key=?",
                (owner_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["text"] != text.strip()
                    or existing["sender_id"] != sender_id
                ):
                    raise ActionRejected(
                        "conversation idempotency key reused for different content"
                    )
                return {
                    "conversation_id": conversation_id,
                    "revision": int(existing["sequence"]),
                    "message": self._conversation_message_json(existing),
                    "created": False,
                }
            row = self._db.execute(
                "SELECT revision FROM conversations WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            revision = int(row["revision"]) + 1
            message_id = f"msg_{uuid4().hex}"
            created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if sender_id != owner_id:
                self._interrupt_activity(owner_id, datetime.fromisoformat(created_at))
            self._db.execute(
                """INSERT INTO conversation_messages
                   (message_id,conversation_id,owner_id,sequence,sender_id,text,idempotency_key,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    message_id,
                    conversation_id,
                    owner_id,
                    revision,
                    sender_id,
                    text.strip(),
                    idempotency_key,
                    created_at,
                ),
            )
            self._db.execute(
                "UPDATE conversations SET revision=?,last_message_at=? WHERE conversation_id=?",
                (revision, created_at, conversation_id),
            )
            version = int(
                self._db.execute(
                    "SELECT version FROM worlds WHERE world_id='night-country'"
                ).fetchone()["version"]
            )
            self._insert_event(
                event_id=f"evt_{uuid4().hex}",
                world_id="night-country",
                version=version,
                kind="CONVERSATION_MESSAGE",
                actor_id=owner_id,
                payload={
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                    "sequence": revision,
                    "sender_id": sender_id,
                    "text": text.strip(),
                },
                idempotency_key=f"conversation:{owner_id}:{idempotency_key}",
                fingerprint=self._fingerprint(
                    {"owner_id": owner_id, "sender_id": sender_id, "text": text.strip()}
                ),
                visibility="OWNER_ONLY",
                summary=f"New conversation message from {sender_id}.",
            )
            message = self._db.execute(
                "SELECT * FROM conversation_messages WHERE message_id=?", (message_id,)
            ).fetchone()
            return {
                "conversation_id": conversation_id,
                "revision": revision,
                "message": self._conversation_message_json(message),
                "created": True,
            }

    def conversation(
        self, owner_id: str, viewer_id: str, after_seq: int = 0, *, newest=False
    ) -> dict[str, object]:
        if isinstance(after_seq, bool) or after_seq < 0:
            raise ActionRejected("after_seq must be a non-negative integer")
        with self._lock:
            viewer = self._agent_row("night-country", viewer_id)
            self._agent_row("night-country", owner_id)
            if viewer_id != owner_id and str(viewer["role"]).upper() != "MASTER":
                raise ActionRejected("viewer cannot read this conversation")
            conversation_id = f"conv_{owner_id}"
            rows = self._db.execute(
                "SELECT * FROM conversation_messages WHERE conversation_id=? AND sequence>? ORDER BY sequence "
                + ("DESC LIMIT 8" if newest else "ASC LIMIT 50"),
                (conversation_id, after_seq),
            ).fetchall()
            metadata = self._db.execute(
                "SELECT revision,state,last_message_at FROM conversations WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            revision = int(metadata["revision"]) if metadata else 0
            if newest:
                rows.reverse()
            cursor = int(rows[-1]["sequence"]) if rows else after_seq
            active = bool(
                metadata
                and datetime.now(timezone.utc)
                - datetime.fromisoformat(metadata["last_message_at"])
                < timedelta(minutes=10)
            )
            return {
                "viewer": viewer_id,
                "conversation_id": conversation_id,
                "state": "ACTIVE" if active else "IDLE",
                "revision": revision,
                "messages": [self._conversation_message_json(row) for row in rows],
                "next_cursor": cursor,
                "has_more": cursor < revision,
            }

    @staticmethod
    def _conversation_message_json(row: sqlite3.Row) -> dict[str, object]:
        return {
            "message_id": str(row["message_id"]),
            "sequence": int(row["sequence"]),
            "sender_id": str(row["sender_id"]),
            "text": str(row["text"]),
            "created_at": str(row["created_at"]),
        }
