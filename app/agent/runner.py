"""Agent runner with a deterministic planning seam."""

from __future__ import annotations

import re
import threading
import json
from uuid import uuid4
from dataclasses import asdict
from typing import Protocol

from app.agent.audit import AgentAuditLog
from app.agent.models import AgentResponse, PlannedToolCall
from app.agent.presentation import present
from app.agent.openai_model import AgentModelError
from app.agent.provider_errors import ProviderError
from app.agent.tools import AgentToolError, AgentTools


class AgentModel(Protocol):
    def plan(self, message: str, tool_names: list[str]) -> list[PlannedToolCall]:
        ...

    def answer(self, message: str, tool_results: list[dict], errors: list[str]) -> str:
        ...


class HeuristicAgentModel:
    """Explicit offline test/demo substitute; never the production default."""

    model = "offline-heuristic-test-only"

    def plan(self, message: str, tool_names: list[str]) -> list[PlannedToolCall]:
        self.list_error = None
        if _looks_like_task_list(message):
            tasks = _parse_task_list(message)
            if tasks is None:
                self.list_error = "Please number each delivery or Logistics task and include its room or route and item or load. Nothing was submitted."
                return []
            return [PlannedToolCall("create_job_batch", {"tasks": tasks})]
        text = message.lower()
        job_match = re.search(r"\b(job_[a-f0-9]{12})\b", message)

        if any(phrase in text for phrase in ("what's happening", "what is happening", "whats happening", "what’s happening")):
            return [PlannedToolCall("explain_operations_state")]
        if "fleet" in text or "robot status" in text or text.strip() in {"status", "robots"}:
            return [PlannedToolCall("check_fleet_status")]
        if "handoff" in text and "list" in text:
            return [PlannedToolCall("list_handoffs")]
        if "explain" in text and job_match:
            return [PlannedToolCall("explain_decision", {"job_id": job_match.group(1)})]
        if "cancel" in text and job_match:
            return [PlannedToolCall("cancel_job", {"job_id": job_match.group(1), "reason": "staff chat request"})]

        fault = _find_fault(text)
        robot_match = re.search(r"\b(delivery_[12]|logistics_1)\b", message)
        if fault and robot_match:
            return [
                PlannedToolCall(
                    "report_robot_fault",
                    {"robot_id": robot_match.group(1), "fault": fault, "reason": message.strip()},
                )
            ]

        room_match = re.search(r"\b(?:room\s*)?([1-6][0-2][0-9])\b", text)
        if room_match and any(word in text for word in ("send", "deliver", "bring", "take")):
            item = _extract_item(message, room_match.group(1))
            return [
                PlannedToolCall(
                    "create_guest_delivery",
                    {
                        "room": room_match.group(1),
                        "item_text": item,
                        "source": "chat",
                        "priority": "urgent" if "urgent" in text else "normal",
                    },
                )
            ]

        if any(word in text for word in ("linen", "linens", "supply", "supplies", "restock")):
            level_match = re.search(r"\b(?:level|floor)\s*(\d)\b", text)
            if not level_match:
                return []
            return [
                PlannedToolCall(
                    "create_logistics_run",
                    {
                        "origin_point": "STORE",
                        "destination_point": "SERVICE_ROOM",
                        "target_level": int(level_match.group(1)),
                        "load_description": message.strip(),
                        "priority": "urgent" if "urgent" in text else "normal",
                    },
                )
            ]

        return []

    def answer(self, message: str, tool_results: list[dict], errors: list[str]) -> str:
        if errors:
            return f"I could not complete that: {errors[0]}"
        if not tool_results:
            if getattr(self, "list_error", None):
                return self.list_error
            return "What room, item, job id, robot id, or fault should I act on?"

        latest = tool_results[-1]
        if "submission_status" in latest:
            outcomes = {item["input_index"]: item for item in latest["results"]}
            ordered = [outcomes[index] for index in latest["dispatch_order"]]
            if latest["submission_status"] == "needs_clarification":
                blockers = [f"item {item['input_index']}: {item['reason']}" for item in ordered if item["action"] == "needs_clarification"]
                return "No tasks were submitted. Please clarify " + "; ".join(blockers) + "."
            pieces = [f"Item {item['input_index']} ({item['priority']}): {item['action']}" +
                (f" as {item['job_id']}" if item.get('job_id') else "") +
                (f" with {item['robot_id']}" if item.get('robot_id') else "") +
                (f" — {item['reason']}" if item.get('reason') else "") for item in ordered]
            return f"Batch {latest['batch_id']}: " + "; ".join(pieces)
        if "results" in latest:
            result = latest["results"][0]
            action = result["action"]
            reason = result["reason"]
            if action == "assigned":
                return f"Created job {result['job_id']} and assigned {result['robot_id']}. {reason}"
            if action == "queued":
                return f"Created job {result['job_id']} and queued it. {reason}"
            if action == "handoff":
                return f"Escalated job {result['job_id']} to {result['team']}. {reason}"
            if action == "needs_clarification":
                return f"I need one detail: {reason}"
            if action == "rejected":
                return f"Rejected: {reason}"
            return reason
        if "domain_robots" in latest:
            busy = [robot for robot in latest["domain_robots"] if robot["current_job_id"]]
            return f"Fleet status: {len(busy)} robot(s) are assigned, {len(latest['domain_robots'])} total."
        if "jobs" in latest:
            return f"Found {len(latest['jobs'])} job(s)."
        if "handoffs" in latest:
            return f"Found {len(latest['handoffs'])} handoff(s)."
        if "explanation" in latest:
            job = latest["explanation"]["job"]
            status = 'cancelled' if job.get('cancelled_at') else job['state']
            reply = f"Job {job['job_id']} is {status}: {latest['explanation']['last_event']['message']}"
            recovery = latest['explanation'].get('recovery')
            return reply + (" " + _recovery_sentence(recovery) if recovery else "")
        if "operations" in latest:
            operations = latest["operations"]
            counts = operations["counts"]
            details = []
            for job in operations["jobs"]:
                owner = job.get("assigned_team") or job.get("assigned_robot_id") or "unassigned"
                details.append(f"{job['job_id']} is {job['state']} with {owner}")
            for failure in operations["failures"]:
                target = failure.get("job_id") or failure.get("robot_id") or f"Elevator {failure.get('lift_id')}"
                details.append(f"{target}: {failure['reason']}")
            for handoff in operations["handoffs"]:
                details.append(f"{handoff['team']} handoff for {handoff['job_id']}: {handoff['reason']}")
            summary = (
                f"Live state: {counts['open_jobs']} open job(s), {counts['open_handoffs']} open handoff(s), "
                f"and {counts['faults']} fault record(s)."
            )
            return f"{summary} {'; '.join(details)}" if details else summary
        if latest.get("action") == "cancelled":
            job = latest.get("job") or {}
            recovery = latest.get("recovery")
            summary = f"Job {job.get('job_id', 'unknown')} is cancelled."
            return summary + (" " + _recovery_sentence(recovery) if recovery else "")
        if latest.get('action') == 'report_lift_fault':
            incident = latest.get('incident') or {}
            affected = incident.get('affected_job_ids') or []
            return (f"Elevator {incident.get('lift_id', '?')} has a routing hold: {incident.get('reason', 'fault reported')}. "
                f"Job {latest.get('job_id', 'unknown')} remains {latest.get('job_state', 'recorded')}. "
                f"{len(affected)} waiting job(s) were affected; their routes will be reevaluated.")
        if "action" in latest:
            return f"{latest['action']}."
        return "Done."


class AgentRunner:
    def __init__(self, tools: AgentTools, audit_log: AgentAuditLog, model: AgentModel | None = None, *, model_factory=None, result_callback=None) -> None:
        if model is not None and model_factory is not None:
            raise ValueError("model and model_factory are mutually exclusive")
        self.tools = tools
        self.audit_log = audit_log
        self.model = model or (None if model_factory else HeuristicAgentModel())
        self.model_factory = model_factory
        self.result_callback = result_callback
        self._conversation_history: dict[tuple, list[dict]] = {}
        self._turn_lock = threading.RLock()

    def handle_message(self, message: str, *, conversation_id: str = "default", client_message_id: str | None = None) -> AgentResponse:
        # Provider adapter state is per turn; serialize turns without locking the fleet.
        with self._turn_lock:
            context = self.model_factory() if self.model_factory else None
            model = context.adapter if context else self.model
            history_key = (conversation_id, *(context.history_namespace if context else ("injected",)))
            if context:
                for key in list(self._conversation_history):
                    if key[0] == conversation_id and len(key) > 1 and key[1] == context.provider and key != history_key:
                        del self._conversation_history[key]
            try:
                return self._handle_message(message, conversation_id=conversation_id,
                                            client_message_id=client_message_id or uuid4().hex,
                                            model=model, context=context, history_key=history_key)
            finally:
                model = None
                context = None

    def _handle_message(self, message: str, *, conversation_id: str, client_message_id: str, model=None, context=None, history_key=None) -> AgentResponse:
        model = model or self.model
        history_key = history_key or (conversation_id, "injected")
        turn = self.audit_log.start_turn(message, conversation_id)
        turn.model = getattr(model, "model", model.__class__.__name__)
        turn.provider = context.provider if context else None
        provider_failure = False
        def report(error):
            nonlocal provider_failure
            if context and self.result_callback:
                provider_failure = True
                try:
                    self.result_callback(context.provider, context.credential_version,
                                         error.code if isinstance(error, ProviderError) else "provider_protocol_error")
                except Exception:
                    pass
        tool_results: list[dict] = []
        errors: list[str] = []
        state_changes: list[dict] = []

        try:
            set_context = getattr(model, "set_context", None)
            if set_context:
                set_context(list(self._conversation_history.get(history_key, [])))
            planned_calls = model.plan(message, self.tools.tool_names())
        except AgentModelError as exc:
            report(exc)
            turn.assistant_message = str(exc)
            presentation = present([], {}, [str(exc)])
            for key, value in presentation.items():
                setattr(turn, key, value)
            self.audit_log.record_turn(turn)
            return AgentResponse(
                reply=turn.assistant_message,
                turn_id=turn.id,
                tool_calls=[],
                state_changes=[],
                conversation_id=conversation_id,
                **presentation,
            )
        except Exception:
            if context is None:
                raise
            error = ProviderError("provider_unavailable")
            report(error)
            turn.assistant_message = str(error)
            presentation = present([], {}, [str(error)])
            for key, value in presentation.items():
                setattr(turn, key, value)
            self.audit_log.record_turn(turn)
            return AgentResponse(reply=turn.assistant_message, turn_id=turn.id, tool_calls=[],
                                 state_changes=[], conversation_id=conversation_id, **presentation)

        def execute_calls(calls: list[PlannedToolCall]) -> list:
            executed = []
            with self.tools.state.lock:
                for planned in calls:
                    if _looks_like_task_list(message) and planned.name in {'create_guest_delivery', 'create_logistics_run'}:
                        errors.append('Task lists require one create_job_batch call; no single task was submitted.')
                        continue
                    if len(turn.tool_calls) >= 12:
                        errors.append("agent tool-call limit reached")
                        break
                    call = turn.start_tool_call(planned.name, planned.arguments)
                    executed.append(call)
                    call.provider_call_id = planned.call_id
                    try:
                        result = self.tools.call(planned.name, planned.arguments,
                            submission_context={'conversation_id': conversation_id,
                                'client_message_id': client_message_id, 'slot': 0})
                        call.finish(result)
                        tool_results.append(result)
                        state_changes.extend(result.get("state_changes", []))
                    except AgentToolError as exc:
                        error = str(exc)
                        call.fail(error)
                        errors.append(error)
            return executed

        executed_calls = execute_calls(planned_calls)
        grounding = self._grounding_state()
        continuation = getattr(model, "continue_with_calls", None)
        provider_answer = None
        rounds = 0
        try:
            while continuation and executed_calls and rounds < 4:
                next_calls, provider_answer = continuation(executed_calls)
                rounds += 1
                if provider_answer is not None or not next_calls:
                    break
                if rounds >= 4 or len(turn.tool_calls) + len(next_calls) > 12:
                    errors.append('agent execution limit reached; no additional actions were taken')
                    break
                executed_calls = execute_calls(next_calls)
                grounding = self._grounding_state()
            if continuation and executed_calls and rounds >= 4 and provider_answer is None:
                errors.append("agent tool-call round limit reached")
        except AgentModelError as exc:
            errors.append(str(exc))
            report(exc)
        except Exception:
            if context is None:
                raise
            error = ProviderError("provider_unavailable")
            errors.append(str(error))
            report(error)

        turn.state_changes = state_changes
        try:
            if provider_answer is not None:
                turn.assistant_message = provider_answer
            elif continuation and planned_calls:
                turn.assistant_message = 'Actions recorded in the audit. ' + (errors[-1] if errors else 'No final answer was returned; check live status before proceeding.')
            else:
                answer_with_calls = getattr(model, "answer_with_calls", None)
                if answer_with_calls:
                    turn.assistant_message = answer_with_calls(message, turn.tool_calls)
                else:
                    turn.assistant_message = model.answer(message, tool_results, errors)
        except AgentModelError as exc:
            turn.assistant_message = f"The requested actions were recorded, but I could not compose the reply: {exc}"
            errors.append(str(exc))
            report(exc)
        except Exception:
            if context is None:
                raise
            error = ProviderError("provider_unavailable")
            turn.assistant_message = f"The requested actions were recorded, but I could not compose the reply: {error}"
            errors.append(str(error))
            report(error)
        fresh = self._grounding_state()
        with self.tools.state.lock:
            # Recheck domain facts after external telemetry I/O. Keep provider
            # latency outside the fleet lock and commit a deterministic fallback.
            fresh['domain'] = self._domain_facts()
            turn.provider_message = turn.assistant_message
            if fresh != grounding:
                batch_result = next((item for item in tool_results if 'submission_status' in item), None)
                turn.assistant_message = (HeuristicAgentModel().answer(message, [batch_result], []) + ' ' if batch_result else '') + self._current_state_reply(fresh)
                turn.state_changes.append({'action': 'answer_reconciled', 'reason': 'state changed during generation'})
            else:
                # Operational assertions come from recorded tool results, never
                # unchecked model prose. Preserve provider text in the audit.
                turn.assistant_message = HeuristicAgentModel().answer(message, tool_results, errors)
                if any(call.name in {'check_job_status', 'check_lift_status', 'check_fleet_status'} for call in turn.tool_calls) and not errors:
                    turn.assistant_message += ' ' + self._current_state_reply(fresh, changed=False)
            presentation = present(turn.tool_calls, fresh, errors, changed=fresh != grounding)
            for key, value in presentation.items():
                setattr(turn, key, value)
        self._conversation_history.setdefault(history_key, []).extend(
            [
                {"role": "user", "content": message},
                {"role": "assistant", "content": turn.assistant_message + '\nRecorded tool results (historical, recheck before acting): ' + json.dumps([c.to_dict() for c in turn.tool_calls], default=str)},
            ]
        )
        self._conversation_history[history_key] = self._conversation_history[history_key][-12:]
        if context and self.result_callback and not provider_failure and context.provider != "offline":
            try:
                self.result_callback(context.provider, context.credential_version, None)
            except Exception:
                pass
        self.audit_log.record_turn(turn)
        self.tools.state.checkpoint()
        return AgentResponse(
            reply=turn.assistant_message,
            turn_id=turn.id,
            tool_calls=[call.to_dict() for call in turn.tool_calls],
            state_changes=state_changes,
            conversation_id=conversation_id,
            **presentation,
        )

    def _domain_facts(self):
        state = self.tools.state
        return {
            'jobs': [asdict(j) for j in state.jobs.values()],
            'robots': [asdict(r) for r in state.robots.values()],
            'telemetry': [{**r.robot_status().to_dict(),
                **({'charging': self.tools.operations.delivery_charging_projection(r.robot_id)}
                   if self.tools.operations and r.robot_id in state.robots and
                   state.robots[r.robot_id].kind.value == 'delivery' else {})}
                for r in self.tools.robot_service.robots.values()],
            'handoffs': [asdict(h) for h in state.handoffs.values()],
            'reservations': [asdict(r) for r in state.lift_reservations.values()],
            'lift_wait_queue': state.lift_wait_projection(),
            'workflows': [r.to_dict() for r in self.tools.operations._workflows.values()] if self.tools.operations else [],
            'cancellation_recoveries': [asdict(r) for r in state.cancellation_recoveries.values()],
        }

    def _grounding_state(self):
        try:
            lifts = self.tools.lift_status_provider() if self.tools.lift_status_provider else []
            lifts = [{k: v for k, v in lift.items() if k not in {'observation_started_at', 'observation_completed_at'}} for lift in lifts]
        except Exception:
            lifts = [{'status': 'unreachable'}]
        with self.tools.state.lock:
            return {'domain': self._domain_facts(), 'lifts': lifts}

    @staticmethod
    def _current_state_reply(facts, changed=True):
        parts = ['State changed while I was preparing the answer. Current recorded state:' if changed else 'Current recorded state:']
        for job in facts['domain']['jobs']:
            owner = job['assigned_team'] or job['assigned_robot_id'] or 'no handler'
            parts.append(f"{job['id']}: {job['state'].value}; handler {getattr(owner, 'value', owner)}. {job['failure_reason'] or ''}")
        for recovery in facts['domain'].get('cancellation_recoveries', []):
            if recovery['phase'] != 'completed':
                parts.append(_recovery_sentence(recovery))
        for request in facts['domain'].get('lift_wait_queue', []):
            where = ('either elevator' if request.get('routing_status') == 'waiting_for_available_lift'
                else f"Elevator {request['lift_id']}")
            parts.append(f"{request['job_id']}: waiting for {where}, "
                f"position {request['position']}, priority {request['priority']}.")
        for robot in facts['domain']['telemetry']:
            charge = robot.get('charging') or {}
            charging = (' Charging progresses when simulation time advances.'
                if charge.get('active') and charge.get('clock_mode') == 'simulation' else '')
            readiness = f"; delivery ready {charge['ready_for_delivery']}" if charge else ''
            parts.append(f"{robot['robot_id']}: {robot['state']}; battery {robot['battery_pct']}%; "
                f"level {robot['level']}; job {robot['current_job_id'] or 'none'}{readiness}.{charging}")
        for lift in facts['lifts']:
            reservation = lift.get('active_reservation') or {}
            if reservation:
                parts.append(f"Elevator {lift.get('lift_id', '?')}: reserved for {reservation.get('job_id', 'a job')} "
                    f"({reservation.get('robot_id', 'a robot')}); controller reports {lift['status']} at the latest observation.")
            else:
                parts.append(f"Elevator {lift.get('lift_id', '?')}: {lift['status']} at the latest observation.")
        for handoff in facts['domain']['handoffs']:
            if handoff['status'].value != 'resolved':
                parts.append(f"{handoff['team'].value} handoff: {handoff['reason']}.")
        return ' '.join(parts)


def _recovery_sentence(recovery):
    robot = recovery['robot_id'].replace('_', ' ').title()
    phase = recovery['phase']
    if phase == 'stabilizing':
        return f"{robot} is finishing safe movement before cancellation recovery."
    if phase == 'waiting_for_lift':
        return f"{robot} is waiting for the lift to return cancelled cargo."
    if phase == 'riding':
        return f"{robot} is finishing the lift ride to a safe exit."
    if phase == 'returning':
        return f"{robot} is returning to {recovery.get('target_point') or 'the recovery point'} on level {recovery.get('target_level') or '?'}."
    if phase == 'awaiting_cargo':
        return f"{robot} is at the recovery point and remains unavailable until staff confirms cargo recovery."
    if phase in {'manual_required', 'restart_quarantined'}:
        return f"{robot} needs manual recovery: {recovery.get('failure_reason') or 'staff inspection required'}."
    if phase == 'completed':
        return f"{robot} has been released after cancellation recovery."
    return f"{robot} has cancellation recovery pending ({phase.replace('_', ' ')})."


def _find_fault(text: str) -> str | None:
    for fault in ("blocked", "stuck", "offline", "lost"):
        if fault in text:
            return fault
    return None


def _extract_item(message: str, room: str) -> str:
    text = re.sub(r"\b(room\s*)?" + re.escape(room) + r"\b", "", message, flags=re.IGNORECASE)
    text = re.sub(r"\b(please|send|deliver|bring|take|to|urgent)\b", "", text, flags=re.IGNORECASE)
    text = " ".join(text.split()).strip(" .,:;")
    return text


def _looks_like_task_list(message: str) -> bool:
    return len(re.findall(r'^\s*(?:\d+[.)]|[-*])\s+', message, flags=re.MULTILINE)) >= 2


def _parse_task_list(message: str) -> list[dict] | None:
    lines = re.findall(r'^\s*(?:\d+[.)]|[-*])\s+(.+?)\s*$', message, flags=re.MULTILINE)
    if len(lines) < 2:
        return None
    header = message[:message.find(lines[0])].lower()
    list_urgent = bool(re.search(r'\ball\s+(?:tasks?\s+)?(?:are\s+)?urgent\b', header))
    tasks = []
    for index, line in enumerate(lines, 1):
        normal = bool(re.search(r'\b(?:not urgent|non-urgent|normal)\b', line, flags=re.IGNORECASE))
        urgent = bool(re.search(r'\b(?:urgent|asap)\b', line, flags=re.IGNORECASE))
        priority = 'normal' if normal else 'urgent' if urgent or list_urgent else 'normal'
        cleaned = re.sub(r'\b(?:not urgent|non-urgent|normal|urgent|asap)\s*[:,-]?\s*', '', line, flags=re.IGNORECASE).strip()
        if re.search(r'\b(?:send|deliver|bring|take)\b', cleaned, flags=re.IGNORECASE):
            room = re.search(r'\broom\s*([0-9]{3})\b', cleaned, flags=re.IGNORECASE)
            if not room:
                room = re.search(r'\bto\s+([0-9]{3})\b', cleaned, flags=re.IGNORECASE)
            room_text = room.group(1) if room else None
            item = _extract_item(cleaned, room_text) if room_text else cleaned
            tasks.append({'input_index': index, 'task_type': 'guest_delivery', 'priority': priority,
                          'room': room_text, 'item_text': item})
            continue
        if re.search(r'\b(?:move|restock|transport)\b', cleaned, flags=re.IGNORECASE):
            origin = re.search(r'\bfrom\s+(DOCK|STORE|LAUNDRY|SERVICE_ROOM)(?:\s+on\s+level\s+([1-7]))?', cleaned, flags=re.IGNORECASE)
            destination = re.search(r'\bto\s+(DOCK|STORE|LAUNDRY|SERVICE_ROOM)(?:\s+on\s+level\s+([1-7]))?', cleaned, flags=re.IGNORECASE)
            if not destination:
                destination = re.search(r'\bto\s+(DOCK|STORE|LAUNDRY|SERVICE_ROOM)\s+on\s+(?:level|floor)\s+([1-7])', cleaned, flags=re.IGNORECASE)
            description = re.sub(r'\b(?:move|restock|transport)\b', '', cleaned, count=1, flags=re.IGNORECASE)
            description = re.sub(r'\bfrom\s+(?:DOCK|STORE|LAUNDRY|SERVICE_ROOM)(?:\s+on\s+level\s+[1-7])?', '', description, flags=re.IGNORECASE)
            description = re.sub(r'\bto\s+(?:DOCK|STORE|LAUNDRY|SERVICE_ROOM)(?:\s+on\s+level\s+[1-7])?', '', description, flags=re.IGNORECASE).strip(' .,:;')
            tasks.append({'input_index': index, 'task_type': 'logistics_run', 'priority': priority,
                          'origin_point': origin.group(1).upper() if origin else None,
                          'origin_level': int(origin.group(2)) if origin and origin.group(2) else 1,
                          'destination_point': destination.group(1).upper() if destination else None,
                          'destination_level': int(destination.group(2)) if destination and destination.group(2) else None,
                          'load_description': description or None})
            continue
        return None
    return tasks
