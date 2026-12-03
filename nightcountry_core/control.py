"""Durable control-plane ledger. World mutations still belong to WorldEngine."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4


class PolicyError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def check(condition, message, status=400):
    if not condition:
        raise PolicyError(message, status)


def shape(data, required=(), optional=()):
    check(
        isinstance(data, dict)
        and set(required) <= data.keys() <= set(required) | set(optional),
        "unexpected or missing fields",
    )


def string(value, maximum=160):
    check(
        isinstance(value, str) and 0 < len(value.strip()) <= maximum,
        "invalid text length",
    )
    return value.strip()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def uid(prefix):
    return prefix + "_" + uuid4().hex


SCHEMA = """
CREATE TABLE IF NOT EXISTS control_tokens(digest TEXT PRIMARY KEY,subject TEXT NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS control_grants(subject TEXT,cap TEXT,expires REAL NOT NULL,PRIMARY KEY(subject,cap));
CREATE TABLE IF NOT EXISTS control_plugins(id TEXT PRIMARY KEY,manifest TEXT NOT NULL,enabled_for TEXT);
CREATE TABLE IF NOT EXISTS control_jobs(
 id TEXT PRIMARY KEY,subject TEXT NOT NULL,kind TEXT NOT NULL,k TEXT NOT NULL,request_hash TEXT NOT NULL,
 status TEXT NOT NULL,result TEXT,started REAL NOT NULL,finished REAL,UNIQUE(subject,k));
CREATE INDEX IF NOT EXISTS control_jobs_subject_time ON control_jobs(subject,started);
CREATE TABLE IF NOT EXISTS control_audit(seq INTEGER PRIMARY KEY,subject TEXT NOT NULL,kind TEXT NOT NULL,
 status TEXT NOT NULL,ref TEXT NOT NULL,at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS control_sources(id TEXT PRIMARY KEY,owner TEXT NOT NULL,document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS control_artifacts(id TEXT PRIMARY KEY,owner TEXT NOT NULL,kind TEXT NOT NULL,document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS control_policies(subject TEXT PRIMARY KEY,rev INTEGER NOT NULL,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS control_proposals(id TEXT PRIMARY KEY,subject TEXT NOT NULL,base_rev INTEGER NOT NULL,
 prior TEXT NOT NULL,candidate TEXT NOT NULL,status TEXT NOT NULL,report TEXT NOT NULL,canary_rev INTEGER,deadline REAL,last_active_rev INTEGER);
CREATE TABLE IF NOT EXISTS control_samples(proposal TEXT,event TEXT,accepted INTEGER,PRIMARY KEY(proposal,event));
CREATE TABLE IF NOT EXISTS control_flags(name TEXT PRIMARY KEY,value INTEGER NOT NULL);
"""


class ControlStore:
    def __init__(self, path, operator_secret, *, clock=time.time):
        self.path, self.clock = path, clock
        self._operator = (
            digest(operator_secret)
            if operator_secret and len(operator_secret) >= 24
            else None
        )
        with self.db() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if "last_active_rev" not in {r["name"] for r in db.execute("PRAGMA table_info(control_proposals)")}:
                db.execute("ALTER TABLE control_proposals ADD COLUMN last_active_rev INTEGER")
            # Resume even if an older process had committed only the column.
            db.execute("""UPDATE control_proposals SET last_active_rev=canary_rev,canary_rev=base_rev+1
                       WHERE canary_rev IS NOT NULL AND last_active_rev IS NULL""")
            # One server per world. Do not repeat an external operation whose result
            # was lost when the previous process stopped.
            for row in db.execute(
                "SELECT id,subject,kind FROM control_jobs WHERE status='RUNNING'"
            ).fetchall():
                db.execute(
                    "UPDATE control_jobs SET status='INTERRUPTED',finished=? WHERE id=?",
                    (self.clock(), row["id"]),
                )
                self.audit(db, row["subject"], row["kind"], "INTERRUPTED", row["id"])

    @contextmanager
    def db(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def principal(self, header):
        token = (
            header.removeprefix("Bearer ")
            if isinstance(header, str) and header.startswith("Bearer ")
            else ""
        )
        check(0 < len(token) <= 512, "bearer token required", 401)
        key = digest(token)
        if self._operator and hmac.compare_digest(self._operator, key):
            return "operator"
        with self.db() as db:
            row = db.execute(
                "SELECT subject FROM control_tokens WHERE digest=? AND expires>?",
                (key, self.clock()),
            ).fetchone()
        check(row, "invalid or expired bearer token", 401)
        return row["subject"]

    def paused(self):
        with self.db() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM control_flags WHERE name='paused' AND value=1"
                ).fetchone()
            )

    def participant(self, subject):
        if not isinstance(subject, str):
            return False
        with self.db() as db:
            return bool(db.execute("""SELECT 1 FROM agents a JOIN entities e
                ON e.world_id=a.world_id AND e.entity_id=a.agent_id
                WHERE a.world_id='night-country' AND a.agent_id=? AND a.role='PARTICIPANT'
                AND e.place_id IS NOT NULL AND e.visibility NOT IN ('HIDDEN','MASTER_ONLY')""",(subject,)).fetchone())

    def issue(self, subject, ttl):
        check(self.participant(subject), "unknown participant")
        check(type(ttl) is int and 60 <= ttl <= 86400, "ttl_seconds must be 60..86400")
        token = secrets.token_urlsafe(32)
        with self.db(write=True) as db:
            db.execute(
                "DELETE FROM control_tokens WHERE subject=? OR expires<=?",
                (subject, self.clock()),
            )
            db.execute(
                "INSERT INTO control_tokens VALUES (?,?,?)",
                (digest(token), subject, self.clock() + ttl),
            )
            self.audit(db, "operator", "token.issue", "OK", subject)
        return {"subject": subject, "token": token, "expires_in": ttl}

    def audit(self, db, subject, kind, status, ref):
        db.execute(
            "INSERT INTO control_audit(subject,kind,status,ref,at) VALUES (?,?,?,?,?)",
            (subject, kind, status, ref, self.clock()),
        )

    def grant(self, subject, cap, ttl):
        check(self.participant(subject), "unknown participant")
        check(
            type(ttl) is int and 0 <= ttl <= 86400,
            "grant lifetime must be 0..86400 seconds",
        )
        with self.db(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO control_grants VALUES (?,?,?)",
                (subject, cap, self.clock() + ttl),
            )
            self.audit(db, "operator", "grant.set", "OK", subject + ":" + cap)
        return {"subject": subject, "capability": cap, "granted": bool(ttl)}

    def allowed(self, db, subject, cap):
        return bool(
            db.execute(
                "SELECT 1 FROM control_grants WHERE subject=? AND cap=? AND expires>?",
                (subject, cap, self.clock()),
            ).fetchone()
        )

    def execute(self, subject, kind, key, args, authorize, work, *, limit=30):
        key = string(key, 100)
        fp = digest(encoded([kind, args]))
        ref = uid("run")
        try:
            with self.db(write=True) as db:
                check(
                    not db.execute(
                        "SELECT 1 FROM control_flags WHERE name='paused' AND value=1"
                    ).fetchone(),
                    "tool and proposal execution paused",
                    503,
                )
                authorize(db)
                prev = db.execute(
                    "SELECT * FROM control_jobs WHERE subject=? AND k=?", (subject, key)
                ).fetchone()
                if prev:
                    check(
                        prev["request_hash"] == fp,
                        "key reused for different operation",
                        409,
                    )
                    check(
                        prev["status"] == "OK",
                        "operation " + prev["status"].lower() + "; not repeated",
                        409,
                    )
                    return json.loads(prev["result"])
                count = db.execute(
                    "SELECT COUNT(*) FROM control_jobs WHERE subject=? AND kind=? AND started>?",
                    (subject, kind, self.clock() - 3600),
                ).fetchone()[0]
                check(count < limit, "hourly operation budget exhausted", 429)
                active = db.execute(
                    "SELECT COUNT(*) FROM control_jobs WHERE status='RUNNING'"
                ).fetchone()[0]
                check(active < 4, "too many concurrent operations", 429)
                db.execute(
                    "INSERT INTO control_jobs VALUES (?,?,?,?,?,'RUNNING',NULL,?,NULL)",
                    (ref, subject, kind, key, fp, self.clock()),
                )
                self.audit(db, subject, kind, "STARTED", ref)
        except PolicyError:
            with self.db(write=True) as db:
                self.audit(db, subject, kind, "DENIED", ref)
            raise
        try:
            value = work(ref)
            result = {"run_id": ref, "kind": kind, "result": value}
            with self.db(write=True) as db:
                authorize(
                    db
                )  # a revoked caller cannot receive a cached or in-flight result
                db.execute(
                    "UPDATE control_jobs SET status='OK',result=?,finished=? WHERE id=?",
                    (encoded(result), self.clock(), ref),
                )
                self.audit(db, subject, kind, "OK", ref)
            return result
        except Exception as exc:
            with self.db(write=True) as db:
                db.execute(
                    "UPDATE control_jobs SET status='FAILED',finished=? WHERE id=?",
                    (self.clock(), ref),
                )
                self.audit(db, subject, kind, "FAILED", ref)
            if isinstance(exc, PolicyError):
                raise
            raise PolicyError("operation failed; see trace status", 502) from None

    def trace(self, subject, after):
        check(0 <= after < 2**63, "invalid trace cursor")
        with self.db() as db:
            rows = [
                dict(r)
                for r in db.execute(
                    """SELECT * FROM control_audit WHERE seq>? AND (subject=? OR ?='operator')
                ORDER BY seq LIMIT 100""",
                    (after, subject, subject),
                )
            ]
        return {"events": rows, "next_cursor": rows[-1]["seq"] if rows else after}
