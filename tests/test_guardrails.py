"""Regression gates for the September edge-case review, including real restarts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from tools import review_edge_cases as review
from app.domain.constants import JobState, RobotKind, Team
from app.domain.robots import Robot
from app.dispatch import LogisticsRequest
from app.lifts import DoorState, LiftUnavailable
from app.pms.http_server import create_server
from app.pms.mock_service import MockPmsService


class GuardrailRegressions(unittest.TestCase):
    def test_review_regressions(self):
        cases = [review.contention, lambda: review.contention(True), review.mapping_and_wrong_map,
            review.acknowledged_but_ignored, review.manual_floor, review.occupied_recovery_liveness,
            review.duplicates, lambda: review.duplicates(True), review.outage_and_lost_ack,
            review.interrupted_local_commit, review.robot_selection, review.fractional_construction,
            review.battery_midjob, review.logistics_battery_midjob, review.payload_boundary,
            review.stale_callback, lambda: review.stale_callback(True), review.stale_ui_poll,
            review.snapshot_timestamp, review.repeated_rule_pressure, review.repeated_inspection_requests,
            review.stale_agent_answer, review.concurrent_receipt_timeout]
        for index, case in enumerate(cases):
            with self.subTest(case=index): case()
        for robot, threshold in [('delivery_1', 20), ('logistics_1', 35)]:
            review.battery_boundary(robot, threshold)
        for duration in (14.999, 15, 15.001, 30.001): review.relocalization(duration)
        for duration in (179.999, 180, 180.001): review.timeout_boundary(duration)
        review.timeout_boundary(180, True)
        for fault in ('stuck', 'lost', 'offline'):
            review.fault_inside(fault)
            review.outside_fault_and_reuse(fault)

    def test_boarding_matrix(self):
        for fault in ('out_of_service', 'inspection', 'closing'):
            for timing in ('before_final_read', 'after_final_read', 'during_crossing'):
                with self.subTest(fault=fault, timing=timing): review.boarding_fault(fault, timing)

    def test_crossing_rechecks_at_simulator_boundary_for_both_robot_kinds(self):
        for logistics in (False, True):
            for alighting in (False, True):
                for fault in ('out_of_service', 'inspection', 'closing', 'communication', 'heartbeat'):
                    with self.subTest(logistics=logistics, alighting=alighting, fault=fault):
                        lift = review.ChangingLift(fault, 'unused')
                        r = review.runtime(lift)
                        created = (r.dispatch.dispatch_logistics(LogisticsRequest(origin_point='STORE', destination_point='SERVICE_ROOM', target_level=4, load_description='linen'))
                                   if logistics else review.delivery(r))
                        robot = r.robot_service.get(created.robot_id)
                        method = ('alight' if alighting else 'board') if logistics else 'goto'
                        original = getattr(robot, method)
                        def inject(*args):
                            crossing = logistics or (args[0] == ('ELEV_WAIT' if alighting else 'ELEV_CAR') and (robot.inside_lift if alighting else True))
                            if crossing:
                                if fault in {'communication', 'heartbeat'}:
                                    def unavailable(): raise LiftUnavailable('telemetry unavailable')
                                    if fault == 'communication': lift.snapshot = unavailable
                                    else: lift.check_heartbeat = unavailable
                                else: lift.inject()
                            return original(*args)
                        setattr(robot, method, inject)
                        result = review.ride(r, created, final_destination='SERVICE_ROOM' if logistics else '304')
                        self.assertFalse(result.success)
                        self.assertNotIn('alighted' if alighting else 'boarded', [e.name for e in result.events])
                        if alighting:
                            self.assertTrue(robot.inside_lift)
                            self.assertEqual(len(r.state.active_lift_reservations()), 1)

    def test_fractional_battery_rejects_nonfinite_and_bool(self):
        for value in (float('nan'), float('inf'), -0.01, 100.01, True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError): Robot(id='d', name='D', kind=RobotKind.DELIVERY, battery_pct=value)
                for bot in review.runtime().robot_service.robots.values():
                    with self.assertRaises(ValueError): bot.set_battery(value)

    def test_healthy_cancel_during_committed_crossing_clears_lift(self):
        r = review.runtime(); c = review.delivery(r)
        robot = r.robot_service.get(c.robot_id)
        original = robot.tick
        def tick(seconds):
            if robot._target_waypoint == 'ELEV_CAR':
                r.agent_runner.tools.cancel_job(job_id=c.job_id)
            original(seconds)
        robot.tick = tick
        result = review.ride(r, c)
        self.assertFalse(result.success)
        self.assertEqual(result.outcome, 'cancelled_stable')
        self.assertFalse(robot.crossing_uncertain)
        self.assertEqual(len(r.state.active_lift_reservations()), 0)
        self.assertIn('boarded', [event.name for event in result.events])
        self.assertIn('alighted', [event.name for event in result.events])
        self.assertNotIn('destination_reached', [event.name for event in result.events])

    def test_cancel_with_crossing_safety_fault_retains_lift_ownership(self):
        lift = review.ChangingLift('out_of_service', 'during_crossing')
        r = review.runtime(lift); c = review.delivery(r)
        robot = r.robot_service.get(c.robot_id)
        original = robot.tick
        def tick(seconds):
            if robot._target_waypoint == 'ELEV_CAR':
                r.agent_runner.tools.cancel_job(job_id=c.job_id)
                lift.inject()
            original(seconds)
        robot.tick = tick
        result = review.ride(r, c)
        self.assertFalse(result.success)
        self.assertTrue(robot.crossing_uncertain)
        self.assertEqual(len(r.state.active_lift_reservations()), 1)
        recovery = r.operations.recovery.for_job(c.job_id)
        self.assertIn(recovery['phase'], {'stabilizing', 'manual_required'})
        self.assertTrue(any(h.team == Team.MAINTENANCE and h.related_robot_id == c.robot_id
            for h in r.state.handoffs.values()))
        lift.flags = 0
        recovered = r.operations.recover_lift_robot(c.robot_id,
            reservation_id=result.reservation_id, expected_job_id=c.job_id,
            expected_generation=r.state.robots[c.robot_id].assignment_generation,
            level=1, confirmed=True, car_clear=True, cargo_removed=True,
            recovered_by='Maintenance', note='extracted robot and removed towels')
        self.assertEqual(recovered['recovery']['phase'], 'completed')
        self.assertFalse(r.state.active_lift_reservations())

    def test_stale_recovery_does_not_release_new_assignment(self):
        r = review.runtime(); a = review.delivery(r)
        generation = r.state.robots[a.robot_id].assignment_generation
        r.agent_runner.tools.cancel_job(job_id=a.job_id)
        recovery = r.operations.recovery.for_job(a.job_id)
        r.operations.recover_robot(a.robot_id, confirmed=True, note='staff unloaded',
            recovery_id=recovery['recovery_id'], expected_job_id=recovery['current_job_id'],
            expected_generation=recovery['current_assignment_generation'], confirmed_by='review staff')
        b = review.delivery(r)
        with self.assertRaises(ValueError):
            r.operations.recover_robot(a.robot_id, confirmed=True, note='late A confirmation',
                recovery_id=recovery['recovery_id'], confirmed_by='review staff',
                expected_job_id=a.job_id, expected_generation=generation)
        self.assertEqual(r.state.robots[a.robot_id].current_job_id, b.job_id)

    def test_model_cannot_invent_completion_even_without_a_concurrent_change(self):
        r = review.runtime(); c = review.delivery(r)
        class FabricatingModel:
            def plan(self, *_): return [review.PlannedToolCall('check_job_status', {'job_id': c.job_id})]
            def answer(self, *_): return 'The delivery is completed and the guest has the towels.'
        runner = review.AgentRunner(r.agent_runner.tools, review.AgentAuditLog(), FabricatingModel())
        reply = runner.handle_message('Tell me the result')
        self.assertNotIn('delivery is completed', reply.reply)
        self.assertIn('assigned', reply.reply)
        self.assertIn('delivery is completed', runner.audit_log.turns[0].provider_message)

    def test_changed_external_lift_state_replaces_provider_answer(self):
        r = review.runtime()
        class ChangingModel:
            def plan(self, *_): return [review.PlannedToolCall('check_lift_status', {})]
            def answer(self, *_):
                r.operations.lift_clients['1'].out_of_service = True
                return 'Elevator 1 is available.'
        runner = review.AgentRunner(r.agent_runner.tools, review.AgentAuditLog(), ChangingModel())
        reply = runner.handle_message('Is the lift available?')
        self.assertIn('Elevator 1: out_of_service', reply.reply)
        self.assertNotIn('Elevator 1 is available', reply.reply)

    def test_heartbeat_thread_error_is_visible_before_session_exit(self):
        from app.lifts.client import LiftClient, RobotModeSession, LiftClientError
        client = LiftClient('1')
        session = RobotModeSession(client, heartbeat_interval_s=5, acquire_timeout_s=180)
        client._active_robot_session = session
        session.heartbeat_error = OSError('heartbeat disconnected')
        with self.assertRaises(LiftClientError): client.check_heartbeat()

    def test_false_extraction_and_stale_reservation_cannot_clear_a_car(self):
        r = review.runtime(); c = review.delivery(r)
        res = r.state.reserve_lift(lift_id='1', robot_id=c.robot_id, job_id=c.job_id, pickup_floor=0, destination_floor=3)
        r.robot_service.get(c.robot_id).inside_lift = True
        r.dispatch.handle_robot_failure(c.robot_id, 'in car')
        arguments = dict(reservation_id=res.id, expected_job_id=c.job_id,
            expected_generation=r.state.robots[c.robot_id].assignment_generation, level=1, confirmed=True,
            car_clear=True, cargo_removed=True, recovered_by='test staff', note='verified extraction')
        for override in ({'car_clear': False}, {'confirmed': False}, {'cargo_removed': False},
                         {'reservation_id': 'old'}, {'expected_generation': 0}, {'level': 4}, {'recovered_by': ''}):
            with self.subTest(override=override):
                with self.assertRaises(ValueError): r.operations.recover_lift_robot(c.robot_id, **(arguments | override))
                self.assertTrue(res.active)
                self.assertTrue(r.robot_service.get(c.robot_id).inside_lift)
        r.operations.recover_lift_robot(c.robot_id, **arguments)
        self.assertFalse(res.active)
        self.assertEqual(r.state.jobs[c.job_id].state, JobState.WITH_HUMAN)


class DurableProcessingTests(unittest.TestCase):
    def test_fractional_telemetry_and_verified_recovery_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.sqlite3')
            r = review.runtime(database_path=path); c = review.delivery(r)
            robot = r.robot_service.get(c.robot_id)
            robot.set_battery(20.001)
            r.operations._sync_robot_from_simulator(c.robot_id)
            res = r.state.reserve_lift(lift_id='1', robot_id=c.robot_id, job_id=c.job_id, pickup_floor=0, destination_floor=3)
            robot.inside_lift = True
            r.dispatch.handle_robot_failure(c.robot_id, 'in car')
            r.operations.recover_lift_robot(c.robot_id, reservation_id=res.id, expected_job_id=c.job_id,
                expected_generation=r.state.robots[c.robot_id].assignment_generation, level=1,
                confirmed=True, car_clear=True, cargo_removed=True, recovered_by='test staff', note='staff extraction')
            r.operations.close()
            restored = review.runtime(database_path=path)
            try:
                self.assertEqual(restored.state.robots[c.robot_id].battery_pct, 20.001)
                self.assertFalse(restored.state.active_lift_reservations())
                self.assertFalse(restored.robot_service.get(c.robot_id).inside_lift)
                self.assertEqual(restored.state.jobs[c.job_id].state, JobState.WITH_HUMAN)
                self.assertTrue(any(e.action == 'recover_lift_robot' and e.status == 'succeeded' for e in restored.operation_audit.events))
            finally: restored.operations.close()
    def test_enqueue_interruption_rolls_back_job_and_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.sqlite3')
            r = review.runtime(service=MockPmsService(), database_path=path)
            def fail(*_): raise RuntimeError('crash before outbox enqueue')
            r.pms_poller._post_status = fail
            with self.assertRaises(RuntimeError): r.pms_poller.poll_once()
            self.assertFalse(r.state.jobs)
            self.assertIsNone(r.pms_poller.cursor)
            self.assertFalse(r.state.processed_pms_request_ids)
            r.operations.close()
            restored = review.runtime(service=MockPmsService(), database_path=path)
            try:
                restored.pms_poller.poll_once()
                self.assertEqual(len(restored.state.jobs), 1)
            finally: restored.operations.close()

    def test_failed_database_commit_stops_motion_and_does_not_advance_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.sqlite3')
            r = review.runtime(service=MockPmsService(), database_path=path)
            r.state.store.db.execute("CREATE TRIGGER deny_commit BEFORE INSERT ON checkpoint BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
            with self.assertRaises(Exception): r.pms_poller.poll_once()
            self.assertTrue(r.state.store.failed)
            self.assertIsNone(r.pms_poller.cursor)
            self.assertFalse(r.state.jobs)
            r.state.store.db.execute('DROP TRIGGER deny_commit')
            r.operations.close()
            restored = review.runtime(service=MockPmsService(), database_path=path)
            try:
                restored.pms_poller.poll_once()
                self.assertEqual(len(restored.state.jobs), 1)
            finally: restored.operations.close()

    def test_database_cannot_be_opened_by_two_dispatchers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.sqlite3')
            r = review.runtime(database_path=path)
            try:
                with self.assertRaises((RuntimeError, OSError)):
                    review.runtime(database_path=path)
            finally: r.operations.close()

    def test_restart_preserves_occupied_reservation_and_quarantines_robot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.sqlite3')
            lift = review.ChangingLift('closing', 'during_crossing')
            r = review.runtime(lift, database_path=path)
            c = review.delivery(r)
            robot = r.robot_service.get(c.robot_id)
            tick = robot.tick
            def changed(seconds):
                if robot._target_waypoint == 'ELEV_CAR': lift.inject()
                tick(seconds)
            robot.tick = changed
            result = review.ride(r, c)
            self.assertFalse(result.success)
            self.assertTrue(robot.crossing_uncertain)
            r.operations.close()
            restored = review.runtime(database_path=path)
            try:
                self.assertEqual(restored.state.active_lift_reservations()[0].id, result.reservation_id)
                self.assertTrue(restored.robot_service.get(c.robot_id).crossing_uncertain)
                self.assertFalse(restored.state.robots[c.robot_id].available_for_new_job)
                with self.assertRaises(ValueError): restored.operations.recover_robot(c.robot_id, confirmed=True, note='ordinary recovery cannot clear a car')
            finally: restored.operations.close()

    def test_real_process_crashes_before_commit_and_around_remote_ack(self):
        child = '''
import os, sys
from app.operations.runtime import create_runtime
from app.agent.runner import HeuristicAgentModel
from app.pms.client import PmsClient
from tests.e2e.harness import DeterministicLift
r = create_runtime(database_path=sys.argv[1], pms_client=PmsClient(base_url=sys.argv[2]),
    agent_model=HeuristicAgentModel(), lift_clients={'1': DeterministicLift('1')})
mode = sys.argv[3]
if mode == 'before_commit':
    r.pms_poller._post_status = lambda *args: os._exit(71)
elif mode in ('before_ack', 'after_ack'):
    original = r.pms_poller.client.post_status
    def crash(*args, **kwargs):
        if mode == 'after_ack': original(*args, **kwargs)
        os._exit(71)
    r.pms_poller.client.post_status = crash
r.pms_poller.poll_once()
os._exit(72)
'''
        for mode in ('before_commit', 'before_ack', 'after_ack'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                service = MockPmsService()
                server = create_server('127.0.0.1', 0, service=service, seconds_per_simulated_minute=None)
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                path = str(Path(directory) / 'state.sqlite3')
                base = f'http://127.0.0.1:{server.server_port}'
                try:
                    process = subprocess.run([sys.executable, '-c', child, path, base, mode], cwd=review.ROOT,
                        capture_output=True, text=True, timeout=15)
                    self.assertEqual(process.returncode, 71, process.stderr)
                    restored = review.runtime(service=service, database_path=path)
                    try:
                        restored.pms_poller.cursor = None
                        restored.pms_poller.poll_once()
                        self.assertEqual(len(restored.state.jobs), 1)
                        self.assertEqual(len(restored.state.processed_pms_request_ids), 1)
                        self.assertFalse(restored.pms_poller.pending_statuses)
                        self.assertTrue(service.status_updates)
                    finally: restored.operations.close()
                finally:
                    server.shutdown(); server.server_close(); thread.join(2)


if __name__ == '__main__': unittest.main()
