"""Independent release 1.1 audit; no product changes or release evidence overwrite.

Run from the repository root: python tools/audit_release_guarantees.py
Exit 1 means a guarantee probe failed; exit 2 means probe infrastructure failed.
Scheduling hooks pause real execution at boundaries, without replacing decisions.
"""
from pathlib import Path
import json
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import review_edge_cases as review


def agent_before_baseline():
    r = review.runtime()
    created = review.delivery(r)
    reached, resume = threading.Event(), threading.Event()
    original = r.agent_runner._grounding_state
    first = True
    replies, errors = [], []

    def grounding():
        nonlocal first
        if first:
            first = False
            reached.set()
            if not resume.wait(5):
                raise RuntimeError('baseline barrier timed out')
        return original()

    def answer():
        try:
            replies.append(r.agent_runner.handle_message("what's happening and why?"))
        except Exception as exc:
            errors.append(repr(exc))

    r.agent_runner._grounding_state = grounding
    worker = threading.Thread(target=answer, daemon=True)
    worker.start()
    try:
        if not reached.wait(5):
            raise RuntimeError('agent never reached baseline barrier')
        r.operations.force_current_job_fail(created.robot_id, 'fault after tool read before baseline')
        resume.set()
        worker.join(5)
        if worker.is_alive() or errors or not replies:
            raise RuntimeError(f'agent worker failed: {errors}')
        observation = dict(reply=replies[0].reply, actual_state=r.state.jobs[created.job_id].state.value,
                           actual_handoffs=len(r.state.handoffs))
        review.require(f'{created.job_id} is assigned' not in replies[0].reply, observation)
        return observation
    finally:
        resume.set()
        worker.join(5)
        r.operations.close()


def original_unversioned_fault():
    r = review.runtime()
    try:
        a = review.delivery(r)
        r.agent_runner.tools.cancel_job(job_id=a.job_id)
        r.operations.recover_robot(a.robot_id, confirmed=True, note='staff removed A cargo at dock')
        b = review.delivery(r, '401')
        if a.robot_id != b.robot_id:
            raise RuntimeError('fixture did not reuse robot')
        r.operations.force_current_job_fail(a.robot_id, f'delayed report for {a.job_id}')
        observation = dict(old_job=a.job_id, new_job=b.job_id,
                           new_job_state=r.state.jobs[b.job_id].state.value,
                           contract='Original call omits the newly supported ownership preconditions')
        review.require(observation['new_job_state'] == 'assigned', observation)
        return observation
    finally:
        r.operations.close()


def original_ephemeral_restart():
    service = review.MockPmsService()
    service.requests = [service.requests[0], service.requests[0]]
    # The original test recreated the runtime without a database. Make the
    # absence of external configuration explicit for this compatibility probe.
    with patch.dict(review.os.environ):
        review.os.environ.pop('HOTEL_STATE_DB', None)
        r = review.runtime(service=service)
        try:
            r.pms_poller.poll_once()
            job = next(iter(r.state.jobs.values()))
            job.transition_to(review.JobState.AT_DOOR)
            r.operations.complete_job(job.id, 'guest_received')
            completed_status = service.status_updates[-1].status
        finally:
            r.operations.close()
        restored = review.runtime(service=service)
        try:
            restored.pms_poller.poll_once()
            observation = dict(original_job=job.id, restored_jobs=list(restored.state.jobs),
                               original_partner_status=completed_status,
                               partner_status_after_restart=service.status_updates[-1].status,
                               contract='No database path or HOTEL_STATE_DB; intentionally ephemeral')
            review.require(job.id in restored.state.jobs and service.status_updates[-1].status == 'completed', observation)
            return observation
        finally:
            restored.operations.close()


def rollback_during_boarding():
    # Pause after the last crossing guard releases the aggregate lock. The
    # controller remains safe; this probes rollback isolation, not a door race.
    with tempfile.TemporaryDirectory() as directory:
        r = review.runtime(service=review.MockPmsService(), database_path=str(Path(directory) / 'state.sqlite3'))
        created = review.delivery(r)
        robot = r.robot_service.get(created.robot_id)
        checked, permit_commit, boarded, rollback_finished = (threading.Event() for _ in range(4))
        original_check, original_tick = robot._check_crossing, robot.tick
        first_guard = True
        commits, errors, results = [], [], []

        def checked_crossing():
            nonlocal first_guard
            original_check()
            if first_guard and robot._target_waypoint == 'ELEV_CAR' and robot._move_remaining_s == 0:
                first_guard = False
                checked.set()
                if not permit_commit.wait(5):
                    raise RuntimeError('crossing commit barrier timed out')

        def tick(seconds):
            target = robot._target_waypoint
            original_tick(seconds)
            if target == 'ELEV_CAR' and robot.inside_lift:
                commits.append(dict(inside_lift=robot.inside_lift, waypoint=robot.nearest_waypoint))
                if len(commits) == 1:
                    boarded.set()
                    if not rollback_finished.wait(5):
                        raise RuntimeError('rollback barrier timed out')

        def interrupt_outbox(*args):
            permit_commit.set()
            if not boarded.wait(5):
                raise RuntimeError('robot did not commit during PMS transaction')
            raise ValueError('injected interruption before PMS outbox enqueue')

        def ride():
            try:
                results.append(review.ride(r, created))
            except Exception as exc:
                errors.append(repr(exc))

        robot._check_crossing, robot.tick = checked_crossing, tick
        worker = threading.Thread(target=ride, daemon=True)
        worker.start()
        try:
            if not checked.wait(5):
                raise RuntimeError('ride did not reach crossing completion guard')
            r.pms_poller._post_status = interrupt_outbox
            try:
                r.pms_poller.poll_once()
            except ValueError as exc:
                if str(exc) != 'injected interruption before PMS outbox enqueue':
                    raise
            else:
                raise RuntimeError('expected PMS interruption was not raised')
            observation = dict(inside_at_first_commit=commits[0]['inside_lift'],
                               inside_after_rollback=robot.inside_lift,
                               waypoint_after_rollback=robot.nearest_waypoint,
                               uncertain_after_rollback=robot.crossing_uncertain,
                               reservations_after_rollback=len(r.state.active_lift_reservations()),
                               pms_jobs_after_rollback=sum(bool(j.pms_request_id) for j in r.state.jobs.values()))
            rollback_finished.set()
            worker.join(5)
            if worker.is_alive() or errors or not results:
                raise RuntimeError(f'ride worker failed: {errors}')
            observation.update(boarding_completions=len(commits), ride_success=results[0].success)
            review.require(observation['inside_after_rollback'] and len(commits) == 1, observation)
            return observation
        finally:
            permit_commit.set()
            rollback_finished.set()
            worker.join(5)
            r.operations.close()


def main():
    # Preserve both original failure evidence and the packaged release evidence.
    original_write = Path.write_text
    replay_path = ROOT / 'logs/guarantee-audit-2026-09-24-replay.json'
    def write_evidence(path, text, *args, **kwargs):
        if path == ROOT / 'logs/guardrails-verification-2026-09-21.json':
            path = replay_path
            value = json.loads(text)
            value['review_date'] = '2026-09-24'
            value['method'] += '; current runner replay with documented new preconditions'
            text = json.dumps(value, indent=2)
        return original_write(path, text, *args, **kwargs)
    review.RESULTS.clear()
    with patch.object(Path, 'write_text', write_evidence):
        replay_exit = review.main()
    print(f'Actual replay evidence: {replay_path}')
    review.RESULTS.clear()
    review.check('Original unversioned delayed failure after robot reuse (compatibility limitation)', original_unversioned_fault)
    review.check('Original runtime restart without persistence (configuration limitation)', original_ephemeral_restart)
    review.check('Agent fault between tool read and baseline capture (new boundary)', agent_before_baseline)
    review.check('PMS rollback overlaps checked boarding completion (new combined interleaving)', rollback_during_boarding)
    path = ROOT / 'logs/guarantee-audit-2026-09-24-adversarial.json'
    path.write_text(json.dumps(dict(review_date='2026-09-24', results=review.RESULTS), indent=2), encoding='utf-8')
    print(f'Adversarial evidence: {path}')
    if any(x['verdict'] == 'PROBE_ERROR' for x in review.RESULTS):
        return 2
    return int(bool(replay_exit) or any(x['verdict'] == 'FAIL' for x in review.RESULTS))


if __name__ == '__main__':
    sys.exit(main())
