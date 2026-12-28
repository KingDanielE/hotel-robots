import unittest

from app.dispatch import DispatchAction, DispatchEngine, GuestDeliveryRequest, LogisticsRequest
from app.domain.constants import JobSource, JobState, Priority, RobotKind, RobotState, Team
from app.domain.jobs import Job
from app.domain.state import SystemState
from app.robots.models import RobotRuntimeState
from app.robots.service import RobotService


class DispatchEngineGuestDeliveryTests(unittest.TestCase):
    def make_engine(self):
        state = SystemState()
        robot_service = RobotService()
        return DispatchEngine(state, robot_service), state, robot_service

    def test_pms_guest_delivery_assigns_delivery_robot_only_and_syncs_simulator(self):
        engine, state, robot_service = self.make_engine()

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.PMS,
                room="304",
                item_text="2 bath towels",
                pms_request_id="req_2001",
            )
        )

        self.assertEqual(result.action, DispatchAction.ASSIGNED)
        self.assertEqual(result.robot_id, "delivery_1")
        self.assertEqual(state.robots[result.robot_id].kind, RobotKind.DELIVERY)
        self.assertEqual(state.robots["logistics_1"].current_job_id, None)
        self.assertEqual(robot_service.get("delivery_1").current_job_id, result.job_id)
        self.assertTrue(robot_service.get("delivery_1").laden)
        self.assertEqual(result.pms_status, "accepted")
        self.assertTrue(result.created_job)
        self.assertTrue(result.reason)

    def test_invalid_room_creates_no_job_and_needs_clarification(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.PMS, room="3??", item_text="Bottle of still water")
        )

        self.assertEqual(result.action, DispatchAction.NEEDS_CLARIFICATION)
        self.assertEqual(result.team, Team.FRONT_DESK)
        self.assertEqual(state.jobs, {})
        self.assertIn("three-digit room", result.reason)

    def test_nonexistent_room_creates_no_job_and_needs_clarification(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.PMS, room="714", item_text="Extra pillow")
        )

        self.assertEqual(result.action, DispatchAction.NEEDS_CLARIFICATION)
        self.assertEqual(state.jobs, {})
        self.assertIn("guest floors", result.reason)

    def test_missing_room_or_item_asks_one_short_question_without_job(self):
        engine, state, _robot_service = self.make_engine()

        missing_room = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room=None, item_text="water")
        )
        missing_item = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="")
        )

        self.assertEqual(missing_room.action, DispatchAction.NEEDS_CLARIFICATION)
        self.assertEqual(missing_item.action, DispatchAction.NEEDS_CLARIFICATION)
        self.assertEqual(state.jobs, {})

    def test_unsupported_item_is_rejected_with_clear_reason(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.PMS,
                room="105",
                item_text="Ice bucket",
                priority=Priority.URGENT,
                pms_request_id="req_2007",
            )
        )

        self.assertEqual(result.action, DispatchAction.REJECTED)
        self.assertEqual(result.team, Team.FRONT_DESK)
        self.assertEqual(result.pms_status, "rejected")
        self.assertEqual(state.jobs, {})
        self.assertIn("spillable", result.reason)

    def test_manual_door_floor_goes_to_housekeeping_every_time(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.PMS, room="218", item_text="Toothbrush kit")
        )

        self.assertEqual(result.action, DispatchAction.HANDOFF)
        self.assertEqual(result.team, Team.HOUSEKEEPING)
        self.assertIsNotNone(result.handoff_id)
        self.assertEqual(state.jobs[result.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.handoffs[result.handoff_id].team, Team.HOUSEKEEPING)
        self.assertIn("manual swing door", result.reason)

    def test_busy_delivery_robots_normal_priority_queues(self):
        engine, state, _robot_service = self.make_engine()
        state.robots["delivery_1"].state = RobotState.BUSY
        state.robots["delivery_2"].state = RobotState.BUSY

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )

        self.assertEqual(result.action, DispatchAction.QUEUED)
        self.assertEqual(state.jobs[result.job_id].state, JobState.QUEUED)
        self.assertFalse(state.handoffs)
        self.assertIsNone(result.robot_id)

    def test_queued_job_is_promoted_when_robot_becomes_available(self):
        engine, state, robot_service = self.make_engine()
        state.robots["delivery_1"].state = RobotState.BUSY
        state.robots["delivery_2"].state = RobotState.BUSY
        queued = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )
        state.robots["delivery_2"].state = RobotState.AVAILABLE

        promoted = engine.promote_queued_jobs()

        self.assertEqual(len(promoted), 1)
        self.assertEqual(promoted[0].robot_id, "delivery_2")
        self.assertEqual(state.jobs[queued.job_id].state, JobState.ASSIGNED)
        self.assertEqual(robot_service.get("delivery_2").current_job_id, queued.job_id)

    def test_busy_delivery_robots_urgent_priority_goes_to_housekeeping(self):
        engine, state, _robot_service = self.make_engine()
        state.robots["delivery_1"].state = RobotState.BUSY
        state.robots["delivery_2"].state = RobotState.BUSY

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.CHAT,
                room="304",
                item_text="2 bath towels",
                priority=Priority.URGENT,
            )
        )

        self.assertEqual(result.action, DispatchAction.HANDOFF)
        self.assertEqual(state.jobs[result.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(len(state.handoffs), 1)

    def test_urgent_shortage_matrix_and_pms_status(self):
        cases = (
            (RobotState.BUSY, 100, RobotState.BUSY, 100, DispatchAction.HANDOFF),
            (RobotState.AVAILABLE, 19.999, RobotState.AVAILABLE, 19.999, DispatchAction.HANDOFF),
            (RobotState.BUSY, 100, RobotState.AVAILABLE, 19.999, DispatchAction.HANDOFF),
            (RobotState.STUCK, 100, RobotState.BUSY, 100, DispatchAction.HANDOFF),
            (RobotState.BUSY, 100, RobotState.AVAILABLE, 20, DispatchAction.ASSIGNED),
            (RobotState.AVAILABLE, 19.999, RobotState.AVAILABLE, 20.001, DispatchAction.ASSIGNED),
        )
        for first_state, first_battery, second_state, second_battery, expected in cases:
            with self.subTest(states=(first_state, second_state), batteries=(first_battery, second_battery)):
                engine, state, _ = self.make_engine()
                first, second = state.robots['delivery_1'], state.robots['delivery_2']
                first.state, first.battery_pct = first_state, first_battery
                second.state, second.battery_pct = second_state, second_battery
                result = engine.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.PMS,
                    room='304', item_text='towels', priority=Priority.URGENT, pms_request_id='req_urgent'))
                self.assertEqual(result.action, expected)
                self.assertEqual(result.pms_status, 'accepted')
                self.assertEqual(len(state.jobs), 1)
                self.assertEqual(len(state.handoffs), int(expected == DispatchAction.HANDOFF))
                self.assertEqual(state.validate_invariants(), [])

    def test_queued_delivery_newly_urgent_is_handed_off_when_fleet_stays_busy(self):
        engine, state, _ = self.make_engine()
        for robot_id in ('delivery_1', 'delivery_2'):
            state.robots[robot_id].state = RobotState.BUSY
        queued = engine.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.CHAT,
            room='304', item_text='towels'))
        state.jobs[queued.job_id].priority = Priority.URGENT
        outcomes = engine.promote_queued_jobs()
        self.assertEqual([item.action for item in outcomes], [DispatchAction.HANDOFF])
        self.assertEqual(state.jobs[queued.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(len(state.handoffs), 1)
        self.assertFalse(engine.promote_queued_jobs())

    def test_low_battery_skips_robot_and_uses_next_delivery_robot(self):
        engine, state, robot_service = self.make_engine()
        state.robots["delivery_1"].battery_pct = 19

        result = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(source=JobSource.CHAT, room="304", item_text="2 bath towels")
        )

        self.assertEqual(result.action, DispatchAction.ASSIGNED)
        self.assertEqual(result.robot_id, "delivery_2")
        self.assertEqual(robot_service.get("delivery_2").current_job_id, result.job_id)
        self.assertEqual(robot_service.get("delivery_1").current_job_id, None)

    def test_duplicate_pms_request_does_not_create_second_job(self):
        engine, state, _robot_service = self.make_engine()

        first = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.PMS,
                room="304",
                item_text="2 bath towels",
                pms_request_id="req_2001",
            )
        )
        duplicate = engine.dispatch_guest_delivery(
            GuestDeliveryRequest(
                source=JobSource.PMS,
                room="304",
                item_text="2 bath towels",
                pms_request_id="req_2001",
            )
        )

        self.assertEqual(first.action, DispatchAction.ASSIGNED)
        self.assertEqual(duplicate.action, DispatchAction.DUPLICATE)
        self.assertEqual(len(state.jobs), 1)


class DispatchEngineLogisticsTests(unittest.TestCase):
    def make_engine(self):
        state = SystemState()
        robot_service = RobotService()
        return DispatchEngine(state, robot_service), state, robot_service

    def test_chat_linen_job_goes_to_logistics_and_syncs_simulator(self):
        engine, state, robot_service = self.make_engine()

        result = engine.dispatch_logistics(
            LogisticsRequest(
                origin_point="STORE",
                destination_point="SERVICE_ROOM",
                target_level=4,
                load_description="fresh linens",
            )
        )

        self.assertEqual(result.action, DispatchAction.ASSIGNED)
        self.assertEqual(result.robot_id, "logistics_1")
        self.assertEqual(state.robots["logistics_1"].kind, RobotKind.LOGISTICS)
        self.assertEqual(robot_service.get("logistics_1").current_job_id, result.job_id)
        self.assertFalse(robot_service.get("logistics_1").laden)

    def test_pms_cannot_create_logistics_job(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.reject_pms_logistics(
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertEqual(result.action, DispatchAction.REJECTED)
        self.assertEqual(result.pms_status, "rejected")
        self.assertEqual(state.jobs, {})
        self.assertIn("never the PMS", result.reason)

    def test_logistics_robot_cannot_go_to_room_door(self):
        engine, state, _robot_service = self.make_engine()

        result = engine.dispatch_logistics(
            LogisticsRequest(
                origin_point="STORE",
                destination_point="ROOM_304",
                target_level=4,
                load_description="fresh linens",
            )
        )

        self.assertEqual(result.action, DispatchAction.REJECTED)
        self.assertEqual(state.jobs, {})
        self.assertIn("room doors", result.reason)

    def test_low_battery_logistics_normal_queues(self):
        engine, state, _robot_service = self.make_engine()
        state.robots["logistics_1"].battery_pct = 34

        result = engine.dispatch_logistics(
            LogisticsRequest(
                origin_point="STORE",
                destination_point="SERVICE_ROOM",
                target_level=4,
                load_description="fresh linens",
            )
        )

        self.assertEqual(result.action, DispatchAction.QUEUED)
        self.assertEqual(state.jobs[result.job_id].state, JobState.QUEUED)

    def test_low_battery_logistics_urgent_queues(self):
        engine, state, _robot_service = self.make_engine()
        state.robots["logistics_1"].battery_pct = 34

        result = engine.dispatch_logistics(
            LogisticsRequest(
                origin_point="STORE",
                destination_point="SERVICE_ROOM",
                target_level=4,
                load_description="fresh linens",
                priority=Priority.URGENT,
            )
        )

        self.assertEqual(result.action, DispatchAction.QUEUED)
        self.assertEqual(state.jobs[result.job_id].state, JobState.QUEUED)


if __name__ == "__main__":
    unittest.main()
