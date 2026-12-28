"""Delivery-only dock charging uses operational time and preserves ownership."""

import tempfile
import json
import unittest
from pathlib import Path

from app.dispatch import GuestDeliveryRequest
from app.domain.constants import JobSource, JobState, JobType, RobotState
from app.operations.runtime import create_runtime
from app.robots.delivery import DeliveryRobotSimulator
from app.robots.models import RobotRuntimeState
from tests.e2e.harness import DeterministicLift


class DeliveryChargingTests(unittest.TestCase):
    def runtime(self, *, mode='simulation', database=None):
        runtime = create_runtime(lift_clients={key: DeterministicLift(key) for key in ('1', '2')},
            time_mode=mode, database_path=database, start_execution=False)
        runtime.operations.pms_poller = None
        self.addCleanup(runtime.operations.close)
        return runtime

    def set_battery(self, runtime, percent):
        with runtime.lock:
            robot = runtime.robot_service.get('delivery_1')
            robot.set_battery(percent)
            runtime.operations._sync_robot_from_simulator('delivery_1')
            runtime.operations._reconcile_delivery_charging('delivery_1')
            return robot

    def test_simulation_exact_threshold_and_status(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 19)
        self.assertEqual(bot.state, RobotRuntimeState.CHARGING)
        self.assertEqual(runtime.operations.snapshot()['robots'][0]['charging']['ready_for_delivery'], False)
        runtime.operations.advance_time(59)
        self.assertEqual(bot.battery_pct, 19)
        runtime.operations.advance_time(1)
        self.assertEqual(bot.battery_pct, 20)
        self.assertEqual(runtime.state.robots['delivery_1'].battery_pct, 20)
        self.assertTrue(runtime.operations.snapshot()['robots'][0]['charging']['ready_for_delivery'])

    def test_partitions_fraction_and_full(self):
        batteries = []
        for steps in ([600], [60] * 10, [.25] * 2400):
            runtime = self.runtime()
            bot = self.set_battery(runtime, 19.999)
            for seconds in steps:
                runtime.operations.advance_time(seconds)
            batteries.append((bot.battery_pct, bot._dock_charge_elapsed_us))
        self.assertEqual(batteries, [(29.999, 0)] * 3)
        runtime = self.runtime()
        bot = self.set_battery(runtime, 99.5)
        runtime.operations.advance_time(60)
        self.assertEqual((bot.battery_pct, bot._dock_charge_elapsed_us), (100, 0))
        self.assertEqual(bot.state, RobotRuntimeState.IDLE)
        self.assertEqual(runtime.state.robots['delivery_1'].state, RobotState.AVAILABLE)

    def test_movement_does_not_charge_and_still_drains_one_point(self):
        bot = DeliveryRobotSimulator('delivery_1', 'Delivery 1', battery_pct=19)
        bot.reconcile_dock_charging(True)
        bot.advance_dock_charge(30_000_000)
        bot.goto('KITCHEN')
        self.assertEqual(bot.nearest_waypoint, 'DOCK')
        bot.advance_dock_charge(600_000_000)
        bot.tick(2)
        self.assertEqual(bot.battery_pct, 18)
        self.assertFalse(bot.can_charge_at_dock())
        bot.goto('DOCK')
        bot.tick(2)
        self.assertEqual(bot.battery_pct, 17)
        bot.reconcile_dock_charging(True)
        bot.advance_dock_charge(30_000_000)
        self.assertEqual(bot.battery_pct, 18)

    def test_low_battery_control_and_logistics(self):
        runtime = self.runtime()
        result = runtime.operations.set_robot_state('delivery_1', 'low_battery')
        self.assertEqual(result['robot']['battery_pct'], 10)
        self.assertEqual(result['robot']['dispatch_battery_pct'], 10)
        self.assertEqual(result['robot']['state'], 'charging')
        logistics = runtime.robot_service.get('logistics_1')
        before = logistics.robot_status().battery_pct
        runtime.operations.advance_time(60)
        self.assertEqual(runtime.robot_service.get('delivery_1').battery_pct, 11)
        self.assertEqual(logistics.robot_status().battery_pct, before)

    def test_assignment_interrupts_charging_at_twenty(self):
        runtime = self.runtime()
        self.set_battery(runtime, 19)
        runtime.operations.set_robot_state('delivery_2', 'busy')
        result = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
            source=JobSource.CHAT, room='304', item_text='towels'))
        self.assertEqual(runtime.state.jobs[result.job_id].state, JobState.QUEUED)
        runtime.operations.advance_time(60)
        bot = runtime.robot_service.get('delivery_1')
        self.assertEqual(runtime.state.jobs[result.job_id].assigned_robot_id, 'delivery_1')
        self.assertNotEqual(bot.state, RobotRuntimeState.CHARGING)
        self.assertEqual(bot.current_job_id, result.job_id)

    def test_large_step_promotes_at_end_of_step(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 19)
        runtime.operations.set_robot_state('delivery_2', 'busy')
        result = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
            source=JobSource.CHAT, room='304', item_text='towels'))
        runtime.operations._start_assigned_workflows = lambda: []
        runtime.operations.advance_time(600)
        self.assertEqual(bot.battery_pct, 29)
        self.assertEqual(runtime.state.jobs[result.job_id].assigned_robot_id, 'delivery_1')

    def test_arrival_during_simulation_step_earns_no_prior_time(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 19)
        with runtime.lock:
            bot.goto('KITCHEN')
            bot.tick(2)
            runtime.operations._sync_robot_from_simulator('delivery_1')
            bot.goto('DOCK')
            runtime.operations._sync_robot_from_simulator('delivery_1')
        runtime.operations.advance_time(60)
        self.assertEqual(bot.nearest_waypoint, 'DOCK')
        self.assertEqual(bot.battery_pct, 17)
        runtime.operations.advance_time(60)
        self.assertEqual(bot.battery_pct, 18)

    def test_stale_motion_needs_verified_recovery_before_charging(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 19)
        with runtime.lock:
            bot.goto('KITCHEN')
            bot.set_blocked('stopped at dock before departure')
            runtime.operations._sync_robot_from_simulator('delivery_1')
        with self.assertRaises(ValueError):
            runtime.operations.set_robot_state('delivery_1', 'available')
        self.assertEqual(bot._target_waypoint, 'KITCHEN')
        result = runtime.operations.recover_robot('delivery_1', confirmed=True,
            note='Staff verified empty robot at dock and cleared stopped command')
        self.assertIsNone(bot._target_waypoint)
        self.assertEqual(result['robot']['state'], 'charging')

    def test_real_time_session_baseline_is_not_reused(self):
        runtime = self.runtime(mode='realtime')
        bot = self.set_battery(runtime, 19)
        clock = [1_000_000]
        runtime.operations._charging_now_us = lambda: clock[0]
        runtime.operations._execution_step()  # First observation: no credit.
        clock[0] += 60_000_000
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 20)
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 20)
        bot.set_battery(19)
        runtime.operations._sync_robot_from_simulator('delivery_1')
        clock[0] += 60_000_000
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 19)
        clock[0] += 60_000_000
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 20)

    def test_partial_charge_persists_without_offline_credit(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / 'state.db')
            first = create_runtime(lift_clients={key: DeterministicLift(key) for key in ('1', '2')},
                database_path=database, time_mode='simulation', start_execution=False)
            first.operations.pms_poller = None
            bot = self.set_battery(first, 19)
            first.operations.advance_time(30)
            self.assertEqual(bot._dock_charge_elapsed_us, 30_000_000)
            first.operations.close()
            second = self.runtime(database=database)
            bot = second.robot_service.get('delivery_1')
            self.assertEqual((bot.battery_pct, bot._dock_charge_elapsed_us), (19, 30_000_000))
            second.operations.advance_time(30)
            self.assertEqual(bot.battery_pct, 20)
            second.operations.close()

    def test_local_guards_and_exact_fractional_boundary(self):
        bot = DeliveryRobotSimulator('delivery_1', 'Delivery 1', battery_pct=19.999)
        for field, value in [('_target_waypoint', 'KITCHEN'), ('laden', True),
                             ('inside_lift', True), ('crossing_uncertain', True),
                             ('physical_level', 2), ('active_map_level', 2),
                             ('_pending_map_level', 2)]:
            old = getattr(bot, field)
            setattr(bot, field, value)
            self.assertFalse(bot.can_charge_at_dock(), field)
            setattr(bot, field, old)
        bot.reconcile_dock_charging(True)
        bot.advance_dock_charge(60_000_000)
        self.assertEqual(bot.battery_pct, 20.999)
        with self.assertRaises(ValueError):
            bot.advance_dock_charge(True)

    def test_operational_hold_blocks_charging_and_dispatch(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 20)
        runtime.operations.set_robot_state('delivery_2', 'busy')
        with runtime.lock:
            runtime.state.execution_claims['delivery_1'] = ('old_job', 1, 'old_run')
            result = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
                source=JobSource.CHAT, room='304', item_text='towels'))
            self.assertEqual(runtime.state.jobs[result.job_id].state, JobState.QUEUED)
            runtime.operations._reconcile_delivery_charging('delivery_1')
            self.assertEqual(bot.state, RobotRuntimeState.IDLE)
            self.assertEqual(runtime.state.robots['delivery_1'].state, RobotState.BUSY)
            runtime.operations.advance_time(60)
            self.assertEqual(bot.battery_pct, 20)
            self.assertEqual(runtime.state.jobs[result.job_id].state, JobState.QUEUED)
            self.assertEqual(runtime.state.robots['delivery_1'].state, RobotState.BUSY)
            runtime.state.execution_claims.pop('delivery_1')

    def test_mode_switch_preserves_partial_time_without_wall_credit(self):
        runtime = self.runtime()
        bot = self.set_battery(runtime, 19)
        runtime.operations.advance_time(30)
        clock = [1_000_000]
        runtime.operations._charging_now_us = lambda: clock[0]
        runtime.operations.start_execution = lambda: None
        runtime.operations.configure_execution(time_mode='realtime', completion_mode='next_task')
        clock[0] += 30_000_000
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 20)
        runtime.operations.configure_execution(time_mode='simulation', completion_mode='next_task')
        clock[0] += 600_000_000
        runtime.operations._execution_step()
        self.assertEqual(bot.battery_pct, 20)
        runtime.operations.advance_time(60)
        self.assertEqual(bot.battery_pct, 21)

    def test_restore_defaults_and_rejects_corrupt_charge_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime(lift_clients={key: DeterministicLift(key) for key in ('1', '2')},
                database_path=str(Path(directory) / 'state.db'), start_execution=False)
            try:
                store = runtime.state.store
                original = json.loads(store.capture())
                legacy = json.loads(json.dumps(original))
                legacy['robots']['delivery_1'].pop('_dock_charge_elapsed_us')
                legacy['robots']['delivery_1'].pop('_charge_session_revision')
                bot = runtime.robot_service.get('delivery_1')
                bot._dock_charge_elapsed_us = 12_000_000
                bot._charge_session_revision = 9
                store.restore(json.dumps(legacy))
                self.assertEqual((bot._dock_charge_elapsed_us, bot._charge_session_revision), (0, 0))
                for field, invalid in [('_dock_charge_elapsed_us', True),
                                       ('_dock_charge_elapsed_us', -1),
                                       ('_dock_charge_elapsed_us', 60_000_000),
                                       ('_charge_session_revision', True),
                                       ('_charge_session_revision', -1),
                                       ('battery_pct', True), ('battery_pct', 101)]:
                    corrupt = json.loads(json.dumps(original))
                    corrupt['robots']['delivery_1'][field] = invalid
                    with self.subTest(field=field, invalid=invalid), self.assertRaises(RuntimeError):
                        store.restore(json.dumps(corrupt))
            finally:
                runtime.operations.close()


if __name__ == '__main__':
    unittest.main()
