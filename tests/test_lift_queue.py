"""Priority and commit ordering for the shared lift queue."""

import tempfile
import threading
import unittest
from pathlib import Path

from app.agent.runner import HeuristicAgentModel
from app.domain.constants import JobSource, Priority, RobotKind, Team
from app.domain.jobs import Job
from app.domain.robots import Robot
from app.domain.state import SystemState
from app.jobs import JobService
from app.operations.runtime import create_runtime
from tests.e2e.harness import DeterministicLift


class LiftQueueTests(unittest.TestCase):
    def setUp(self):
        self.state = SystemState()
        self.jobs = JobService(self.state)

    def add_waiter(self, label, priority=Priority.NORMAL):
        robot_id = f'queue_{label}'
        self.state.robots[robot_id] = Robot(id=robot_id, name=label, kind=RobotKind.DELIVERY)
        job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT, priority=priority)
        self.state.add_job(job)
        self.state.assign_robot(job.id, robot_id)
        run_id = f'run_{label}'
        self.state.claim_lift_run(job.id, run_id)
        request = self.state.enqueue_lift_wait(lift_id='1', job_id=job.id, robot_id=robot_id,
            assignment_generation=self.state.robots[robot_id].assignment_generation,
            pickup_floor=0, destination_floor=3, run_id=run_id)
        return job, request

    def order(self, pairs):
        by_id = {job.id: label for label, (job, _) in pairs.items()}
        return [by_id[item['job_id']] for item in self.state.lift_wait_projection('1')]

    def test_mixed_priorities_and_fifo_within_each_class(self):
        pairs = {label: self.add_waiter(label, priority) for label, priority in (
            ('B', Priority.NORMAL), ('C', Priority.URGENT),
            ('D', Priority.NORMAL), ('E', Priority.URGENT))}
        self.assertEqual(self.order(pairs), ['C', 'E', 'B', 'D'])
        self.assertEqual([item['position'] for item in self.state.lift_wait_projection('1')], [1, 2, 3, 4])
        self.assertEqual(self.state.validate_invariants(), [])

    def test_reprioritization_preserves_identity_sequence_and_changes_selection(self):
        pairs = {label: self.add_waiter(label) for label in ('B', 'C', 'D')}
        job_c, request_c = pairs['C']
        original = (request_c.id, request_c.sequence, request_c.enqueued_at)
        self.jobs.change_priority(job_c.id, Priority.URGENT)
        self.assertEqual(self.order(pairs), ['C', 'B', 'D'])
        self.assertEqual((request_c.id, request_c.sequence, request_c.enqueued_at), original)
        events = [e for e in job_c.history if e.metadata.get('lift_queue_event') == 'priority_changed']
        self.assertEqual((events[-1].metadata['before_position'], events[-1].metadata['after_position']), (2, 1))
        self.jobs.change_priority(job_c.id, Priority.URGENT)
        self.assertEqual(len([e for e in job_c.history if e.metadata.get('lift_queue_event') == 'priority_changed']), 1)
        self.jobs.change_priority(job_c.id, Priority.NORMAL)
        self.assertEqual(self.order(pairs), ['B', 'C', 'D'])

    def test_late_urgent_cannot_preempt_and_earlier_urgent_wins_after_release(self):
        owner_job, owner = self.add_waiter('A')
        revision, _ = self.state.lift_wait_observation('1')
        reservation = self.state.try_grant_lift_wait(owner.id, revision)
        self.assertEqual(reservation.job_id, owner_job.id)
        normal_job, normal = self.add_waiter('B')
        urgent_job, urgent = self.add_waiter('C', Priority.URGENT)
        self.assertEqual([item['job_id'] for item in self.state.lift_wait_projection('1')], [urgent_job.id, normal_job.id])
        revision, _ = self.state.lift_wait_observation('1')
        self.assertIsNone(self.state.try_grant_lift_wait(urgent.id, revision))
        self.state.release_lift_reservation(reservation.id)
        revision, _ = self.state.lift_wait_observation('1')
        self.assertIsNone(self.state.try_grant_lift_wait(normal.id, revision))
        next_owner = self.state.try_grant_lift_wait(urgent.id, revision)
        self.assertEqual(next_owner.job_id, urgent_job.id)
        self.assertEqual(len(self.state.active_lift_reservations()), 1)

    def test_priority_change_invalidates_old_observation_before_grant(self):
        normal_job, normal = self.add_waiter('B')
        urgent_job, urgent = self.add_waiter('C')
        revision, _ = self.state.lift_wait_observation('1')
        self.jobs.change_priority(urgent_job.id, Priority.URGENT)
        self.assertIsNone(self.state.try_grant_lift_wait(normal.id, revision))
        revision, _ = self.state.lift_wait_observation('1')
        self.assertEqual(self.state.try_grant_lift_wait(urgent.id, revision).job_id, urgent_job.id)
        self.jobs.change_priority(normal_job.id, Priority.URGENT)
        self.assertEqual(self.state.active_lift_reservations()[0].job_id, urgent_job.id)

    def test_invalid_urgent_head_is_removed_and_duplicate_enqueue_is_idempotent(self):
        normal_job, normal = self.add_waiter('B')
        urgent_job, urgent = self.add_waiter('C', Priority.URGENT)
        duplicate = self.state.enqueue_lift_wait(lift_id='1', job_id=urgent_job.id, robot_id=urgent.robot_id,
            assignment_generation=urgent.assignment_generation, pickup_floor=0,
            destination_floor=3, run_id=urgent.run_id)
        self.assertIs(duplicate, urgent)
        self.assertEqual(len(self.state.lift_wait_requests), 2)
        self.state.robots[urgent.robot_id].assignment_generation += 1
        self.assertEqual(self.state.lift_wait_projection('1')[0]['job_id'], normal_job.id)
        self.assertEqual(urgent.status, 'invalidated')
        revision, _ = self.state.lift_wait_observation('1')
        self.assertEqual(self.state.try_grant_lift_wait(normal.id, revision).job_id, normal_job.id)

    def test_human_handoff_removes_urgent_head(self):
        normal_job, _ = self.add_waiter('B')
        urgent_job, urgent = self.add_waiter('C', Priority.URGENT)
        self.state.create_handoff(job_id=urgent_job.id, team=Team.HOUSEKEEPING, reason='manual help')
        self.assertEqual(urgent.status, 'cancelled')
        self.assertEqual(self.state.lift_wait_projection('1')[0]['job_id'], normal_job.id)

    def test_concurrent_arrivals_allocate_unique_sequences_and_single_owner(self):
        for _ in range(100):
            self.setUp()
            prepared = []
            for label in ('B', 'C'):
                robot_id = f'queue_{label}'
                self.state.robots[robot_id] = Robot(id=robot_id, name=label, kind=RobotKind.DELIVERY)
                job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT,
                    priority=Priority.URGENT if label == 'C' else Priority.NORMAL)
                self.state.add_job(job)
                self.state.assign_robot(job.id, robot_id)
                self.state.claim_lift_run(job.id, label)
                prepared.append((label, job, robot_id))
            barrier = threading.Barrier(3)
            requests = {}
            def enqueue(label, job, robot_id):
                barrier.wait()
                requests[label] = self.state.enqueue_lift_wait(lift_id='1', job_id=job.id,
                    robot_id=robot_id, assignment_generation=self.state.robots[robot_id].assignment_generation,
                    pickup_floor=0, destination_floor=3, run_id=label)
            workers = [threading.Thread(target=enqueue, args=item) for item in prepared]
            for worker in workers: worker.start()
            barrier.wait()
            for worker in workers: worker.join(2)
            self.assertEqual(len({r.sequence for r in requests.values()}), 2)
            self.assertEqual(self.state.lift_wait_projection('1')[0]['request_id'], requests['C'].id)
            revision, _ = self.state.lift_wait_observation('1')
            self.assertIsNone(self.state.try_grant_lift_wait(requests['B'].id, revision))
            self.assertIsNotNone(self.state.try_grant_lift_wait(requests['C'].id, revision))
            self.assertEqual(len(self.state.active_lift_reservations()), 1)

    def test_restart_quarantines_saved_waits_without_renumbering(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'queue.sqlite3')
            lifts = {'1': DeterministicLift('1'), '2': DeterministicLift('2')}
            runtime = create_runtime(database_path=path, agent_model=HeuristicAgentModel(), lift_clients=lifts)
            try:
                state = runtime.state
                for label, priority in (('B', Priority.NORMAL), ('C', Priority.URGENT)):
                    robot_id = 'delivery_1' if label == 'B' else 'delivery_2'
                    job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT, priority=priority)
                    state.add_job(job)
                    state.assign_robot(job.id, robot_id)
                    state.claim_lift_run(job.id, label)
                    state.enqueue_lift_wait(lift_id='1', job_id=job.id, robot_id=robot_id,
                        assignment_generation=state.robots[robot_id].assignment_generation,
                        pickup_floor=0, destination_floor=3, run_id=label)
                saved = [(item['job_id'], item['sequence']) for item in state.lift_wait_projection('1')]
                state.store.close()  # Simulated process stop before normal workflow cleanup.
                restored = create_runtime(database_path=path, agent_model=HeuristicAgentModel(), lift_clients=lifts)
                try:
                    self.assertEqual(restored.state.lift_wait_projection('1'), [])
                    history = sorted(restored.state.lift_wait_requests.values(), key=lambda item: item.sequence)
                    self.assertEqual(sorted(r.sequence for r in history), sorted(seq for _, seq in saved))
                    self.assertTrue(all(r.reason_code == 'restart_quarantine' for r in history))
                    self.assertEqual(restored.state.next_lift_wait_sequence, 3)
                finally:
                    restored.operations.close()
            finally:
                runtime.operations._closed.set()

    def test_priority_checkpoint_failure_prevents_grant(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'queue.sqlite3')
            runtime = create_runtime(database_path=path, agent_model=HeuristicAgentModel(),
                lift_clients={'1': DeterministicLift('1'), '2': DeterministicLift('2')})
            try:
                state = runtime.state
                job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT)
                state.add_job(job)
                state.assign_robot(job.id, 'delivery_1')
                state.claim_lift_run(job.id, 'run_B')
                request = state.enqueue_lift_wait(lift_id='1', job_id=job.id, robot_id='delivery_1',
                    assignment_generation=state.robots['delivery_1'].assignment_generation,
                    pickup_floor=0, destination_floor=3, run_id='run_B')
                state.store.db.execute("CREATE TRIGGER deny_queue BEFORE INSERT ON checkpoint BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
                with self.assertRaises(Exception):
                    JobService(state).change_priority(job.id, Priority.URGENT)
                self.assertTrue(state.store.failed)
                revision = state.lift_queue_revisions[1]
                with self.assertRaisesRegex(ValueError, 'storage unavailable'):
                    state.try_grant_lift_wait(request.id, revision)
                self.assertFalse(state.active_lift_reservations())
                self.assertEqual(state.lift_wait_projection('1')[0]['request_id'], request.id)
                self.assertEqual(request.status, 'waiting')
                state.store.db.execute('DROP TRIGGER deny_queue')
            finally:
                runtime.operations.close()

    def test_audit_replays_enqueue_reorder_grant_and_release(self):
        runtime = create_runtime(agent_model=HeuristicAgentModel(),
            lift_clients={'1': DeterministicLift('1'), '2': DeterministicLift('2')})
        try:
            state = runtime.state
            jobs = []
            for label, robot_id in (('B', 'delivery_1'), ('C', 'delivery_2')):
                job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT)
                state.add_job(job)
                state.assign_robot(job.id, robot_id)
                state.claim_lift_run(job.id, label)
                request = state.enqueue_lift_wait(lift_id='1', job_id=job.id, robot_id=robot_id,
                    assignment_generation=state.robots[robot_id].assignment_generation,
                    pickup_floor=0, destination_floor=3, run_id=label)
                jobs.append((job, request))
            JobService(state).change_priority(jobs[1][0].id, Priority.URGENT)
            revision, _ = state.lift_wait_observation('1')
            reservation = state.try_grant_lift_wait(jobs[1][1].id, revision)
            state.release_lift_reservation(reservation.id)
            events = [event for event in runtime.operations.combined_audit() if event['kind'] == 'lift_queue']
            ordered = sorted(events, key=lambda item: item['result']['queue_revision'])
            self.assertEqual([event['action'] for event in ordered], [
                'lift_enqueued', 'lift_enqueued', 'lift_priority_changed',
                'lift_granted', 'lift_reservation_released'])
            self.assertEqual(len({event['id'] for event in ordered}), len(ordered))
            self.assertEqual(ordered[3]['result']['selection_policy'],
                'highest current priority; oldest original enqueue sequence within that priority')
        finally:
            runtime.operations.close()

    def test_snapshot_projects_same_priority_and_position_to_every_surface(self):
        runtime = create_runtime(agent_model=HeuristicAgentModel(),
            lift_clients={'1': DeterministicLift('1'), '2': DeterministicLift('2')})
        try:
            state = runtime.state
            jobs = []
            for label, robot_id in (('B', 'delivery_1'), ('C', 'delivery_2')):
                job = Job.guest_delivery(room='304', item_text='towels', source=JobSource.CHAT)
                state.add_job(job)
                state.assign_robot(job.id, robot_id)
                state.claim_lift_run(job.id, label)
                state.enqueue_lift_wait(lift_id='1', job_id=job.id, robot_id=robot_id,
                    assignment_generation=state.robots[robot_id].assignment_generation,
                    pickup_floor=0, destination_floor=3, run_id=label)
                jobs.append(job)
            JobService(state).change_priority(jobs[1].id, Priority.URGENT)
            snapshot = runtime.operations.snapshot()
            queue = snapshot['lift_wait_queue']
            self.assertEqual([(item['job_id'], item['priority'], item['position']) for item in queue],
                [(jobs[1].id, 'urgent', 1), (jobs[0].id, 'normal', 2)])
            self.assertEqual(snapshot['lifts'][0]['lift_wait_queue'], queue)
            for item in queue:
                self.assertEqual(next(j for j in snapshot['jobs'] if j['job_id'] == item['job_id'])['lift_wait'], item)
                self.assertEqual(next(r for r in snapshot['robots'] if r['robot_id'] == item['robot_id'])['lift_wait'], item)
            JobService(state).change_priority(jobs[1].id, Priority.NORMAL)
            refreshed = runtime.operations.snapshot()['lift_wait_queue']
            self.assertEqual([item['job_id'] for item in refreshed], [jobs[0].id, jobs[1].id])
        finally:
            runtime.operations.close()
