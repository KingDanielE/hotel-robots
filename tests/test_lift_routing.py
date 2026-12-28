import unittest
import threading
import time

from app.domain.constants import JobSource, JobState, LiftReservationState
from app.domain.hard_rules import decide_guest_delivery, decide_logistics_run
from app.domain.state import StateError, SystemState
from app.orchestrator import LiftRideOrchestrator, LiftRideRequest
from app.robots.service import RobotService
from tests.test_lift_ride_orchestrator import FakeLiftClient


class LiftRoutingTests(unittest.TestCase):
    def setup_ride(self, kind='delivery'):
        state, robots = SystemState(), RobotService()
        if kind == 'delivery':
            decision = decide_guest_delivery(state, room_text='304', item_text='towels', source=JobSource.CHAT)
            destination = '304'
        else:
            decision = decide_logistics_run(state, source=JobSource.CHAT, origin_point='STORE',
                destination_point='SERVICE_ROOM', target_level=4, load_description='linens')
            destination = 'SERVICE_ROOM'
        one, two = FakeLiftClient('1'), FakeLiftClient('2')
        ride = LiftRideOrchestrator(state=state, robot_service=robots,
            lift_clients={'1': one, '2': two}, robot_step_s=5, automatic_fallback=True)
        request = LiftRideRequest(job_id=decision.job_id, robot_id=decision.robot_id,
            lift_id='1', pickup_floor=0, destination_floor=3, destination_level=4,
            final_destination=destination)
        return state, robots, one, two, ride, request

    def test_unavailable_first_car_uses_second_for_both_robot_kinds(self):
        for kind in ('delivery', 'logistics'):
            with self.subTest(kind=kind):
                state, robots, one, two, ride, request = self.setup_ride(kind)
                one.unavailable_on_ensure = True
                result = ride.run_ride(request)
                self.assertTrue(result.success, result.failure_reason)
                self.assertEqual(result.lift_id, '2')
                self.assertFalse(one.session_entered)
                self.assertTrue(two.session_entered)
                self.assertEqual(robots.get(request.robot_id).selected_lift_id, '2')
                self.assertIsNone(robots.get(request.robot_id).occupied_lift_id)
                self.assertFalse(any(h.team.value == 'housekeeping' for h in state.handoffs.values()))
                self.assertEqual(state.validate_invariants(), [])

    def test_preboarding_failure_transfers_original_wait(self):
        state, robots, one, two, ride, request = self.setup_ride()
        one.unavailable_on_floor = 0
        result = ride.run_ride(request)
        self.assertTrue(result.success, result.failure_reason)
        self.assertEqual(result.lift_id, '2')
        waits = list(state.lift_wait_requests.values())
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0].sequence, 1)
        self.assertEqual(waits[0].previous_lift_id, '1')
        self.assertEqual(waits[0].route_revision, 1)
        self.assertEqual([r.lift_id for r in state.lift_reservations.values()], ['1', '2'])
        self.assertTrue(all(r.state == LiftReservationState.RELEASED for r in state.lift_reservations.values()))
        self.assertEqual(state.validate_invariants(), [])

    def test_second_car_preboarding_failure_transfers_back_to_first(self):
        state, robots, one, two, ride, request = self.setup_ride()
        from dataclasses import replace
        two.unavailable_on_floor = 0
        result = ride.run_ride(replace(request, lift_id='2'))
        self.assertTrue(result.success, result.failure_reason)
        self.assertEqual(result.lift_id, '1')
        wait = next(iter(state.lift_wait_requests.values()))
        self.assertEqual((wait.lift_id, wait.previous_lift_id, wait.sequence), ('1', '2', 1))
        self.assertEqual(state.validate_invariants(), [])

    def test_transfer_requires_current_route_revision(self):
        state, robots, one, two, ride, request = self.setup_ride()
        state.claim_lift_run(request.job_id, request.run_id)
        wait = state.enqueue_lift_wait(lift_id='1', job_id=request.job_id, robot_id=request.robot_id,
            assignment_generation=state.robots[request.robot_id].assignment_generation,
            pickup_floor=0, destination_floor=3, run_id=request.run_id)
        state.transfer_lift_wait(wait.id, '2', 'first outage',
            expected_assignment=wait.assignment_generation, expected_route_revision=0)
        with self.assertRaises(StateError):
            state.transfer_lift_wait(wait.id, '1', 'stale retry',
                expected_assignment=wait.assignment_generation, expected_route_revision=0)
        self.assertEqual(wait.sequence, 1)
        self.assertEqual(wait.lift_id, '2')

    def test_both_unavailable_hands_delivery_to_housekeeping_and_reports_lifts(self):
        state, robots, one, two, ride, request = self.setup_ride()
        one.unavailable_on_ensure = True
        two.unavailable_on_ensure = True
        result = ride.run_ride(request)
        self.assertFalse(result.success)
        self.assertEqual(result.outcome, 'no_available_lift')
        self.assertEqual(state.jobs[request.job_id].state, JobState.WITH_HUMAN)
        self.assertEqual(len([h for h in state.handoffs.values() if h.team.value == 'housekeeping']), 1)
        self.assertEqual({h.related_lift_id for h in state.handoffs.values()
            if h.team.value == 'maintenance'}, {'1', '2'})
        self.assertFalse(state.lift_wait_projection())
        self.assertFalse(state.active_lift_reservations())
        self.assertEqual(state.validate_invariants(), [])

    def test_reported_hold_survives_healthy_telemetry_until_cleared(self):
        state, robots, one, two, ride, request = self.setup_ride()
        from app.operations.lift_routing import LiftRoutingCoordinator
        routing = LiftRoutingCoordinator(ride)
        incident = routing.report_fault('1', 'staff observed door fault')
        self.assertEqual(incident['status'], 'operator_hold')
        self.assertEqual(routing.observe(), ['2'])
        self.assertEqual(routing.observe(), ['2'])
        self.assertIn('1', state.lift_routing_holds)
        routing.clear_hold('1')
        self.assertEqual(routing.observe(), ['1', '2'])

    def test_failure_after_boarding_retains_original_car_for_recovery(self):
        state, robots, one, two, ride, request = self.setup_ride()
        one.unavailable_on_floor = 3
        result = ride.run_ride(request)
        self.assertFalse(result.success)
        self.assertNotEqual(result.outcome, 'reroute_safe')
        self.assertFalse(two.session_entered)
        self.assertEqual(robots.get(request.robot_id).occupied_lift_id, '1')
        self.assertTrue(any(r.active and r.lift_id == '1' for r in state.lift_reservations.values()))
        self.assertTrue(any(h.team.value == 'maintenance' for h in state.handoffs.values()))

    def test_chat_lift_fault_creates_hold_without_failing_waiting_job(self):
        from app.agent.runner import HeuristicAgentModel
        from app.operations.runtime import create_runtime
        from app.pms.mock_service import MockPmsService
        runtime = create_runtime(lift_clients={'1': FakeLiftClient('1'), '2': FakeLiftClient('2')},
            agent_model=HeuristicAgentModel(), pms_service=MockPmsService(requests=[]))
        try:
            job = decide_guest_delivery(runtime.state, room_text='304', item_text='towels',
                source=JobSource.CHAT)
            response = runtime.agent_runner.tools.call('report_lift_fault',
                {'lift_id': '1', 'job_id': job.job_id, 'reason': 'door fault'})
            self.assertEqual(response['incident']['status'], 'operator_hold')
            self.assertEqual(runtime.state.jobs[job.job_id].state, JobState.ASSIGNED)
            self.assertFalse(runtime.state.handoffs)
            self.assertEqual(runtime.state.lift_routing_holds['1'], 'door fault')
            self.assertEqual(runtime.operations.snapshot()['lifts'][0]['routing_hold'], 'door fault')
        finally:
            runtime.operations.close()

    def test_standalone_chat_fault_does_not_escalate_delivery(self):
        from app.agent.tools import AgentTools
        from app.dispatch import DispatchEngine
        state, robots, one, two, ride, request = self.setup_ride()
        tools = AgentTools(state, DispatchEngine(state, robots), robots)
        result = tools.call('report_lift_fault', {'lift_id': '1',
            'job_id': request.job_id, 'reason': 'door controller issue'})
        self.assertEqual(result['job_state'], 'assigned')
        self.assertEqual(state.lift_routing_holds['1'], 'door controller issue')
        self.assertFalse(state.handoffs)

    def test_chat_fault_reply_explains_routing_hold(self):
        from app.agent import AgentAuditLog, AgentRunner, AgentTools, PlannedToolCall
        from app.dispatch import DispatchEngine
        state, robots, one, two, ride, request = self.setup_ride()
        class FaultModel:
            def plan(self, message, tool_names):
                return [PlannedToolCall('report_lift_fault', {'lift_id': '1',
                    'job_id': request.job_id, 'reason': 'door controller issue'})]
            def answer(self, message, results, errors):
                return 'recorded'
        runner = AgentRunner(AgentTools(state, DispatchEngine(state, robots), robots),
            AgentAuditLog(), model=FaultModel())
        response = runner.handle_message('Elevator 1 has a door controller issue')
        self.assertIn('routing hold', response.reply)
        self.assertIn('remains assigned', response.reply)
        self.assertEqual(state.jobs[request.job_id].state, JobState.ASSIGNED)

    def test_workflow_hands_off_when_both_cars_are_unavailable(self):
        from app.agent.runner import HeuristicAgentModel
        from app.dispatch import GuestDeliveryRequest
        from app.operations.runtime import create_runtime
        from app.pms.mock_service import MockPmsService
        one, two = FakeLiftClient('1'), FakeLiftClient('2')
        one.unavailable_on_ensure = two.unavailable_on_ensure = True
        runtime = create_runtime(lift_clients={'1': one, '2': two},
            agent_model=HeuristicAgentModel(), pms_service=MockPmsService(requests=[]))
        runtime.operations.time_mode = 'realtime'
        runtime.lift_orchestrator.tick_robot = lambda robot_id, seconds: runtime.robot_service.get(robot_id).tick(seconds)
        try:
            created = runtime.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(
                source=JobSource.CHAT, room='304', item_text='towels'))
            runtime.operations._execution_step()
            record = runtime.operations._workflows[created.job_id]
            record.thread.join(4)
            self.assertFalse(record.thread.is_alive())
            self.assertEqual(runtime.state.jobs[created.job_id].state, JobState.WITH_HUMAN)
            self.assertEqual({h.team.value for h in runtime.state.handoffs.values()},
                {'housekeeping', 'maintenance'})
            self.assertEqual(runtime.state.robots[created.robot_id].current_job_id, created.job_id)
            self.assertTrue(runtime.robot_service.get(created.robot_id).laden)
            self.assertFalse(runtime.state.active_lift_reservations())
            self.assertFalse(runtime.state.lift_wait_projection())
        finally:
            runtime.operations.close()


if __name__ == '__main__':
    unittest.main()
