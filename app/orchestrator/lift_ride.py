"""End-to-end lift ride state machine."""

from typing import Optional

from app.domain.building import level_from_lift_floor, lift_floor_from_level, robot_level_has_manual_door
from app.domain.constants import JobState, JobType, LiftReservationState, RobotState, Team
from app.domain.hard_rules import report_robot_failure
from app.domain.state import StateError, SystemState
from app.lifts import LiftClient, LiftClientError, LiftUnavailable
from app.orchestrator.errors import LiftRideCancelled, LiftRideError, RobotRideFault
from app.orchestrator.models import LiftRideRequest, LiftRideResult
from app.robots.errors import RobotError, RobotLost, RobotOffline, RobotRejected
from app.robots.models import RobotRuntimeState
from app.robots.service import RobotService


class LiftRideOrchestrator:
    """Coordinates one robot through one lift ride."""

    def __init__(
        self,
        *,
        state: SystemState,
        robot_service: RobotService,
        lift_clients: dict[str, object],
        heartbeat_interval_s: float = 5.0,
        acquire_timeout_s: float = 180.0,
        robot_step_s: float = 1.0,
        robot_wait_timeout_s: float = 30.0,
        door_hold_s: float = 2.0,
        automatic_fallback: bool = False,
    ) -> None:
        self.state = state
        self.robot_service = robot_service
        self.lift_clients = lift_clients
        self.heartbeat_interval_s = heartbeat_interval_s
        self.acquire_timeout_s = acquire_timeout_s
        self.robot_step_s = robot_step_s
        self.robot_wait_timeout_s = robot_wait_timeout_s
        self.door_hold_s = door_hold_s
        self.automatic_fallback = automatic_fallback
        self.tick_robot = None
        self.progress = None
        self.on_ride_finished = None

    def run_ride(self, request: LiftRideRequest, *, check_running=None) -> LiftRideResult:
        if self.automatic_fallback:
            from app.operations.lift_routing import LiftRoutingCoordinator
            if not hasattr(self, 'routing'):
                self.routing = LiftRoutingCoordinator(self)
            return self.routing.run_ride(request, check_running=check_running)
        return self._run_attempt(request, check_running=check_running)

    def _run_attempt(self, request: LiftRideRequest, *, check_running=None,
                     allow_safe_reroute: bool = False) -> LiftRideResult:
        result = LiftRideResult(
            success=False,
            job_id=request.job_id,
            robot_id=request.robot_id,
            lift_id=request.lift_id,
        )
        generation = None
        execution_run_id = request.workflow_run_id or f'direct_{request.run_id}'
        direct_execution = request.workflow_run_id is None
        execution_claimed = False
        boarding_committed = False
        ordinary_command_id = None
        session_started = False
        session_clean = False
        lift_failure_reason = None
        def progress(phase):
            if self.progress:
                self.progress(request.job_id, phase)
        def check():
            if generation is not None and not boarding_committed and self.state.lift_routing_holds.get(request.lift_id):
                raise LiftUnavailable(f'lift {request.lift_id} has an operator routing hold')
            if generation is not None:
                if hasattr(lift, 'check_heartbeat'):
                    lift.check_heartbeat()
                self.state.require_execution(request.robot_id, request.job_id,
                    generation, execution_run_id)
                job = self.state.jobs[request.job_id]
                if job.cancelled_at is not None:
                    if not boarding_committed and ordinary_command_id is None:
                        raise LiftRideCancelled('service cancelled before lift boarding')
                elif job.state not in {JobState.ASSIGNED, JobState.AT_DOOR}:
                    raise LiftRideError("job interrupted; crossing authority revoked")
                elif check_running:
                    check_running()
            elif check_running:
                check_running()
        reservation = None
        adapter = None
        wait_request = None
        run_claimed = False
        try:
            check()
            self._validate_request(request)
            lift = self._lift_client(request.lift_id)
            adapter = self.robot_service.adapter_for(request.robot_id)
            adapter.robot.selected_lift_id = request.lift_id
            self.state.robots[request.robot_id].selected_lift_id = request.lift_id
            expected_pickup_level = level_from_lift_floor(request.pickup_floor)
            observed_level = adapter.status().level
            if observed_level != expected_pickup_level:
                raise LiftRideError(
                    f"robot {request.robot_id} is on level {observed_level}, "
                    f"not pickup level {expected_pickup_level}"
                )
            self._sync_robot_job(request.robot_id, request.job_id)
            generation = self.state.robots[request.robot_id].assignment_generation
            if request.assignment_generation is not None and request.assignment_generation != generation:
                raise LiftRideError('stale lift ride assignment generation')
            self.state.claim_execution(request.robot_id, request.job_id, generation, execution_run_id)
            execution_claimed = True
            self.state.claim_lift_run(request.job_id, request.run_id)
            run_claimed = True
            wait_request = self.state.enqueue_lift_wait(
                lift_id=request.lift_id, job_id=request.job_id, robot_id=request.robot_id,
                assignment_generation=generation, pickup_floor=request.pickup_floor,
                destination_floor=request.destination_floor, run_id=request.run_id)
            progress('waiting_for_lift')
            while reservation is None:
                check()
                observed_revision, wake = self.state.lift_wait_observation(request.lift_id)
                with self.state.lock:
                    owner = next((r for r in self.state.active_lift_reservations()
                        if r.lift_id == request.lift_id), None)
                if owner:
                    wake.wait(.25)
                    continue
                # Controller observation is outside the state lock. A queue
                # revision change makes this observation obsolete at grant.
                lift.ensure_available()
                check()
                reservation = self.state.try_grant_lift_wait(wait_request.id, observed_revision)
                if reservation is None:
                    wake.wait(.25)
            result.reservation_id = reservation.id
            result.add_event("reserved", f"reserved lift {request.lift_id} for {request.robot_id}")

            lift.ensure_available()
            check()
            progress("travelling_to_lift")
            ordinary_command_id = self.state.issue_command(request.robot_id, request.job_id,
                generation, execution_run_id, 'approach_lift', 'ELEV_WAIT', reservation.id)
            try:
                adapter.go_to_lift_wait(request.lift_id)
                self._wait_robot_ready(adapter, "move_to_lift_wait", result, check=check)
            finally:
                self.state.finish_command(request.robot_id, ordinary_command_id)
                ordinary_command_id = None
            result.add_event("robot_at_lift", f"{request.robot_id} reached lift wait point")

            check()
            progress("waiting_for_robot_mode")
            session_started = True
            session_options = {'heartbeat_interval_s': self.heartbeat_interval_s,
                'acquire_timeout_s': self.acquire_timeout_s}
            if isinstance(lift, LiftClient):
                session_options['check'] = check
            with lift.robot_mode_session(**session_options) as car:
                def wait_safe(floor):
                    return (car.wait_for_safe_door(floor, check=check) if isinstance(car, LiftClient)
                            else car.wait_for_safe_door(floor))
                def hold(seconds):
                    return (car.hold_door_for(seconds, check=check) if isinstance(car, LiftClient)
                            else car.hold_door_for(seconds))
                result.add_event("robot_mode", f"lift {request.lift_id} granted robot mode")
                car.ensure_available()
                check()
                car.call_floor(request.pickup_floor)
                progress("waiting_for_pickup")
                pickup_snapshot = wait_safe(request.pickup_floor)
                result.add_event("pickup_open", f"lift {request.lift_id} open at floor {request.pickup_floor}")

                reservation.transition_to(LiftReservationState.BOARDING)
                progress("boarding")
                hold(self.door_hold_s)
                pickup_snapshot = wait_safe(request.pickup_floor)
                check()
                self._install_crossing_guard(adapter, car, request.pickup_floor, reservation, check)
                with self.state.lock:
                    check()
                    board_command = self.state.issue_command(request.robot_id, request.job_id,
                        generation, execution_run_id, 'board_lift', 'ELEV_CAR', reservation.id)
                    boarding_committed = True
                try:
                    adapter.board_lift(doors_open=pickup_snapshot.safe_to_cross(request.pickup_floor),
                        lift_id=request.lift_id)
                    self._wait_robot_ready(adapter, "board_lift", result, check=check)
                finally:
                    self.state.finish_command(request.robot_id, board_command)
                adapter.robot.crossing_guard = None
                if not adapter.status().inside_lift:
                    raise LiftRideError(f"robot {request.robot_id} did not report inside lift after boarding")
                result.add_event("boarded", f"{request.robot_id} boarded lift {request.lift_id}")

                reservation.transition_to(LiftReservationState.RIDING)
                progress("riding")
                car.ensure_available()
                check()
                car.call_floor(request.destination_floor)
                destination_snapshot = wait_safe(request.destination_floor)
                result.add_event(
                    "destination_open",
                    f"lift {request.lift_id} open at floor {request.destination_floor}",
                )

                check()
                reconcile_command = self.state.issue_command(request.robot_id, request.job_id,
                    generation, execution_run_id, 'relocalize_after_ride',
                    str(request.destination_level), reservation.id, physical_continuation=True)
                try:
                    adapter.after_lift_ride(request.destination_level)
                    progress("localizing")
                    self._wait_robot_ready(adapter, "post_ride_reconcile", result, check=check, timeout_s=min(15.0, self.robot_wait_timeout_s))
                finally:
                    self.state.finish_command(request.robot_id, reconcile_command)

                reservation.transition_to(LiftReservationState.ALIGHTING)
                progress("alighting")
                # A VC-200 snapshot is not atomic and relocalization can outlive
                # the original door sample. Re-read and hold immediately before
                # crossing the threshold.
                destination_snapshot = wait_safe(request.destination_floor)
                hold(self.door_hold_s)
                destination_snapshot = wait_safe(request.destination_floor)
                check()
                self._install_crossing_guard(adapter, car, request.destination_floor, reservation, check)
                alight_command = self.state.issue_command(request.robot_id, request.job_id,
                    generation, execution_run_id, 'alight_lift', 'ELEV_WAIT',
                    reservation.id, physical_continuation=True)
                try:
                    adapter.alight_lift(doors_open=destination_snapshot.safe_to_cross(request.destination_floor),
                        lift_id=request.lift_id)
                    self._wait_robot_ready(adapter, "alight_lift", result, check=check)
                finally:
                    self.state.finish_command(request.robot_id, alight_command)
                adapter.robot.crossing_guard = None
                if adapter.status().inside_lift:
                    raise LiftRideError(f"robot {request.robot_id} still reports inside lift after alighting")
                adapter.robot.occupied_lift_id = None
                result.add_event("alighted", f"{request.robot_id} alighted at level {request.destination_level}")

            session_clean = True
            reservation.transition_to(LiftReservationState.RELEASING)
            self.state.release_lift_reservation(reservation.id, expected_job_id=request.job_id,
                expected_generation=generation, expected_run_id=request.run_id)
            result.add_event("released", f"released lift {request.lift_id}")

            if request.final_destination and self.state.jobs[request.job_id].cancelled_at is None:
                check()
                progress("travelling_to_destination")
                ordinary_command_id = self.state.issue_command(request.robot_id, request.job_id,
                    generation, execution_run_id, 'final_destination',
                    request.final_destination, reservation.id)
                try:
                    adapter.go_to_destination(request.final_destination)
                    self._wait_robot_ready(adapter, "go_to_destination", result, check=check)
                finally:
                    self.state.finish_command(request.robot_id, ordinary_command_id)
                    ordinary_command_id = None
                result.add_event("destination_reached", f"{request.robot_id} reached {request.final_destination}")
                if self.state.jobs[request.job_id].cancelled_at is None:
                    self._mark_job_at_destination(request.job_id)

            self._sync_domain_robot(request.robot_id)
            result.success = self.state.jobs[request.job_id].cancelled_at is None
            result.outcome = 'completed' if result.success else 'cancelled_stable'
            return result

        except LiftRideCancelled as exc:
            result.failure_reason = str(exc)
            result.outcome = 'cancelled_stable'
            result.add_event('cancelled_stable', str(exc))
        except LiftUnavailable as exc:
            result.failure_reason = str(exc)
            result.add_event("lift_unavailable", str(exc))
            if allow_safe_reroute:
                lift_failure_reason = str(exc)
            else:
                self._handle_lift_failure(request, str(exc))
        except RobotRideFault as exc:
            result.failure_reason = str(exc)
            result.add_event("robot_failure", str(exc))
            self._handle_robot_failure(request, str(exc), exc.state)
        except RobotLost as exc:
            result.failure_reason = str(exc)
            result.add_event("robot_failure", str(exc))
            self._handle_robot_failure(request, str(exc), RobotState.LOST)
        except RobotOffline as exc:
            result.failure_reason = str(exc)
            result.add_event("robot_failure", str(exc))
            self._handle_robot_failure(request, str(exc), RobotState.OFFLINE)
        except (RobotError, RobotRejected) as exc:
            result.failure_reason = str(exc)
            result.add_event("robot_failure", str(exc))
            self._handle_robot_failure(request, str(exc), RobotState.STUCK)
        except LiftClientError as exc:
            result.failure_reason = str(exc)
            result.add_event("lift_failure", str(exc))
            if allow_safe_reroute:
                lift_failure_reason = str(exc)
            else:
                self._handle_lift_failure(request, str(exc))
        except (StateError, LiftRideError, ValueError) as exc:
            result.failure_reason = str(exc)
            result.add_event("ride_failed", str(exc))
            self._handle_generic_failure(request, str(exc))
        finally:
            if run_claimed and not (allow_safe_reroute and lift_failure_reason):
                self.state.finish_lift_run(request.job_id, request.run_id)
            if adapter:
                adapter.robot.crossing_guard = None
            if reservation and reservation.active:
                if session_started and not session_clean:
                    try:
                        observed = lift.snapshot()
                        session_clean = (observed.mode_state.name == 'PASSENGER' and
                            not observed.control_enabled)
                    except Exception:
                        session_clean = False
                try:
                    robot_inside = bool((session_started and not session_clean) or
                        (adapter and (adapter.status().inside_lift or adapter.robot.crossing_uncertain)))
                except Exception:
                    robot_inside = reservation.state in {LiftReservationState.BOARDING, LiftReservationState.RIDING, LiftReservationState.ALIGHTING}
                if robot_inside:
                    if not any(h.related_robot_id == request.robot_id and h.job_id == request.job_id and h.team == Team.MAINTENANCE and h.status.value != 'resolved' for h in self.state.handoffs.values()):
                        self.state.create_handoff(job_id=request.job_id, team=Team.MAINTENANCE,
                            reason='crossing interrupted; verify car and threshold occupancy',
                            related_robot_id=request.robot_id, related_lift_id=request.lift_id, update_job=False)
                    result.add_event(
                        "reservation_retained",
                        f"retained {reservation.id}: {request.robot_id} may still occupy lift {request.lift_id}",
                    )
                else:
                    try:
                        reservation.transition_to(LiftReservationState.RELEASING)
                    except ValueError:
                        pass
                    try:
                        self.state.release_lift_reservation(reservation.id, expected_job_id=request.job_id,
                            expected_generation=generation, expected_run_id=request.run_id)
                        result.add_event("reservation_released", f"released reservation {reservation.id}")
                    except ValueError:
                        pass

            if lift_failure_reason:
                safe = False
                try:
                    status = adapter.status() if adapter else None
                    safe = bool(not boarding_committed and status and not status.busy and
                        not status.inside_lift and not adapter.robot.crossing_uncertain and
                        request.robot_id not in self.state.command_permits and
                        (not reservation or not reservation.active) and
                        (not session_started or session_clean))
                except Exception:
                    safe = False
                if safe:
                    if reservation and wait_request:
                        self.state.retry_lift_wait(wait_request.id, reservation.id)
                    result.outcome = 'reroute_safe'
                    result.add_event('cleanup_verified', 'robot outside; commands and lift session released')
                else:
                    self._handle_lift_failure(request, lift_failure_reason)
                    if run_claimed:
                        self.state.finish_lift_run(request.job_id, request.run_id)
                    result.add_event('cleanup_uncertain', 'lift reservation or robot position needs recovery')

            if execution_claimed and direct_execution and result.outcome != 'reroute_safe':
                self.state.finish_execution(request.robot_id, request.job_id,
                    generation, execution_run_id)
            if self.on_ride_finished:
                self.on_ride_finished()

        return result

    def _validate_request(self, request: LiftRideRequest) -> None:
        if request.job_id not in self.state.jobs:
            raise LiftRideError(f"unknown job {request.job_id}")
        if request.robot_id not in self.state.robots:
            raise LiftRideError(f"unknown robot {request.robot_id}")
        if request.lift_id not in self.lift_clients:
            raise LiftRideError(f"no lift client configured for lift {request.lift_id}")
        expected_level = level_from_lift_floor(request.destination_floor)
        if request.destination_level != expected_level:
            raise LiftRideError(
                f"destination floor {request.destination_floor} maps to level {expected_level}, "
                f"not level {request.destination_level}"
            )
        pickup_level = level_from_lift_floor(request.pickup_floor)
        if robot_level_has_manual_door(pickup_level) or robot_level_has_manual_door(request.destination_level):
            raise LiftRideError("robot ride cannot use a manual swing-door landing")

        job = self.state.jobs[request.job_id]
        if job.state not in {JobState.NEW, JobState.QUEUED, JobState.ASSIGNED, JobState.AT_DOOR}:
            raise LiftRideError(f"job {request.job_id} cannot ride from state {job.state.value}")
        if job.assigned_robot_id and job.assigned_robot_id != request.robot_id:
            raise LiftRideError(f"job {request.job_id} is assigned to {job.assigned_robot_id}, not {request.robot_id}")

    def _lift_client(self, lift_id: str) -> object:
        return self.lift_clients[lift_id]

    def _sync_robot_job(self, robot_id: str, job_id: str) -> None:
        domain_robot = self.state.robots[robot_id]
        if domain_robot.current_job_id and domain_robot.current_job_id != job_id:
            raise LiftRideError(f"domain robot {robot_id} is busy with {domain_robot.current_job_id}")
        if not domain_robot.current_job_id:
            self.state.assign_robot(job_id, robot_id)

        simulator = self.robot_service.get(robot_id)
        if getattr(simulator, "current_job_id", None) and simulator.current_job_id != job_id:
            raise LiftRideError(f"simulated robot {robot_id} is busy with {simulator.current_job_id}")
        if hasattr(simulator, "assign_job"):
            simulator.assign_job(job_id, laden=simulator.laden)

    def _install_crossing_guard(self, adapter, car, floor, reservation, check):
        def guard():
            check()
            if adapter.robot.selected_lift_id != reservation.lift_id:
                raise LiftUnavailable('robot selected a different lift')
            if not reservation.active:
                raise LiftUnavailable("crossing reservation is no longer active")
            sample = car.snapshot()
            if not sample.safe_to_cross(floor):
                raise LiftUnavailable("lift safety changed during crossing")
            # Renew the hold while crossing, without a blocking multi-second wait.
            if hasattr(car, 'hold_door'):
                car.hold_door()
            check()
        adapter.robot.crossing_guard = guard
        guard()

    def _wait_robot_ready(self, adapter: object, phase: str, result: LiftRideResult, *, check=lambda: None, timeout_s=None) -> None:
        elapsed = 0.0
        timeout_s = self.robot_wait_timeout_s if timeout_s is None else timeout_s
        while adapter.status().busy:
            check()
            if elapsed >= timeout_s:
                raise RobotRideFault(
                    f"robot {adapter.robot_id} did not finish {phase} within timeout",
                    state=RobotState.STUCK,
                )
            step = min(self.robot_step_s, timeout_s - elapsed)
            if self.tick_robot:
                self.tick_robot(adapter.robot_id, step)
            else:
                self.robot_service.get(adapter.robot_id).tick(step)
            elapsed += step
        check()
        status = adapter.status()
        if status.state in (RobotRuntimeState.BLOCKED, RobotRuntimeState.STUCK, RobotRuntimeState.OFFLINE, RobotRuntimeState.LOST):
            mapping = {
                RobotRuntimeState.BLOCKED: RobotState.BLOCKED,
                RobotRuntimeState.STUCK: RobotState.STUCK,
                RobotRuntimeState.OFFLINE: RobotState.OFFLINE,
                RobotRuntimeState.LOST: RobotState.LOST,
            }
            raise RobotRideFault(
                f"robot {adapter.robot_id} is {status.state.value}: {status.fault_reason}",
                state=mapping[status.state],
            )
        result.add_event(f"{phase}_complete", f"{adapter.robot_id} completed {phase}", {"elapsed_s": elapsed})

    def _mark_job_at_destination(self, job_id: str) -> None:
        job = self.state.jobs[job_id]
        if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and job.state == JobState.ASSIGNED:
            job.transition_to(JobState.AT_DOOR, message="robot reached guest door")

    def _handle_lift_failure(self, request: LiftRideRequest, reason: str) -> None:
        job = self.state.jobs.get(request.job_id)
        if not job:
            return
        if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and job.state not in {JobState.WITH_HUMAN, JobState.DONE, JobState.FAILED}:
            self.state.create_handoff(
                job_id=job.id,
                team=Team.HOUSEKEEPING,
                reason=f"lift {request.lift_id} unavailable during delivery: {reason}",
                related_lift_id=request.lift_id,
                pms_status_required="accepted" if job.source.value == "pms" else None,
            )
        if job.type in {JobType.LOGISTICS_RUN, JobType.RETURN_TO_DOCK} and job.state not in {JobState.DONE, JobState.FAILED, JobState.WITH_HUMAN}:
            job.fail(f'lift {request.lift_id} unavailable: {reason}')
        self.state.create_handoff(
            job_id=job.id,
            team=Team.MAINTENANCE,
            reason=f"inspect lift {request.lift_id}: {reason}",
            related_robot_id=request.robot_id,
            related_lift_id=request.lift_id,
            update_job=False,
        )

    def _handle_robot_failure(self, request: LiftRideRequest, reason: str, failure_state: RobotState) -> None:
        status = self.robot_service.adapter_for(request.robot_id).status()
        report_robot_failure(
            self.state,
            robot_id=request.robot_id,
            failure_state=failure_state,
            reason=reason,
            related_lift_id=request.lift_id,
            floor=None if status.inside_lift else lift_floor_from_level(status.level),
        )

    def _sync_domain_robot(self, robot_id: str) -> None:
        status = self.robot_service.adapter_for(robot_id).status()
        robot = self.state.robots[robot_id]
        robot.battery_pct = status.battery_pct
        robot.current_level = status.level
        robot.active_map_level = status.active_map_level
        robot.nearest_waypoint = status.nearest_waypoint
        robot.current_point = status.point
        robot.laden = status.laden
        robot.selected_lift_id = getattr(self.robot_service.get(robot_id), 'selected_lift_id', None)
        robot.occupied_lift_id = getattr(self.robot_service.get(robot_id), 'occupied_lift_id', None)
        if status.current_job_id:
            robot.current_job_id = status.current_job_id

    def _handle_generic_failure(self, request: LiftRideRequest, reason: str) -> None:
        if request.job_id not in self.state.jobs:
            return
        job = self.state.jobs[request.job_id]
        if job.type in (JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY) and job.state not in {JobState.WITH_HUMAN, JobState.DONE, JobState.FAILED}:
            self.state.create_handoff(
                job_id=job.id,
                team=Team.HOUSEKEEPING,
                reason=f"lift ride failed: {reason}",
                related_robot_id=request.robot_id,
                related_lift_id=request.lift_id,
                pms_status_required="accepted" if job.source.value == "pms" else None,
            )
