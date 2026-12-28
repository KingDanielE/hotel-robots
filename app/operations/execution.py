"""Lifecycle-owned dispatch pump, operational clock, and empty dock returns."""

import threading
import time
from uuid import uuid4

from app.domain.constants import JobSource, JobState, JobType, RobotKind, RobotState, Team
from app.domain.jobs import Job
from app.robots.delivery import DeliveryRobotSimulator


class ExecutionController:
    def _init_execution(self):
        self.instance_id = uuid4().hex
        self.time_mode = "simulation"
        self.completion_mode = "next_task"
        self.pms_time_s = 0.0
        self.scheduler_error = None
        self._clock_mark = time.monotonic()
        self._charging_marks = {}
        self._scheduler = None
        self._pms_worker = None
        if self.lift_orchestrator:
            self.lift_orchestrator.tick_robot = self._tick_workflow_robot
            self.lift_orchestrator.progress = self._set_workflow_phase
            self.lift_orchestrator.on_ride_finished = self.recovery.supervise

    def execution_settings(self):
        return {"time_mode": self.time_mode, "completion_mode": self.completion_mode,
                "scheduler_running": bool(self._scheduler and self._scheduler.is_alive()),
                "scheduler_error": self.scheduler_error, "pms_time_s": self.pms_time_s}

    def configure_execution(self, *, time_mode, completion_mode):
        if time_mode not in {"realtime", "simulation"}:
            raise ValueError("time_mode must be realtime or simulation")
        if completion_mode not in {"next_task", "return_to_dock"}:
            raise ValueError("completion_mode must be next_task or return_to_dock")
        with self._advance_lock, self.lock:
            if time_mode != self.time_mode and any(w.thread and w.thread.is_alive() for w in self._workflows.values()):
                raise ValueError("Wait for active robot workflows to settle before switching time mode")
            event = self.audit_log.start(action="configure_execution", target_type="operations", target_id="execution",
                arguments={"time_mode": time_mode, "completion_mode": completion_mode})
            before = self.execution_settings()
            mode_changed = time_mode != self.time_mode
            self.time_mode, self.completion_mode = time_mode, completion_mode
            self._clock_mark = time.monotonic()
            if mode_changed:
                self._charging_marks.clear()
                if time_mode == 'realtime':
                    self._reconcile_all_delivery_charging(self._charging_now_us())
            event.succeed(before=before, after=self.execution_settings(), result=self.execution_settings())
        self.start_execution()
        return self.execution_settings()

    def start_execution(self):
        with self.lock:
            if self._scheduler or self._closed.is_set():
                return
            self._clock_mark = time.monotonic()
            self._charging_marks.clear()
            if self.time_mode == 'realtime':
                self._reconcile_all_delivery_charging(self._charging_now_us())
            self._scheduler = threading.Thread(target=self._execution_loop, name="operations-execution", daemon=True)
            self._pms_worker = threading.Thread(target=self._pms_loop, name="operations-pms", daemon=True)
            self._scheduler.start()
            self._pms_worker.start()

    def _execution_loop(self):
        while not self._closed.wait(.25):
            try:
                self._execution_step()
                self.scheduler_error = None
            except Exception as exc:
                self.scheduler_error = str(exc)

    def _execution_step(self):
        with self._advance_lock:
            now = time.monotonic()
            elapsed, self._clock_mark = now - self._clock_mark, now
            if self.time_mode != "realtime" or self._closed.is_set():
                return
            with self.lock:
                store = getattr(self.state, 'store', None)
                if store and (store.failed or store.closed):
                    raise RuntimeError('storage unavailable; charging and dispatch stopped')
                self._reconcile_all_delivery_charging(self._charging_now_us(), advance=True)
                self._tick_idle_robots(elapsed)
                self.simulated_time_s += elapsed
                self.dispatch.promote_queued_jobs()
                self._process_at_door_timeouts()
                self.state.assert_valid()
            self._start_assigned_workflows()
            self.recovery.supervise()

    def _charging_now_us(self):
        return time.monotonic_ns() // 1000

    def _delivery_charging_allowed(self, robot_id):
        simulator = self.robot_service.robots.get(robot_id)
        domain = self.state.robots.get(robot_id)
        if (not isinstance(simulator, DeliveryRobotSimulator) or domain is None
                or domain.kind != RobotKind.DELIVERY or not simulator.can_charge_at_dock()
                or domain.current_job_id is not None or domain.laden
                or domain.state not in {RobotState.AVAILABLE, RobotState.CHARGING}
                or (simulator.state.value == 'charging') != (domain.state == RobotState.CHARGING)
                or domain.current_level != simulator.physical_level
                or domain.active_map_level != simulator.active_map_level
                or domain.nearest_waypoint != simulator.nearest_waypoint
                or domain.battery_pct != simulator.battery_pct
                or robot_id in self.state.execution_claims
                or robot_id in self.state.command_permits
                or any(w.robot_id == robot_id and w.thread and w.thread.is_alive()
                       for w in self._workflows.values())
                or any(r.robot_id == robot_id for r in self.state.active_lift_reservations())
                or any(w.robot_id == robot_id and w.status == 'waiting' and self.state._valid_lift_wait(w)
                       for w in self.state.lift_wait_requests.values())
                or any(r.robot_id == robot_id and r.phase != 'completed'
                       for r in self.state.cancellation_recoveries.values())
                or any(h.related_robot_id == robot_id and h.team == Team.MAINTENANCE
                       and h.status.value != 'resolved' for h in self.state.handoffs.values())
                or self._closed.is_set()):
            return False
        store = getattr(self.state, 'store', None)
        return not (store and (store.failed or store.closed))

    def _reconcile_delivery_charging(self, robot_id):
        simulator = self.robot_service.robots.get(robot_id)
        if not isinstance(simulator, DeliveryRobotSimulator):
            return False
        allowed = self._delivery_charging_allowed(robot_id)
        before = simulator.state
        simulator.reconcile_dock_charging(allowed)
        domain = self.state.robots[robot_id]
        if before != simulator.state and domain.state in {RobotState.AVAILABLE, RobotState.CHARGING}:
            if (before.value == 'charging' and domain.state == RobotState.CHARGING
                    and (self.state.delivery_charging_hold(robot_id) or simulator.current_job_id
                         or domain.current_job_id or simulator.laden or domain.laden
                         or simulator.battery_pct < 100)):
                domain.state = RobotState.BUSY
            else:
                self._sync_robot_from_simulator(robot_id)
        return simulator.state.value == 'charging' and allowed

    def _advance_delivery_charging(self, robot_id, elapsed_us):
        if not self._reconcile_delivery_charging(robot_id):
            return
        simulator = self.robot_service.get(robot_id)
        simulator.advance_dock_charge(elapsed_us)
        self._sync_robot_from_simulator(robot_id)

    def _reconcile_all_delivery_charging(self, now_us=None, *, advance=False):
        for robot_id, simulator in self.robot_service.robots.items():
            if not isinstance(simulator, DeliveryRobotSimulator):
                continue
            if not self._reconcile_delivery_charging(robot_id):
                self._charging_marks.pop(robot_id, None)
                continue
            revision = simulator._charge_session_revision
            previous = self._charging_marks.get(robot_id)
            if advance and previous and previous[1] == revision:
                simulator.advance_dock_charge(max(0, now_us - previous[0]))
                self._sync_robot_from_simulator(robot_id)
            if simulator.state.value == 'charging' and now_us is not None:
                self._charging_marks[robot_id] = (now_us, simulator._charge_session_revision)
            else:
                self._charging_marks.pop(robot_id, None)

    def _pms_loop(self):
        # Polling a real feed never advances the separate seeded demo clock.
        while not self._closed.wait(2):
            if self.time_mode == "realtime" and self.pms_poller:
                try:
                    report = self.pms_poller.poll_until_caught_up()
                    with self.lock:
                        self.last_pms_report = {"errors": list(report.errors), "processed": report.processed,
                            "cursor": report.cursor_after, "pending_statuses": report.pending_statuses}
                except Exception as exc:
                    self.last_pms_report = {"errors": [str(exc)]}

    def _tick_idle_robots(self, seconds):
        moving = {w.robot_id for w in self._workflows.values() if w.thread and w.thread.is_alive()}
        for robot_id, simulator in self.robot_service.robots.items():
            if robot_id not in moving and not self.recovery.for_robot(robot_id):
                simulator.tick(seconds)
                self._sync_robot_from_simulator(robot_id)

    def _tick_workflow_robot(self, robot_id, seconds):
        # The workflow owns movement ticks. The scheduler never ticks this robot.
        if self.time_mode == "realtime" and self._closed.wait(seconds):
            raise ValueError("operations runtime shutting down")
        with self.lock:
            record = next((w for w in self._workflows.values()
                if w.robot_id == robot_id and w.thread is threading.current_thread()), None)
            if record:
                self.state.require_execution(robot_id, record.job_id,
                    record.assignment_generation, record.run_id)
                if record.graceful_cancel_event.is_set():
                    permit = self.state.command_permits.get(robot_id)
                    if not permit or permit['job_id'] != record.job_id or permit['run_id'] != record.run_id:
                        raise ValueError('cancelled command has no stabilization authority')
                else:
                    self._check_job_running(record.job_id)
            elif self.state.robots[robot_id].current_job_id:
                claim = self.state.execution_claims.get(robot_id)
                if not claim:
                    raise ValueError('robot movement requires an execution-bound workflow')
                self.state.require_execution(robot_id, *claim)
                if self.state.jobs[claim[0]].cancelled_at:
                    permit = self.state.command_permits.get(robot_id)
                    if not permit or (permit['job_id'], permit['generation'], permit['run_id']) != claim:
                        raise ValueError('cancelled direct ride has no committed command')
                else:
                    self._check_job_running(claim[0])
            self.robot_service.get(robot_id).tick(seconds)
            self._sync_robot_from_simulator(robot_id)

    def _set_workflow_phase(self, job_id, phase):
        with self.lock:
            record = self._workflows.get(job_id)
            if record and record.status == "active":
                record.set_phase(phase)
                if record.recovery_id:
                    recovery = self.state.cancellation_recoveries.get(record.recovery_id)
                    if recovery and recovery.phase not in {'completed', 'manual_required', 'restart_quarantined'}:
                        if phase == 'waiting_for_lift' and recovery.phase != 'waiting_for_lift':
                            recovery.transition('waiting_for_lift')
                            self.state.recovery_event(recovery, 'recovery_waiting_for_lift')
                        elif phase == 'riding' and recovery.phase != 'riding':
                            recovery.transition('riding')
                            owner = next((r for r in self.state.active_lift_reservations()
                                if r.robot_id == recovery.robot_id and r.job_id == job_id), None)
                            recovery.active_reservation_id = owner.id if owner else None
                            self.state.recovery_event(recovery, 'recovery_lift_acquired',
                                reservation_id=recovery.active_reservation_id)
                        elif phase == 'travelling_to_destination' and recovery.phase in {'waiting_for_lift', 'riding'}:
                            recovery.transition('returning')
                            recovery.active_reservation_id = None

    def _create_dock_return(self, robot_id, parent):
        robot = self.state.robots[robot_id]
        if not robot.available_for_new_job:
            return None
        status = self.robot_service.get(robot_id).robot_status()
        if status.level == 1 and (status.point == "DOCK" or status.nearest_waypoint == "DOCK"):
            return None
        job = Job(type=JobType.RETURN_TO_DOCK, source=JobSource.CHAT,
                  item_text="Return empty robot to dock", destination_point="DOCK", destination_level=1,
                  parent_job_id=parent.id)
        self.state.add_job(job)
        self.state.assign_robot(job.id, robot_id)
        self.robot_service.assign_job(robot_id, job.id, laden=False)
        parent.add_event("system", "robot returning to dock", {"return_job_id": job.id})
        return job.id
