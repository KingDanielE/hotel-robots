"""Graceful cancellation keeps service and physical recovery separate."""

import time
import threading
import tempfile
import unittest
from pathlib import Path

from app.agent.runner import HeuristicAgentModel
from app.dispatch import GuestDeliveryRequest, LogisticsRequest
from app.domain.constants import JobSource, JobState, JobType
from app.operations.runtime import create_runtime
from tests.e2e.harness import DeterministicLift


class CancellationRecoveryTests(unittest.TestCase):
    def runtime(self, database_path=None):
        runtime = create_runtime(agent_model=HeuristicAgentModel(),
            lift_clients={'1': DeterministicLift('1'), '2': DeterministicLift('2')},
            database_path=database_path)
        self.addCleanup(runtime.operations.close)
        return runtime

    def wait(self, condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(condition())

    def test_loaded_delivery_at_dock_waits_for_scoped_cargo_confirmation(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.assertEqual(recovery.phase, 'awaiting_cargo')
        self.assertEqual(runtime.state.jobs[dispatch.job_id].state, JobState.FAILED)
        self.assertTrue(runtime.robot_service.get(dispatch.robot_id).laden)
        child = runtime.state.jobs[recovery.recovery_job_id]
        self.assertEqual((child.type, child.pms_request_id), (JobType.CANCELLATION_RECOVERY, None))
        self.assertEqual(child.priority.value, 'normal')
        with self.assertRaisesRegex(Exception, 'current recovery ID'):
            runtime.operations.recover_robot(dispatch.robot_id, confirmed=True, note='unloaded')
        current = runtime.state.robots[dispatch.robot_id]
        runtime.operations.recover_robot(dispatch.robot_id, confirmed=True,
            recovery_id=recovery.id, expected_job_id=child.id,
            expected_generation=current.assignment_generation,
            confirmed_by='Desk', note='goods removed and robot checked')
        self.assertEqual(recovery.phase, 'completed')
        self.assertIsNone(runtime.state.robots[dispatch.robot_id].current_job_id)

    def test_queued_cancellation_has_no_robot_recovery(self):
        runtime = self.runtime()
        runtime.robot_service.get('delivery_1').set_busy()
        runtime.robot_service.get('delivery_2').set_busy()
        runtime.operations._sync_robot_from_simulator('delivery_1')
        runtime.operations._sync_robot_from_simulator('delivery_2')
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        self.assertIsNone(result['recovery'])
        self.assertEqual(runtime.state.jobs[dispatch.job_id].state, JobState.FAILED)
        self.assertFalse(runtime.state.cancellation_recoveries)

    def test_delivery_on_guest_floor_returns_through_lift_to_dock(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        simulator = runtime.robot_service.get(dispatch.robot_id)
        simulator.physical_level = simulator.active_map_level = 4
        simulator.nearest_waypoint = 'ELEV_WAIT'
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.wait(lambda: recovery.phase in {'awaiting_cargo', 'manual_required'})
        self.assertEqual(recovery.phase, 'awaiting_cargo', recovery.failure_reason)
        self.assertEqual((simulator.physical_level, simulator.active_map_level,
                          simulator.nearest_waypoint), (1, 1, 'DOCK'))
        self.assertTrue(simulator.laden)

    def test_empty_logistics_at_dock_releases_without_cargo_handoff(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_logistics(LogisticsRequest(
            origin_point='STORE', destination_point='SERVICE_ROOM',
            target_level=4, load_description='linens'))
        result = runtime.operations.cancel_job(dispatch.job_id, reason='run no longer needed')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.assertEqual(recovery.phase, 'completed')
        self.assertIsNone(recovery.recovery_job_id)
        self.assertIsNone(recovery.housekeeping_handoff_id)
        self.assertIsNone(runtime.state.robots[dispatch.robot_id].current_job_id)

    def test_loaded_logistics_returns_to_recorded_origin(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_logistics(LogisticsRequest(
            origin_point='STORE', destination_point='SERVICE_ROOM',
            target_level=4, load_description='linens'))
        job = runtime.state.jobs[dispatch.job_id]
        simulator = runtime.robot_service.get(dispatch.robot_id)
        job.cargo_origin_point, job.cargo_origin_level = 'STORE', 1
        job.add_event('staff', 'cart loaded', {'completion': 'cart_loaded',
            'origin_point': 'STORE', 'origin_level': 1})
        simulator.level, simulator.point, simulator.laden = 4, 'SERVICE_ROOM', True
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        result = runtime.operations.cancel_job(dispatch.job_id, reason='run no longer needed')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.wait(lambda: recovery.phase in {'awaiting_cargo', 'manual_required'})
        self.assertEqual(recovery.phase, 'awaiting_cargo', recovery.failure_reason)
        self.assertEqual((simulator.level, simulator.point), (1, 'STORE'))
        self.assertTrue(simulator.laden)
        self.assertIsNotNone(recovery.housekeeping_handoff_id)

    def test_empty_logistics_away_from_dock_returns_and_releases(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_logistics(LogisticsRequest(
            origin_point='STORE', destination_point='SERVICE_ROOM',
            target_level=4, load_description='linens'))
        simulator = runtime.robot_service.get(dispatch.robot_id)
        simulator.level, simulator.point = 4, 'SERVICE_ROOM'
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        result = runtime.operations.cancel_job(dispatch.job_id, reason='run no longer needed')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.wait(lambda: recovery.phase in {'completed', 'manual_required'})
        self.assertEqual(recovery.phase, 'completed', recovery.failure_reason)
        self.assertEqual((simulator.level, simulator.point), (1, 'DOCK'))
        self.assertIsNone(runtime.state.robots[dispatch.robot_id].current_job_id)

    def test_loaded_logistics_keeps_recorded_origin_when_one_lift_unavailable(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_logistics(LogisticsRequest(
            origin_point='STORE', destination_point='SERVICE_ROOM',
            target_level=4, load_description='linens'))
        job = runtime.state.jobs[dispatch.job_id]
        simulator = runtime.robot_service.get(dispatch.robot_id)
        job.cargo_origin_point, job.cargo_origin_level = 'STORE', 1
        job.add_event('staff', 'cart loaded', {'completion': 'cart_loaded',
            'origin_point': 'STORE', 'origin_level': 1})
        simulator.level, simulator.point, simulator.laden = 4, 'SERVICE_ROOM', True
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        runtime.lift_orchestrator.lift_clients['1'].out_of_service = True
        result = runtime.operations.cancel_job(dispatch.job_id, reason='run no longer needed')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.assertEqual((recovery.target_level, recovery.target_point), (1, 'STORE'))
        self.assertIn(recovery.phase, {'returning', 'waiting_for_lift', 'riding'})
        self.assertTrue(simulator.laden)

    def test_unverified_logistics_loading_origin_uses_same_level_fallback(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_logistics(LogisticsRequest(
            origin_point='STORE', destination_point='SERVICE_ROOM',
            target_level=4, load_description='linens'))
        job = runtime.state.jobs[dispatch.job_id]
        simulator = runtime.robot_service.get(dispatch.robot_id)
        job.cargo_origin_point, job.cargo_origin_level = 'STORE', 1
        simulator.level, simulator.point, simulator.laden = 4, 'SERVICE_ROOM', True
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        result = runtime.operations.cancel_job(dispatch.job_id, reason='run no longer needed')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.assertEqual((recovery.phase, recovery.target_level, recovery.target_point),
            ('awaiting_cargo', 4, 'SERVICE_ROOM'))
        self.assertIn('invalid loading origin', recovery.target_reason)
        self.assertTrue(recovery.maintenance_handoff_ids)

    def test_cancelled_accepted_movement_stabilizes_before_return(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        simulator = runtime.robot_service.get(dispatch.robot_id)
        simulator.physical_level = simulator.active_map_level = 4
        simulator.nearest_waypoint = 'ELEV_WAIT'
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        reached_tick, resume = threading.Event(), threading.Event()
        real_tick = runtime.operations._tick_workflow_robot
        def gated_tick(robot_id, seconds):
            if threading.current_thread() is runtime.operations._workflows[dispatch.job_id].thread:
                reached_tick.set()
                self.assertTrue(resume.wait(2))
            return real_tick(robot_id, seconds)
        runtime.operations._tick_workflow_robot = gated_tick
        runtime.operations._start_assigned_workflows()
        self.assertTrue(reached_tick.wait(2))
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest changed mind')
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.assertEqual(recovery.phase, 'stabilizing')
        self.assertEqual(runtime.state.jobs[dispatch.job_id].state, JobState.FAILED)
        resume.set()
        self.wait(lambda: recovery.phase in {'awaiting_cargo', 'manual_required'})
        self.assertEqual(recovery.phase, 'awaiting_cargo', recovery.failure_reason)
        self.assertEqual(simulator.nearest_waypoint, 'DOCK')
        self.assertFalse(any(e.message == 'robot reached guest door'
            for e in runtime.state.jobs[dispatch.job_id].history))

    def test_recovery_visible_in_agent_status_and_audit(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        response = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        recovery = response['recovery']
        self.assertEqual(recovery['phase'], 'awaiting_cargo')
        reply = runtime.agent_runner.handle_message(f'explain {dispatch.job_id}')
        self.assertIn('staff confirms cargo recovery', reply.reply.lower())
        self.assertFalse(any(event['kind'] == 'cancellation_recovery' and
            event['action'] == 'cargo_reconciled' for event in runtime.operations.combined_audit()))
        events = [event for event in runtime.operations.combined_audit()
            if event['kind'] == 'cancellation_recovery']
        self.assertTrue(any(event['action'] == 'recovery_arrived' for event in events))
        self.assertEqual(len({event['id'] for event in events}), len(events))

    def test_fault_during_recovery_stops_return_and_keeps_cargo(self):
        runtime = self.runtime()
        dispatch = runtime.dispatch.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        simulator = runtime.robot_service.get(dispatch.robot_id)
        simulator.physical_level = simulator.active_map_level = 4
        simulator.nearest_waypoint = 'ELEV_WAIT'
        runtime.operations._sync_robot_from_simulator(dispatch.robot_id)
        faulted = threading.Event()
        real_tick = simulator.tick
        def gated_tick(seconds):
            current = runtime.state.jobs.get(simulator.current_job_id)
            if current and current.type == JobType.CANCELLATION_RECOVERY and not faulted.is_set():
                simulator.set_stuck('drive fault on return')
                faulted.set()
            return real_tick(seconds)
        simulator.tick = gated_tick
        result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
        self.assertTrue(faulted.wait(2))
        recovery = runtime.state.cancellation_recoveries[result['recovery']['recovery_id']]
        self.wait(lambda: recovery.phase == 'manual_required')
        self.assertTrue(simulator.laden)
        self.assertEqual(runtime.state.jobs[dispatch.job_id].state, JobState.FAILED)
        self.assertEqual(runtime.state.jobs[recovery.recovery_job_id].state, JobState.FAILED)
        self.assertIsNotNone(runtime.state.robots[dispatch.robot_id].current_job_id)
        self.assertFalse(runtime.state.validate_invariants())

    def test_restart_quarantines_loaded_recovery_without_releasing_cargo(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'cancellation.sqlite3')
            runtime = self.runtime(database_path=path)
            dispatch = runtime.dispatch.dispatch_guest_delivery(
                GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
            result = runtime.operations.cancel_job(dispatch.job_id, reason='guest cancelled')
            recovery_id = result['recovery']['recovery_id']
            runtime.operations.close()
            restored = self.runtime(database_path=path)
            recovery = restored.state.cancellation_recoveries[recovery_id]
            self.assertEqual(recovery.phase, 'restart_quarantined')
            self.assertTrue(restored.robot_service.get(dispatch.robot_id).laden)
            self.assertEqual(restored.state.jobs[dispatch.job_id].state, JobState.FAILED)
            self.assertIsNotNone(restored.state.robots[dispatch.robot_id].current_job_id)
            restored.operations.close()


if __name__ == '__main__':
    unittest.main()
