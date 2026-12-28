import unittest

from app.domain.constants import HandoffStatus, JobSource, JobState, JobType, Priority, RobotKind, RobotState, Team
from app.domain.hard_rules import decide_guest_delivery, decide_logistics_run, report_robot_failure
from app.domain.state import SystemState


class GuestDeliveryHardRuleTests(unittest.TestCase):
    def test_valid_guest_delivery_assigns_available_delivery_robot(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.PMS,
            pms_request_id="req_2001",
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "assign_robot")
        self.assertEqual(decision.robot_id, "delivery_1")
        self.assertEqual(decision.pms_status, "accepted")
        self.assertEqual(state.jobs[decision.job_id].state, JobState.ASSIGNED)
        self.assertEqual(state.robots["delivery_1"].current_job_id, decision.job_id)
        self.assertEqual(state.validate_invariants(), [])

    def test_malformed_room_asks_front_desk_and_creates_no_job(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="3??",
            item_text="Bottle of still water",
            source=JobSource.PMS,
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "ask_clarifying_question")
        self.assertEqual(decision.team, Team.FRONT_DESK)
        self.assertEqual(state.jobs, {})

    def test_nonexistent_room_asks_front_desk_and_creates_no_job(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="714",
            item_text="Extra pillow",
            source=JobSource.PMS,
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "ask_clarifying_question")
        self.assertEqual(state.jobs, {})

    def test_floor_2_room_goes_to_housekeeping(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="218",
            item_text="Toothbrush kit",
            source=JobSource.PMS,
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "handoff_to_housekeeping")
        self.assertEqual(decision.team, Team.HOUSEKEEPING)
        self.assertEqual(decision.pms_status, "accepted")
        job = state.jobs[decision.job_id]
        self.assertEqual(job.state, JobState.WITH_HUMAN)
        self.assertEqual(job.assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(len(state.handoffs), 1)
        self.assertEqual(state.validate_invariants(), [])

    def test_unsupported_item_is_rejected_and_no_job_is_created(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="105",
            item_text="Ice bucket",
            source=JobSource.PMS,
            priority=Priority.URGENT,
            pms_request_id="req_ice",
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "reject")
        self.assertEqual(decision.team, Team.FRONT_DESK)
        self.assertEqual(decision.pms_status, "rejected")
        self.assertEqual(state.jobs, {})
        self.assertTrue(state.has_pms_request("req_ice"))

    def test_overweight_item_is_rejected_at_more_than_five_kg(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="sealed parcel",
            source=JobSource.CHAT,
            weight_kg=5.1,
        )

        self.assertFalse(decision.allowed)
        self.assertIn("at most 5 kg", decision.reason)
        self.assertEqual(state.jobs, {})

    def test_exactly_five_kg_sealed_item_is_allowed(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="sealed bath towels",
            source=JobSource.CHAT,
            weight_kg=5,
        )

        self.assertTrue(decision.allowed)

    def test_missing_item_asks_one_question_and_creates_nothing(self):
        state = SystemState()

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="   ",
            source=JobSource.CHAT,
        )

        self.assertEqual(decision.action, "ask_clarifying_question")
        self.assertEqual(state.jobs, {})

    def test_both_delivery_robots_busy_and_normal_priority_queues(self):
        state = SystemState()
        state.robots["delivery_1"].state = RobotState.BUSY
        state.robots["delivery_2"].state = RobotState.BUSY

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.CHAT,
            priority=Priority.NORMAL,
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "queue_job")
        self.assertEqual(state.jobs[decision.job_id].state, JobState.QUEUED)
        self.assertIsNone(decision.robot_id)
        self.assertEqual(state.validate_invariants(), [])

    def test_both_delivery_robots_busy_and_urgent_priority_goes_to_housekeeping(self):
        state = SystemState()
        state.robots["delivery_1"].state = RobotState.BUSY
        state.robots["delivery_2"].state = RobotState.BUSY

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.CHAT,
            priority=Priority.URGENT,
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "handoff_to_housekeeping")
        self.assertEqual(state.jobs[decision.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[decision.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(len(state.handoffs), 1)

    def test_below_minimum_urgent_goes_to_housekeeping_but_normal_queues(self):
        for priority, expected in ((Priority.NORMAL, "queue_job"),
                                   (Priority.URGENT, "handoff_to_housekeeping")):
            with self.subTest(priority=priority):
                state = SystemState()
                for robot_id in ("delivery_1", "delivery_2"):
                    state.robots[robot_id].battery_pct = 19.999
                decision = decide_guest_delivery(state, room_text="304", item_text="towels",
                    source=JobSource.PMS, pms_request_id=f"req_{priority.value}", priority=priority)
                self.assertEqual(decision.action, expected)
                self.assertEqual(decision.pms_status, "accepted")
                self.assertTrue(all(r.current_job_id is None for r in state.robots.values()))
                self.assertEqual(len(state.handoffs), int(priority == Priority.URGENT))

    def test_exact_battery_minimum_can_start(self):
        state = SystemState()
        state.robots["delivery_1"].battery_pct = 19.999
        state.robots["delivery_2"].battery_pct = 20
        decision = decide_guest_delivery(state, room_text="304", item_text="towels",
            source=JobSource.CHAT, priority=Priority.URGENT)
        self.assertEqual(decision.robot_id, "delivery_2")
        self.assertFalse(state.handoffs)

    def test_low_battery_delivery_robots_do_not_fall_back_to_logistics_for_guest_delivery(self):
        state = SystemState()
        state.robots["delivery_1"].battery_pct = 19
        state.robots["delivery_2"].battery_pct = 19
        state.robots["logistics_1"].battery_pct = 100

        decision = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.CHAT,
            priority=Priority.NORMAL,
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "queue_job")
        self.assertIsNone(decision.robot_id)
        self.assertIsNone(state.robots["logistics_1"].current_job_id)

    def test_duplicate_pms_request_does_not_create_second_job(self):
        state = SystemState()
        first = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.PMS,
            pms_request_id="req_2001",
        )

        second = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels duplicate",
            source=JobSource.PMS,
            pms_request_id="req_2001",
        )

        self.assertEqual(len(state.jobs), 1)
        self.assertEqual(state.jobs[first.job_id].item_text, "2 bath towels")
        self.assertFalse(second.allowed)
        self.assertEqual(second.action, "duplicate_pms_request")


class LogisticsHardRuleTests(unittest.TestCase):
    def test_chat_linen_request_assigns_logistics_robot(self):
        state = SystemState()

        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "assign_robot")
        self.assertEqual(decision.robot_id, "logistics_1")
        self.assertEqual(state.jobs[decision.job_id].type, JobType.LOGISTICS_RUN)
        self.assertEqual(state.robots["logistics_1"].current_job_id, decision.job_id)

    def test_pms_cannot_create_logistics_job(self):
        state = SystemState()

        decision = decide_logistics_run(
            state,
            source=JobSource.PMS,
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "reject")
        self.assertEqual(decision.pms_status, "rejected")
        self.assertEqual(state.jobs, {})

    def test_logistics_low_battery_queues_normal_priority(self):
        state = SystemState()
        state.robots["logistics_1"].battery_pct = 34

        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "queue_job")
        self.assertEqual(state.jobs[decision.job_id].state, JobState.QUEUED)

    def test_logistics_cannot_go_to_room_door(self):
        state = SystemState()

        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="STORE",
            destination_point="ROOM_304",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.action, "reject")
        self.assertEqual(state.jobs, {})

    def test_logistics_rejects_undocumented_route_points(self):
        state = SystemState()

        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="WAREHOUSE",
            destination_point="SERVICE_ROOM",
            target_level=4,
            load_description="fresh linens",
        )

        self.assertFalse(decision.allowed)
        self.assertEqual(state.jobs, {})

    def test_logistics_manual_door_endpoint_goes_to_housekeeping(self):
        state = SystemState()

        decision = decide_logistics_run(
            state,
            source=JobSource.CHAT,
            origin_point="STORE",
            destination_point="SERVICE_ROOM",
            target_level=3,
            destination_level=3,
            load_description="fresh linens",
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.action, "handoff_to_housekeeping")
        self.assertEqual(state.jobs[decision.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[decision.job_id].assigned_team, Team.HOUSEKEEPING)


class FailureRuleTests(unittest.TestCase):
    def test_robot_failure_mid_delivery_creates_housekeeping_and_maintenance_decisions(self):
        state = SystemState()
        assigned = decide_guest_delivery(
            state,
            room_text="304",
            item_text="2 bath towels",
            source=JobSource.PMS,
            pms_request_id="req_2001",
        )

        decisions = report_robot_failure(
            state,
            robot_id=assigned.robot_id,
            failure_state=RobotState.STUCK,
            reason="stopped by lift threshold",
            related_lift_id="1",
            floor=3,
        )

        self.assertEqual([decision.action for decision in decisions], ["handoff_to_housekeeping", "handoff_to_maintenance"])
        self.assertEqual(state.jobs[assigned.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(state.jobs[assigned.job_id].assigned_team, Team.HOUSEKEEPING)
        self.assertEqual(state.robots[assigned.robot_id].state, RobotState.STUCK)
        self.assertEqual(len(state.handoffs), 2)
        maintenance = [handoff for handoff in state.handoffs.values() if handoff.team == Team.MAINTENANCE][0]
        self.assertEqual(maintenance.status, HandoffStatus.OPEN)
        self.assertEqual(maintenance.related_lift_id, "1")


if __name__ == "__main__":
    unittest.main()
