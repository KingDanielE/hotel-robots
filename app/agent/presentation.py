"""Staff-facing text derived only from tool outcomes and reconciled facts."""

from collections import Counter

from app.agent.models import _jsonable
from app.domain.jobs import utc_now


def readable(value):
    return str(value).replace("_", " ")


def section(title, **facts):
    return {"title": title, "facts": [
        {"label": readable(key).capitalize(), "value": str(value)}
        for key, value in facts.items() if value is not None and value != ""
    ]}


def present(calls, facts, errors=(), *, changed=False):
    """Use final facts for current status; label action-time evidence explicitly."""
    facts = _jsonable(facts)
    domain = facts.get("domain", {})
    jobs = {job["id"]: job for job in domain.get("jobs", [])}
    recoveries = {r['id']: r for r in domain.get('cancellation_recoveries', [])}
    handoffs = domain.get("handoffs", [])
    robots = domain.get("telemetry", [])
    workflows = {w["job_id"]: w for w in domain.get("workflows", [])}
    waiting_jobs = {w['job_id']: w for w in domain.get('lift_wait_queue', [])}
    waiting_robots = {w['robot_id']: w for w in domain.get('lift_wait_queue', [])}
    details, outcomes = [], []
    job_ids, robot_ids = set(), set()
    queries = set()
    notices = []

    def outcome(status, summary):
        summary = summary.strip()
        if summary and summary[-1] not in ".!?":
            summary += "."
        outcomes.append((status, summary))

    def show_job(job_id):
        if not job_id or job_id in job_ids:
            return
        job_ids.add(job_id)
        job = jobs.get(job_id)
        if not job:
            outcome("unconfirmed", f"Current status of {job_id} could not be confirmed. Check the job list.")
            details.append(section("Job status", job_reference=job_id, status="Unconfirmed"))
            return
        state = job.get("state")
        target = f"Delivery to room {job['room']}" if job.get("room") else f"Job {job_id}"
        if job.get("type") == "return_to_dock":
            target = "Dock return"
        owner = job.get("assigned_team") or job.get("assigned_robot_id")
        reason = job.get("failure_reason")
        recovery = recoveries.get(job.get('cancellation_recovery_id'))
        next_action = None
        if state == "done":
            status, summary = "completed", f"{target} is completed."
        elif state == "with_human":
            status, summary = "handed_off", f"{target} is with {readable(owner) if owner else 'hotel staff'}."
            if reason:
                summary += f" {reason}"
        elif state == "failed":
            cancelled = (reason or "").startswith("cancelled:")
            status = "cancelled" if cancelled else "failed"
            summary = f"{target} is {status}."
            if reason:
                summary += f" {reason}"
        elif state == "queued":
            status, summary = "queued", f"{target} is queued."
            history = job.get("history", [])
            reason = history[-1].get("message") if history else reason
            if reason:
                summary += " " + reason
        elif state == "at_door":
            status, summary = "accepted", f"{target} is at the door."
            if job.get("room"):
                next_action = "Confirm Guest received after the guest receives the delivery."
        elif state == "assigned":
            status = "accepted"
            summary = f"{target} is assigned to {readable(owner)}." if owner else f"{target} is assigned."
            wait = waiting_jobs.get(job_id)
            if wait:
                where = ('either elevator' if wait.get('routing_status') == 'waiting_for_available_lift'
                    else f"Elevator {wait['lift_id']}")
                summary += (f" Waiting for {where}: queue position {wait['position']}, "
                    f"{wait['priority']} priority.")
        else:
            status, summary = "information", f"{target} is {readable(state or 'unconfirmed')}."
        workflow = workflows.get(job_id, {})
        wait = waiting_jobs.get(job_id, {})
        if workflow.get("status") == "active" and workflow.get("phase") == "awaiting_load" and state == "assigned":
            next_action = "Confirm Cart loaded after staff load the cart."
        # A completed movement workflow can still be waiting for staff to unload.
        if workflow.get("status") == "completed" and workflow.get("phase") == "awaiting_unload" and state == "at_door":
            next_action = "Confirm Cart unloaded after staff unload the cart."
        related = [h for h in handoffs if h.get("job_id") == job_id and h.get("status") != "resolved"]
        if related and state == "failed":
            next_action = "Staff follow-up: " + "; ".join(
                f"{readable(h.get('team', 'hotel staff'))}: {h.get('reason', 'open handoff')}" for h in related)
        if next_action:
            summary += " " + next_action
        if recovery:
            phase = recovery['phase']
            robot_name = readable(recovery['robot_id']).title()
            if phase == 'returning':
                summary += (f" {robot_name} is returning to {recovery.get('target_point') or 'the recovery point'}"
                    f" on level {recovery.get('target_level') or '?'}.")
            elif phase == 'awaiting_cargo':
                summary += f" {robot_name} is awaiting staff cargo recovery and remains unavailable."
            elif phase in {'manual_required', 'restart_quarantined'}:
                summary += f" {robot_name} needs manual recovery: {recovery.get('failure_reason') or 'staff inspection required'}."
            elif phase != 'completed':
                summary += f" {robot_name} cancellation recovery is {readable(phase)}."
        outcome(status, summary)
        history = job.get("history", [])
        details.append(section(target, job_reference=job_id,
            request=job.get("load_description") or job.get("item_text"),
            job_status=readable(state or "unconfirmed"), assigned_to=readable(owner) if owner else None,
            priority=readable(job.get("priority", "normal")), origin=job.get("origin_point"),
            destination=job.get("destination_point"), destination_level=job.get("destination_level"),
            reason=reason, latest_progress=history[-1].get("message") if history else None,
            workflow_phase=readable(workflow["phase"]) if workflow.get("phase") else None,
            lift_queue_position=wait.get('position'), lift_queue_priority=wait.get('priority'),
            lift_queue_sequence=wait.get('sequence'), lift_queue_blocker=readable(wait['blocking_reason']) if wait else None,
            selected_lift=wait.get('lift_id'), previous_lift=wait.get('previous_lift_id'),
            reroute_reason=wait.get('reroute_reason'), route_revision=wait.get('route_revision'),
            completed_task=job.get("parent_job_id"),
            recovery_id=recovery.get('id') if recovery else None,
            recovery_phase=readable(recovery['phase']) if recovery else None,
            recovery_job=recovery.get('recovery_job_id') if recovery else None,
            recovery_target=f"{recovery.get('target_point')} on level {recovery.get('target_level')}" if recovery and recovery.get('target_point') else None,
            recovery_cargo=readable(recovery['cargo_state']) if recovery else None,
            next_action=next_action))
        for h in related:
            details.append(section("Staff handoff", team=readable(h.get("team", "")),
                job_reference=job_id, status=readable(h.get("status", "")), reason=h.get("reason")))

    for call in calls:
        name, args = call.name, call.arguments
        if call.error:
            continue  # Included once in the error section below.
        result = call.result or {}
        queries.add(name)
        for item in result.get("results", []):
            action = item.get("action", "unconfirmed")
            requested = item.get("requested_fields") or args
            item_label = f"Item {item['input_index']}" if item.get("input_index") else "Recorded action"
            details.append(section(item_label, action=readable(action), priority=readable(item.get("priority")) if item.get("priority") else None,
                job_reference=item.get("job_id"), reason=item.get("reason"),
                requested_room=requested.get("room"), requested_item=requested.get("item_text") or requested.get("load_description"),
                team=readable(item["team"]) if item.get("team") else None))
            if action in {"rejected", "needs_clarification", "failed"}:
                status = "needs_clarification" if action == "needs_clarification" else "failed"
                prefix = "One detail is needed" if status == "needs_clarification" else "Request " + action
                outcome(status, f"{item_label}: {prefix}: {item.get('reason') or 'check the request details'}")
            elif action == "not_submitted":
                outcome("needs_clarification", f"{item_label}: Not submitted — awaiting details for the list.")
            if item.get("job_id"):
                show_job(item["job_id"])
            elif action not in {"rejected", "needs_clarification", "failed"}:
                outcome("information", item.get("reason") or "Action recorded; see details.")
        if args.get("job_id"):
            show_job(args["job_id"])
        job = result.get("job") or {}
        if job:
            show_job(job.get("job_id") or job.get("id"))
        if result.get("action"):
            details.append(section("Recorded action", action=readable(result["action"]),
                job_reference=args.get("job_id")))
        if result.get('action') == 'report_lift_fault':
            incident = result.get('incident') or {}
            details.append(section(f"Elevator {incident.get('lift_id', '?')} routing hold",
                reason=incident.get('reason'), affected_jobs=', '.join(incident.get('affected_job_ids') or [])))
            outcome('information', f"Elevator {incident.get('lift_id', '?')} is held for routing; "
                f"job {result.get('job_id', '?')} remains {readable(result.get('job_state', 'recorded'))}.")
        for item in result.get("dispatch_results", []) + result.get("promoted", []):
            show_job(item.get("job_id"))
        if name == "check_job_status" and not args.get("job_id"):
            for job_id in jobs:
                show_job(job_id)
            if not jobs:
                outcome("information", "There are no recorded jobs.")
        if args.get("robot_id"):
            robot_ids.add(args["robot_id"])

    broad = "explain_operations_state" in queries
    if broad:
        for job_id, job in jobs.items():
            if job.get("state") != "done":
                show_job(job_id)
    if broad or "check_fleet_status" in queries:
        robot_ids.update(r["robot_id"] for r in robots)
        assigned = sum(bool(r.get("current_job_id")) for r in domain.get("robots", []))
        outcome("information", f"Fleet status: {assigned} of {len(robots)} robots are assigned.")
    for robot in robots:
        if robot["robot_id"] not in robot_ids:
            continue
        wait = waiting_robots.get(robot['robot_id'], {})
        details.append(section(robot.get("name") or readable(robot["robot_id"]),
            robot_reference=robot["robot_id"], status=readable(robot.get("state", "unconfirmed")),
            level=robot.get("level"), battery=f"{robot['battery_pct']}%" if 'battery_pct' in robot else None,
            charging='Yes' if (robot.get('charging') or {}).get('active') else None,
            ready_for_delivery='Yes' if (robot.get('charging') or {}).get('ready_for_delivery') else None,
            job_reference=robot.get("current_job_id"), fault=robot.get("fault_reason"),
            lift_queue_position=wait.get('position'), lift_queue_priority=wait.get('priority')))
        charge = robot.get('charging') or {}
        if charge.get('active'):
            readiness = ('eligible for delivery work' if charge.get('ready_for_delivery') else
                'needs 20% to take delivery work')
            message = f"{robot.get('name', readable(robot['robot_id']))} is charging at the ground-floor dock, {robot['battery_pct']}%; {readiness}."
            if charge.get('clock_mode') == 'simulation':
                message += ' Charging progresses when simulation time advances.'
            outcome('information', message)
        if robot.get("fault_reason") or robot.get("state") in {"offline", "stuck", "lost", "blocked"}:
            notices.append(f"{readable(robot['robot_id'])}: {robot.get('fault_reason') or readable(robot['state'])}.")
    if broad or "check_lift_status" in queries or "report_lift_fault" in queries:
        for lift in facts.get("lifts", []):
            label = f"Elevator {lift.get('lift_id', '?')}"
            description = ('on routing hold' if lift.get('routing_hold') else
                readable(lift.get("status", "unconfirmed")))
            reservation = lift.get("active_reservation") or {}
            lift_waiting = lift.get('lift_wait_queue', [])
            details.append(section(label, status=description, floor=lift.get("current_floor"),
                reason=lift.get('routing_hold') or lift.get("error") or ", ".join(lift.get("status_flags", [])),
                reserved_for_job=reservation.get("job_id"), reserved_for_robot=reservation.get("robot_id"),
                reservation_state=readable(reservation["state"]) if reservation.get("state") else None,
                waiting_order=', '.join(f"{item['position']}: {item['job_id']} ({item['priority']})" for item in lift_waiting)))
            lift_summary = f"{label} is {description}."
            if reservation:
                lift_summary = (f"{label} is reserved for {reservation.get('job_id', 'a job')} "
                    f"({reservation.get('robot_id', 'a robot')}); controller reports {description}.")
            outcome("unconfirmed" if lift.get("status") == "unreachable" else "information", lift_summary)
            if lift.get("error") or lift.get("status") in {"out_of_service", "inspection", "fault", "unreachable"}:
                notices.append(lift_summary)
            elif reservation:
                notices.append(lift_summary)
        if not facts.get("lifts"):
            outcome("unconfirmed", "Lift status is unavailable.")
    if broad or "list_handoffs" in queries:
        open_handoffs = [h for h in handoffs if h.get("status") != "resolved"]
        outcome("information", f"There are {len(open_handoffs)} open staff handoffs.")
        for h in handoffs:
            if h.get("job_id") not in job_ids:
                details.append(section("Staff handoff", team=readable(h.get("team", "")),
                    job_reference=h.get("job_id"), status=readable(h.get("status", "")), reason=h.get("reason")))

    all_errors = list(dict.fromkeys([c.error for c in calls if c.error] + list(errors)))
    if all_errors:
        details.append(section("Request issue", reason="; ".join(all_errors),
            next_action="Check the job list before submitting the request again."))
        outcome("failed", "I couldn't finish the request: " + "; ".join(all_errors))
    if not outcomes:
        if calls:
            outcome("unconfirmed", "I couldn't confirm the outcome. Check the job list before submitting again.")
        else:
            outcome("needs_clarification", "What room, item, job ID, robot ID, or fault should I act on?")

    counts = Counter(status for status, _ in outcomes)
    unique = list(dict.fromkeys(summary for _, summary in outcomes))
    operational = set(counts) - {"information"}
    status = next(iter(operational)) if len(operational) == 1 else ("partial" if operational else "information")
    if all_errors and any(key not in {"failed", "needs_clarification", "unconfirmed"} for key, _ in outcomes):
        status = "partial"
    attention = [s for key, s in outcomes if key in {"failed", "needs_clarification", "handed_off", "unconfirmed", "cancelled", "queued"} or "Confirm " in s]
    if queries == {"explain_operations_state"} and not all_errors:
        open_jobs = sum(j.get("state") not in {"done", "failed"} for j in jobs.values())
        open_handoffs = sum(h.get("status") != "resolved" for h in handoffs)
        summary = f"Current operations: {open_jobs} open jobs and {open_handoffs} open staff handoffs."
        if attention:
            summary += " " + " ".join(dict.fromkeys(attention))
    elif len(unique) == 1:
        summary = unique[0]
    elif len(" ".join(unique).split()) <= 30:
        summary = " ".join(unique)
    else:
        labels = {"information": "status updates", "needs_clarification": "need clarification", "handed_off": "with staff"}
        summary = "; ".join(f"{count} {labels.get(key, readable(key))}" for key, count in counts.items()) + "."
        # Keep blockers and staff actions visible even for multiple requests.
        summary += " " + (" ".join(dict.fromkeys(attention)) if attention else "See details for each result.")
    if notices:
        summary += " " + " ".join(note for note in dict.fromkeys(notices) if note not in summary)
    if changed:
        details.insert(0, section("Status update", note="State changed while preparing this reply. Job and equipment status below use the latest checked facts; recorded actions describe earlier results."))
    return dict(summary=summary.strip(), status=status, details=details, observed_at=utc_now().isoformat())
