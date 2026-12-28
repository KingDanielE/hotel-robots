"""Choose a lift for a logical ride while retaining its original queue place."""

from dataclasses import replace
import time

from app.domain.constants import JobSource, JobState, JobType, Team
from app.domain.state import StateError
from app.orchestrator.models import LiftRideEvent, LiftRideResult


class LiftRoutingCoordinator:
    def __init__(self, orchestrator):
        self.ride = orchestrator
        self.state = orchestrator.state
        self.retry_after: dict[str, float] = {}

    def observe(self) -> list[str]:
        eligible = []
        for lift_id in ('1', '2'):
            client = self.ride.lift_clients.get(lift_id)
            if client is None:
                continue
            with self.state.lock:
                hold = self.state.lift_routing_holds.get(lift_id)
            if hold:
                self._health(lift_id, 'operator_hold', hold)
                continue
            if time.monotonic() < self.retry_after.get(lift_id, 0):
                continue
            try:
                client.ensure_available()
            except Exception as exc:
                self._health(lift_id, 'unavailable', str(exc))
            else:
                self._health(lift_id, 'available', None)
                eligible.append(lift_id)
        return eligible

    def _health(self, lift_id: str, status: str, reason: str | None) -> None:
        with self.state.lock:
            value = {'status': status, 'reason': reason}
            if self.state.lift_health.get(lift_id) != value:
                self.state.lift_health[lift_id] = value
                self.state._next_lift_revision(lift_id)

    def report_fault(self, lift_id: str, reason: str) -> dict:
        if lift_id not in self.ride.lift_clients:
            raise StateError(f'unknown lift {lift_id}')
        with self.state.lock:
            self.state.lift_routing_holds[lift_id] = reason
            self.state.lift_health[lift_id] = {'status': 'operator_hold', 'reason': reason}
            self.state._next_lift_revision(lift_id)
            affected = [request.job_id for request in self.state.lift_wait_requests.values()
                if request.lift_id == lift_id and request.status == 'waiting']
            self.state.lift_incidents[lift_id] = {'status': 'open', 'reason': reason,
                'affected_job_ids': affected}
        return {'lift_id': lift_id, 'status': 'operator_hold', 'reason': reason,
            'affected_job_ids': affected}

    def clear_hold(self, lift_id: str) -> None:
        client = self.ride.lift_clients[lift_id]
        if hasattr(client, 'ensure_available'):
            client.ensure_available()
        else:
            sample = client.snapshot()
            if sample.has_blocking_fault:
                raise StateError(f'lift {lift_id} is still unavailable')
        with self.state.lock:
            self.state.lift_routing_holds.pop(lift_id, None)
            if lift_id in self.state.lift_incidents:
                self.state.lift_incidents[lift_id]['status'] = 'cleared'
            self.state._next_lift_revision(lift_id)
        self._health(lift_id, 'available', None)

    def run_ride(self, request, *, check_running=None):
        accumulated: list[LiftRideEvent] = []
        selected = request.lift_id
        try:
            while True:
                if check_running:
                    check_running()
                eligible = self.observe()
                with self.state.lock:
                    waiting = next((item for item in self.state.lift_wait_requests.values()
                        if item.job_id == request.job_id and item.run_id == request.run_id and
                        item.status == 'waiting'), None)
                    if waiting:
                        selected = waiting.lift_id
                choice = selected if selected in eligible else next((item for item in eligible
                    if item != selected), None)
                if choice is None:
                    # A healthy but occupied car remains eligible and is queued below.
                    # No eligible car means the controllers/holds cannot serve this route.
                    result = self._no_service_result(request, selected)
                    result.events = accumulated + result.events
                    return result
                if waiting:
                    if choice != selected and self.ride.progress:
                        self.ride.progress(request.job_id, 'rerouting_lift')
                    self.state.transfer_lift_wait(waiting.id, choice,
                        f'lift {selected} unavailable; route to lift {choice}' if choice != selected else 'lift available',
                        expected_assignment=waiting.assignment_generation,
                        expected_route_revision=waiting.route_revision,
                        eligible_lift_ids=eligible)
                selected = choice
                result = self.ride._run_attempt(replace(request, lift_id=selected),
                    check_running=check_running, allow_safe_reroute=True)
                accumulated.extend(result.events)
                if result.outcome != 'reroute_safe':
                    result.events = accumulated
                    return result
                # A failed preboarding session must not be retried rapidly on
                # the same controller. Reobserve it after a short quiet period.
                self.retry_after[selected] = time.monotonic() + 3.0
                self._health(selected, 'unavailable', result.failure_reason)
        except Exception:
            self.state.finish_lift_run(request.job_id, request.run_id)
            raise

    def _no_service_result(self, request, selected: str) -> LiftRideResult:
        reason = 'neither elevator can serve this route'
        result = LiftRideResult(success=False, job_id=request.job_id,
            robot_id=request.robot_id, lift_id=selected, failure_reason=reason,
            outcome='no_available_lift')
        with self.state.lock:
            robot = self.ride.robot_service.get(request.robot_id)
            status = robot.robot_status()
            uncertain = (status.inside_lift or robot.crossing_uncertain or
                any(r.active and r.robot_id == request.robot_id
                    for r in self.state.lift_reservations.values()))
            if uncertain:
                self.ride._handle_lift_failure(request, reason)
                result.outcome = 'recovery_required'
                result.add_event('occupancy_uncertain', 'retain the car reservation for verified recovery')
            else:
                job = self.state.jobs[request.job_id]
                if (job.type in {JobType.PMS_DELIVERY, JobType.CHAT_DELIVERY} and
                    job.state not in {JobState.WITH_HUMAN, JobState.DONE, JobState.FAILED}):
                    self.state.create_handoff(job_id=job.id, team=Team.HOUSEKEEPING,
                        reason=reason, pms_status_required='accepted'
                        if job.source == JobSource.PMS else None)
                elif job.type in {JobType.LOGISTICS_RUN, JobType.RETURN_TO_DOCK} and job.state not in {
                    JobState.DONE, JobState.FAILED, JobState.WITH_HUMAN}:
                    job.fail(reason)
                for lift_id in self.ride.lift_clients:
                    health = self.state.lift_health.get(lift_id, {})
                    fault = health.get('reason') or 'controller unavailable'
                    maintenance_reason = f'inspect lift {lift_id}: {fault}'
                    if not any(h.job_id == job.id and h.team == Team.MAINTENANCE and
                        h.related_lift_id == lift_id and h.status.value != 'resolved'
                        for h in self.state.handoffs.values()):
                        self.state.create_handoff(job_id=job.id, team=Team.MAINTENANCE,
                            reason=maintenance_reason, related_lift_id=lift_id,
                            update_job=False)
                result.add_event('no_available_lift', reason)
            self.state.finish_lift_run(request.job_id, request.run_id)
        if self.ride.on_ride_finished:
            self.ride.on_ride_finished()
        return result
