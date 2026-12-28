"""Automatic execution and dock-return contracts, using isolated fake hardware."""
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.agent.runner import HeuristicAgentModel
from app.dispatch import GuestDeliveryRequest, LogisticsRequest
from app.domain.constants import JobSource, JobState, JobType, Team
from app.operations.runtime import create_runtime
from app.operations.execution import ExecutionController
from app.pms.mock_service import MockPmsService
from tests.e2e.harness import DeterministicLift


class ExecutionModeTests(unittest.TestCase):
    def runtime(self, mode="realtime", completion="next_task", database=None):
        r = create_runtime(lift_clients={k: DeterministicLift(k) for k in ("1", "2")},
            agent_model=HeuristicAgentModel(), pms_service=MockPmsService(failure_rate=0, timeout_rate=0),
            time_mode=mode, completion_mode=completion, database_path=database)
        r.operations.pms_poller = None
        # Hardware time is deterministic here; scheduler and deadlines still use monotonic time.
        tick = lambda robot_id, seconds: r.robot_service.get(robot_id).tick(seconds)
        r.operations._tick_workflow_robot = tick
        r.lift_orchestrator.tick_robot = tick
        self.addCleanup(r.operations.close)
        return r

    def wait(self, condition, seconds=3):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            time.sleep(.01)
        self.assertTrue(condition(), "execution did not reach expected state")

    def delivered(self, r, job_id):
        return (r.state.jobs[job_id].state == JobState.AT_DOOR and
                job_id in r.operations._workflows and not r.operations._workflows[job_id].thread.is_alive())

    def delivery(self, r, room="304"):
        return r.dispatch.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.CHAT, room=room, item_text="two bath towels"))

    def test_realtime_starts_chat_job_without_clock_button_or_browser(self):
        r = self.runtime()
        r.operations.start_execution()
        response = r.agent_runner.handle_message("send towels to room 304")
        job_id = response.tool_calls[0]["result"]["results"][0]["job_id"]
        self.wait(lambda: self.delivered(r, job_id))
        self.assertGreater(r.operations.simulated_time_s, 0)
        self.assertEqual(r.operations.pms_time_s, 0)
        self.assertEqual(r.state.validate_invariants(), [])

    def test_realtime_movement_ticks_are_paced(self):
        r = self.runtime()
        before = time.monotonic()
        ExecutionController._tick_workflow_robot(r.operations, "delivery_1", .03)
        self.assertGreaterEqual(time.monotonic() - before, .025)

    def test_pms_assignment_starts_automatically(self):
        r = self.runtime()
        # This mock feed is local to the test; it has its own immutable seed.
        r.pms_poller.poll_until_caught_up()
        self.assertTrue(r.state.jobs)
        r.operations.start_execution()
        job_id = next(iter(r.state.jobs))
        self.wait(lambda: self.delivered(r, job_id))

    def test_completion_releases_robot_and_starts_queued_job(self):
        r = self.runtime()
        r.operations.set_robot_state("delivery_2", "busy")
        first = self.delivery(r)
        queued = self.delivery(r, "305")
        self.assertEqual(r.state.jobs[queued.job_id].state, JobState.QUEUED)
        r.operations.start_execution()
        self.wait(lambda: self.delivered(r, first.job_id))
        r.operations.complete_job(first.job_id, "guest_received")
        self.wait(lambda: self.delivered(r, queued.job_id))
        self.assertEqual(r.state.jobs[first.job_id].state, JobState.DONE)
        self.assertEqual(r.state.jobs[queued.job_id].assigned_robot_id, first.robot_id)

    def test_dock_mode_keeps_robot_unavailable_until_return_finishes(self):
        r = self.runtime(completion="return_to_dock")
        r.operations.set_robot_state("delivery_2", "busy")
        first, queued = self.delivery(r), self.delivery(r, "305")
        r.operations._execution_step()
        self.wait(lambda: self.delivered(r, first.job_id))
        result = r.operations.complete_job(first.job_id, "guest_received")
        return_id = result["return_job_id"]
        self.assertIsNotNone(return_id)
        self.assertEqual(r.state.jobs[first.job_id].state, JobState.DONE)
        self.assertEqual(r.state.jobs[queued.job_id].state, JobState.QUEUED)
        self.assertEqual(r.state.robots[first.robot_id].current_job_id, return_id)
        self.assertFalse(r.robot_service.get(first.robot_id).laden)
        r.operations._execution_step()
        self.wait(lambda: r.state.jobs[return_id].state == JobState.DONE)
        self.assertEqual(r.robot_service.get(first.robot_id).robot_status().level, 1)
        self.assertEqual(r.robot_service.get(first.robot_id).robot_status().nearest_waypoint, "DOCK")
        self.assertEqual(r.state.jobs[queued.job_id].state, JobState.ASSIGNED)
        r.operations._execution_step()
        self.wait(lambda: self.delivered(r, queued.job_id))
        self.assertEqual(r.state.validate_invariants(), [])

    def test_return_uses_second_lift_without_undoing_completed_delivery(self):
        r = self.runtime(completion="return_to_dock")
        first = self.delivery(r)
        r.operations._execution_step()
        self.wait(lambda: self.delivered(r, first.job_id))
        return_id = r.operations.complete_job(first.job_id, "guest_received")["return_job_id"]
        r.operations.lift_clients["1"].out_of_service = True
        r.operations._execution_step()
        self.wait(lambda: not r.operations._workflows[return_id].thread.is_alive())
        self.assertEqual(r.state.jobs[first.job_id].state, JobState.DONE)
        self.assertEqual(r.state.jobs[return_id].state, JobState.DONE)
        self.assertFalse(any(h.job_id == return_id for h in r.state.handoffs.values()))

    def test_simulation_waits_for_advance_and_realtime_rejects_manual_jump(self):
        r = self.runtime(mode="simulation")
        first = self.delivery(r)
        r.operations.start_execution()
        time.sleep(.3)
        self.assertEqual(r.operations.simulated_time_s, 0)
        self.assertNotIn(first.job_id, r.operations._workflows)
        r.operations.advance_time(1)
        self.wait(lambda: self.delivered(r, first.job_id))
        r.operations.configure_execution(time_mode="realtime", completion_mode="next_task")
        with self.assertRaisesRegex(ValueError, "simulation"):
            r.operations.advance_time(10)

    def test_guest_timeout_uses_realtime_elapsed_clock(self):
        r = self.runtime()
        first = self.delivery(r)
        r.operations._execution_step()
        self.wait(lambda: self.delivered(r, first.job_id))
        r.operations._clock_mark = time.monotonic() - 181
        r.operations._execution_step()
        self.wait(lambda: r.state.jobs[first.job_id].state == JobState.WITH_HUMAN)
        self.assertEqual(r.robot_service.get(first.robot_id).robot_status().level, 1)

    def test_low_battery_robot_does_not_take_queued_work(self):
        r = self.runtime()
        r.operations.set_robot_state("delivery_2", "busy")
        first, queued = self.delivery(r), self.delivery(r, "305")
        r.operations._execution_step()
        self.wait(lambda: self.delivered(r, first.job_id))
        r.robot_service.get(first.robot_id).battery_pct = 10
        r.operations.complete_job(first.job_id, "guest_received")
        r.operations._execution_step()
        self.assertEqual(r.state.jobs[queued.job_id].state, JobState.QUEUED)

    def test_concurrent_pumps_create_one_workflow(self):
        r = self.runtime()
        first = self.delivery(r)
        threads = [threading.Thread(target=r.operations._execution_step) for _ in range(5)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(2)
        self.wait(lambda: self.delivered(r, first.job_id))
        starts = [e for e in r.operation_audit.list_events() if e["action"] == "job_workflow" and e["target_id"] == first.job_id]
        self.assertEqual(len(starts), 1)

    def test_logistics_still_needs_load_and_unload_confirmation(self):
        r = self.runtime(completion="return_to_dock")
        created = r.dispatch.dispatch_logistics(LogisticsRequest(origin_point="STORE", destination_point="SERVICE_ROOM", target_level=4, load_description="fresh linen"))
        r.operations.start_execution()
        self.wait(lambda: created.job_id in r.operations._workflows and r.operations._workflows[created.job_id].phase == "awaiting_load")
        self.assertEqual(r.state.jobs[created.job_id].state, JobState.ASSIGNED)
        with self.assertRaisesRegex(ValueError, "settle"):
            r.operations.configure_execution(time_mode="simulation", completion_mode="next_task")
        r.operations.confirm_logistics_loaded(created.job_id)
        self.wait(lambda: self.delivered(r, created.job_id))
        result = r.operations.complete_job(created.job_id, "cart_unloaded")
        self.wait(lambda: r.state.jobs[result["return_job_id"]].state == JobState.DONE)
        self.assertEqual(r.robot_service.get("logistics_1").point, "DOCK")

    def test_restart_preserves_settings_and_quarantines_dock_return(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "test.sqlite3")
            r = self.runtime(completion="return_to_dock", database=database)
            first = self.delivery(r)
            r.operations._execution_step()
            self.wait(lambda: self.delivered(r, first.job_id))
            return_id = r.operations.complete_job(first.job_id, "guest_received")["return_job_id"]
            r.state.checkpoint()
            r.operations.close()
            restored = create_runtime(database_path=database, agent_model=HeuristicAgentModel(),
                lift_clients={k: DeterministicLift(k) for k in ("1", "2")}, pms_service=MockPmsService())
            try:
                self.assertEqual(restored.operations.time_mode, "realtime")
                self.assertEqual(restored.operations.completion_mode, "return_to_dock")
                self.assertEqual(restored.state.jobs[first.job_id].state, JobState.DONE)
                self.assertEqual(restored.state.jobs[return_id].state, JobState.FAILED)
                self.assertFalse(restored.state.robots[first.robot_id].available_for_new_job)
                self.assertEqual({h.team for h in restored.state.handoffs.values() if h.job_id == return_id}, {Team.MAINTENANCE})
            finally: restored.operations.close()
