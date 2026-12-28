"""Atomic, idempotent staff list admission and priority dispatch."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import math

from app.domain.constants import JobSource, JobState, Priority
from app.domain.hard_rules import decide_guest_delivery, decide_logistics_run
from app.domain.state import SystemState


class BatchValidationError(ValueError):
    pass


DELIVERY_FIELDS = {"room", "item_text", "weight_kg", "is_hot", "is_open", "contains_alcohol",
                   "requires_signature", "requires_id_check"}
LOGISTICS_FIELDS = {"origin_point", "origin_level", "destination_point", "destination_level", "load_description"}
COMMON_FIELDS = {"input_index", "task_type", "priority"}


def normalize_tasks(tasks):
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 50:
        raise BatchValidationError("A task list must contain 1 to 50 items; nothing was submitted.")
    normalized, seen = [], set()
    for task in tasks:
        if not isinstance(task, dict):
            raise BatchValidationError("Every task must be an object; nothing was submitted.")
        index = task.get("input_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 1 or index in seen:
            raise BatchValidationError("Each task needs a unique positive input_index; nothing was submitted.")
        seen.add(index)
        kind = task.get("task_type")
        if kind not in {"guest_delivery", "logistics_run"}:
            raise BatchValidationError(f"Item {index}: task_type must be guest_delivery or logistics_run.")
        priority = task.get("priority", "normal")
        if priority not in {"normal", "urgent"}:
            raise BatchValidationError(f"Item {index}: priority must be normal or urgent.")
        permitted = COMMON_FIELDS | (DELIVERY_FIELDS if kind == "guest_delivery" else LOGISTICS_FIELDS)
        if any(key not in permitted and value is not None for key, value in task.items()):
            raise BatchValidationError(f"Item {index}: conflicting or unsupported fields.")
        row = {"input_index": index, "task_type": kind, "priority": priority}
        if kind == "guest_delivery":
            for key in ("room", "item_text"):
                value = task.get(key)
                if value is not None and not isinstance(value, str):
                    raise BatchValidationError(f"Item {index}: {key} must be text.")
                row[key] = value
            weight = task.get("weight_kg")
            if weight is not None and (isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight < 0):
                raise BatchValidationError(f"Item {index}: weight_kg must be a finite non-negative number.")
            row["weight_kg"] = weight
            for key in ("is_hot", "is_open", "contains_alcohol", "requires_signature", "requires_id_check"):
                value = task.get(key, False)
                if not isinstance(value, bool):
                    raise BatchValidationError(f"Item {index}: {key} must be true or false.")
                row[key] = value
        else:
            for key in ("origin_point", "destination_point", "load_description"):
                value = task.get(key)
                if value is not None and not isinstance(value, str):
                    raise BatchValidationError(f"Item {index}: {key} must be text.")
                row[key] = value
            for key in ("origin_level", "destination_level"):
                value = task.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                    raise BatchValidationError(f"Item {index}: {key} must be an integer.")
                row[key] = value
        normalized.append(row)
    return normalized


def _admit(state, row):
    if row["task_type"] == "guest_delivery":
        return decide_guest_delivery(state, room_text=row["room"], item_text=row["item_text"],
            source=JobSource.CHAT, priority=Priority(row["priority"]), weight_kg=row["weight_kg"],
            is_hot=row["is_hot"], is_open=row["is_open"], contains_alcohol=row["contains_alcohol"],
            requires_signature=row["requires_signature"], requires_id_check=row["requires_id_check"],
            admit_only=True)
    missing = [name for name in ("origin_point", "destination_point", "destination_level", "load_description")
               if row.get(name) is None or isinstance(row.get(name), str) and not row[name].strip()]
    if missing:
        from app.domain.hard_rules import RuleDecision
        return RuleDecision(False, "ask_clarifying_question", f"missing {', '.join(missing)}")
    return decide_logistics_run(state, source=JobSource.CHAT, origin_point=row["origin_point"],
        destination_point=row["destination_point"], origin_level=row["origin_level"] or 1,
        target_level=row["destination_level"], destination_level=row["destination_level"],
        load_description=row["load_description"], priority=Priority(row["priority"]), admit_only=True)


class BatchDispatchService:
    def __init__(self, state: SystemState, dispatch, robot_service=None):
        self.state, self.dispatch, self.robot_service = state, dispatch, robot_service

    @contextmanager
    def _transaction(self):
        store = getattr(self.state, "store", None)
        if store:
            with store.transaction():
                yield
            return
        with self.state.lock:
            fields = ("jobs", "robots", "handoffs", "processed_pms_request_ids", "next_dispatch_sequence", "batch_receipts")
            before = {name: deepcopy(getattr(self.state, name)) for name in fields}
            simulators = {name: deepcopy({k: v for k, v in vars(bot).items() if k != "crossing_guard"})
                          for name, bot in (self.robot_service.robots.items() if self.robot_service else [])}
            try:
                yield
            except Exception:
                for name, value in before.items():
                    current = getattr(self.state, name)
                    if isinstance(current, dict):
                        current.clear(); current.update(value)
                    elif isinstance(current, set):
                        current.clear(); current.update(value)
                    else:
                        setattr(self.state, name, value)
                for name, values in simulators.items():
                    vars(self.robot_service.get(name)).update(values)
                raise

    def create(self, tasks, *, conversation_id: str, client_message_id: str, slot: int = 0):
        rows = normalize_tasks(tasks)
        payload_hash = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        key = json.dumps([conversation_id, client_message_id, slot], separators=(",", ":"))
        with self._transaction():
            existing = self.state.batch_receipts.get(key)
            if existing:
                if existing["payload_hash"] != payload_hash:
                    raise BatchValidationError("This message already submitted a different task list; review its receipt before retrying.")
                return deepcopy(existing["receipt"])
            findings = []
            for row in rows:
                decision = _admit(SystemState(), row)
                findings.append(decision)
            if any(item.action == "ask_clarifying_question" for item in findings):
                results = [{"input_index": row["input_index"], "task_type": row["task_type"],
                    "priority": row["priority"], "requested_fields": row,
                    "action": "needs_clarification" if finding.action == "ask_clarifying_question" else "not_submitted",
                    "reason": finding.reason if finding.action == "ask_clarifying_question" else "Not submitted — awaiting details for the list"}
                    for row, finding in zip(rows, findings)]
                return self._receipt(None, "needs_clarification", rows, results, [])
            batch_id = f"batch_{hashlib.sha256(key.encode()).hexdigest()[:12]}"
            results = [None] * len(rows)
            for i in range(len(rows)):
                row = rows[i]
                finding = findings[i]
                if finding.action == "reject":
                    decision = finding
                else:
                    decision = _admit(self.state, row)
                if decision.job_id:
                    job = self.state.jobs[decision.job_id]
                    job.batch_id, job.batch_input_index = batch_id, row["input_index"]
                results[i] = {"input_index": row["input_index"], "task_type": row["task_type"],
                    "priority": row["priority"], "requested_fields": row,
                    "action": {"queue_job": "queued", "handoff_to_housekeeping": "handed_off", "reject": "rejected"}.get(decision.action, decision.action),
                    "job_id": decision.job_id, "team": decision.team.value if decision.team else None,
                    "reason": decision.reason,
                    "queue_sequence": self.state.jobs[decision.job_id].dispatch_sequence if decision.job_id else None}
            promoted = self.dispatch.promote_queued_jobs()
            promoted_by_id = {item.job_id: item for item in promoted}
            for result in results:
                outcome = promoted_by_id.get(result["job_id"])
                if outcome:
                    from app.dispatch.models import DispatchAction
                    if outcome.action == DispatchAction.ASSIGNED:
                        result.update(action="assigned", robot_id=outcome.robot_id, reason=outcome.reason)
                    elif outcome.action == DispatchAction.HANDOFF:
                        result.update(action="handed_off", team=outcome.team.value,
                            reason=outcome.reason)
            changes = [{"type": "batch_item", "input_index": item["input_index"], "job_id": item.get("job_id"),
                        "action": item["action"]} for item in results]
            receipt = self._receipt(batch_id, "committed", rows, results, changes)
            self.state.batch_receipts[key] = {"payload_hash": payload_hash, "receipt": deepcopy(receipt)}
            return receipt

    @staticmethod
    def _receipt(batch_id, status, rows, results, state_changes):
        actions = [item["action"] for item in results]
        return {"batch_id": batch_id, "submission_status": status,
            "dispatch_order": [rows[i]["input_index"] for i in sorted(range(len(rows)), key=lambda i: (rows[i]["priority"] != "urgent", i))],
            "results": results,
            "counts": {"created": sum(bool(item.get("job_id")) for item in results),
                       "assigned": actions.count("assigned"), "queued": actions.count("queued"),
                       "handed_off": actions.count("handed_off"), "rejected": actions.count("rejected"),
                       "needs_clarification": actions.count("needs_clarification")},
            "state_changes": state_changes}
