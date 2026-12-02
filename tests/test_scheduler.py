from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nightcountry_core.scheduler import SQLiteScheduler


UTC = timezone.utc


class SQLiteSchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "scheduler.sqlite3"
        self.now = datetime(2026, 7, 23, 6, 0, tzinfo=UTC)
        self.schedulers: list[SQLiteScheduler] = []

    def tearDown(self) -> None:
        for scheduler in self.schedulers:
            scheduler.close()
        self.tempdir.cleanup()

    def make_scheduler(self) -> SQLiteScheduler:
        scheduler = SQLiteScheduler(self.db_path)
        self.schedulers.append(scheduler)
        return scheduler

    def test_job_persists_and_can_be_claimed_after_scheduler_restart(self) -> None:
        first = self.make_scheduler()
        job = first.schedule_at(
            owner_id="agent_mira",
            purpose="ACTION_COMPLETION",
            due_at=self.now,
            payload_ref="act_read_01",
            idempotency_key="complete:act_read_01",
            priority=80,
        )
        first.close()

        second = self.make_scheduler()
        claimed = second.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(minutes=1),
            limit=10,
        )

        self.assertEqual([item.schedule_id for item in claimed], [job.schedule_id])
        self.assertEqual(claimed[0].state, "CLAIMED")

    def test_same_idempotency_key_and_same_request_does_not_create_duplicate_job(self) -> None:
        scheduler = self.make_scheduler()
        arguments = {
            "owner_id": "agent_mira",
            "purpose": "COGNITION_WAKE",
            "due_at": self.now,
            "payload_ref": "run_1",
            "idempotency_key": "wake:run_1",
            "priority": 40,
        }

        first = scheduler.schedule_at(**arguments)
        second = scheduler.schedule_at(**arguments)

        self.assertEqual(first.schedule_id, second.schedule_id)
        self.assertEqual(scheduler.count_jobs(), 1)

    def test_reusing_idempotency_key_for_different_request_is_rejected(self) -> None:
        scheduler = self.make_scheduler()
        scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="COGNITION_WAKE",
            due_at=self.now,
            payload_ref="run_1",
            idempotency_key="wake:run_1",
            priority=40,
        )

        with self.assertRaisesRegex(ValueError, "idempotency key"):
            scheduler.schedule_at(
                owner_id="agent_mira",
                purpose="COGNITION_WAKE",
                due_at=self.now + timedelta(minutes=1),
                payload_ref="run_2",
                idempotency_key="wake:run_1",
                priority=40,
            )

        self.assertEqual(scheduler.count_jobs(), 1)

    def test_active_lease_prevents_double_claim(self) -> None:
        scheduler = self.make_scheduler()
        scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="ACTION_COMPLETION",
            due_at=self.now,
            payload_ref="act_1",
            idempotency_key="complete:act_1",
            priority=80,
        )

        first_claim = scheduler.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(minutes=1),
            limit=1,
        )
        second_claim = scheduler.claim_due(
            worker_id="worker-2",
            now=self.now,
            lease_for=timedelta(minutes=1),
            limit=1,
        )

        self.assertEqual(len(first_claim), 1)
        self.assertEqual(second_claim, [])

    def test_expired_lease_can_be_reclaimed(self) -> None:
        scheduler = self.make_scheduler()
        scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="ACTION_COMPLETION",
            due_at=self.now,
            payload_ref="act_1",
            idempotency_key="complete:act_1",
            priority=80,
        )
        scheduler.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(seconds=30),
            limit=1,
        )

        reclaimed = scheduler.claim_due(
            worker_id="worker-2",
            now=self.now + timedelta(seconds=31),
            lease_for=timedelta(minutes=1),
            limit=1,
        )

        self.assertEqual(len(reclaimed), 1)
        self.assertEqual(reclaimed[0].lease_owner, "worker-2")

    def test_dynamic_wake_is_clamped_to_five_to_thirty_minutes(self) -> None:
        scheduler = self.make_scheduler()

        too_soon = scheduler.propose_dynamic_wake(
            owner_id="agent_mira",
            now=self.now,
            proposed_after=timedelta(minutes=2),
            minimum=timedelta(minutes=5),
            maximum=timedelta(minutes=30),
            idempotency_key="dynamic:soon",
        )
        too_late = scheduler.propose_dynamic_wake(
            owner_id="agent_mira",
            now=self.now,
            proposed_after=timedelta(hours=2),
            minimum=timedelta(minutes=5),
            maximum=timedelta(minutes=30),
            idempotency_key="dynamic:late",
        )

        self.assertEqual(too_soon.due_at, self.now + timedelta(minutes=5))
        self.assertEqual(too_late.due_at, self.now + timedelta(minutes=30))

    def test_claim_due_honors_priority_and_limit(self) -> None:
        scheduler = self.make_scheduler()
        low = scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="MAINTENANCE",
            due_at=self.now,
            payload_ref="low",
            idempotency_key="low",
            priority=10,
        )
        high = scheduler.schedule_at(
            owner_id="agent_anchor",
            purpose="USER_MESSAGE",
            due_at=self.now,
            payload_ref="high",
            idempotency_key="high",
            priority=90,
        )

        claimed = scheduler.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(minutes=1),
            limit=1,
        )

        self.assertEqual([job.schedule_id for job in claimed], [high.schedule_id])
        self.assertNotEqual(claimed[0].schedule_id, low.schedule_id)

    def test_complete_requires_an_unexpired_lease_owned_by_worker(self) -> None:
        scheduler = self.make_scheduler()
        job = scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="ACTION_COMPLETION",
            due_at=self.now,
            payload_ref="act_1",
            idempotency_key="complete-valid",
            priority=80,
        )
        scheduler.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(minutes=1),
            limit=1,
        )

        completed = scheduler.complete(
            schedule_id=job.schedule_id,
            worker_id="worker-1",
            now=self.now + timedelta(seconds=30),
        )

        self.assertEqual(completed.state, "SUCCEEDED")
        self.assertIsNone(completed.lease_owner)

    def test_complete_rejects_an_expired_lease(self) -> None:
        scheduler = self.make_scheduler()
        job = scheduler.schedule_at(
            owner_id="agent_mira",
            purpose="ACTION_COMPLETION",
            due_at=self.now,
            payload_ref="act_1",
            idempotency_key="complete-expired",
            priority=80,
        )
        scheduler.claim_due(
            worker_id="worker-1",
            now=self.now,
            lease_for=timedelta(seconds=30),
            limit=1,
        )

        with self.assertRaisesRegex(RuntimeError, "unexpired lease"):
            scheduler.complete(
                schedule_id=job.schedule_id,
                worker_id="worker-1",
                now=self.now + timedelta(seconds=31),
            )

    def test_claim_due_allows_only_one_active_job_per_owner(self) -> None:
        scheduler = self.make_scheduler()
        for owner_id, key in (("rhea", "rhea-1"), ("rhea", "rhea-2"), ("mara", "mara-1")):
            scheduler.schedule_at(
                owner_id=owner_id,
                purpose="COGNITION_WAKE",
                due_at=self.now,
                payload_ref=key,
                idempotency_key=key,
                priority=50,
            )

        claimed = scheduler.claim_due(
            worker_id="stepper", now=self.now, lease_for=timedelta(minutes=1), limit=2
        )

        self.assertEqual(2, len(claimed))
        self.assertEqual({"rhea", "mara"}, {job.owner_id for job in claimed})
        self.assertEqual(1, sum(job.state == "PENDING" for job in scheduler.list_jobs(owner_id="rhea")))

    def test_fail_requires_live_lease_and_failed_job_is_not_reclaimed(self) -> None:
        scheduler = self.make_scheduler()
        job = scheduler.schedule_at(
            owner_id="rhea", purpose="COGNITION_WAKE", due_at=self.now,
            payload_ref="wake", idempotency_key="wake-fail", priority=50,
        )
        scheduler.claim_due(
            worker_id="stepper", now=self.now, lease_for=timedelta(minutes=1), limit=1
        )
        failed = scheduler.fail(
            schedule_id=job.schedule_id, worker_id="stepper", now=self.now,
            failure_code="glm_error",
        )
        self.assertEqual("FAILED", failed.state)
        self.assertEqual("GLM_ERROR", failed.failure_code)
        self.assertEqual([], scheduler.claim_due(
            worker_id="retry", now=self.now + timedelta(seconds=1),
            lease_for=timedelta(minutes=1), limit=1,
        ))


if __name__ == "__main__":
    unittest.main()
