"""PMS polling worker with deduplication and a retrying status outbox."""

import threading
from dataclasses import dataclass, field
from typing import Optional

from app.dispatch.engine import DispatchEngine
from app.dispatch.models import DispatchAction, GuestDeliveryRequest
from app.domain.constants import JobSource, JobState, Priority
from app.domain.hard_rules import RuleDecision, decide_guest_delivery
from app.domain.state import SystemState
from app.pms.client import PmsClient
from app.pms.errors import PmsError


@dataclass
class PmsPollReport:
    fetched: int = 0
    processed: int = 0
    duplicates: int = 0
    statuses_posted: int = 0
    errors: list[str] = field(default_factory=list)
    cursor_before: Optional[str] = None
    cursor_after: Optional[str] = None
    has_more: bool = False
    decisions: list[RuleDecision] = field(default_factory=list)
    pending_statuses: int = 0


@dataclass(frozen=True)
class PendingPmsStatus:
    request_id: str
    status: str
    note: str


class PmsPoller:
    def __init__(
        self,
        client: PmsClient,
        state: SystemState,
        *,
        cursor: Optional[str] = None,
        limit: int = 50,
        dispatch: Optional[DispatchEngine] = None,
    ) -> None:
        self.client = client
        self.state = state
        self.cursor = cursor
        self.limit = limit
        self.dispatch = dispatch
        self.pending_statuses: list[PendingPmsStatus] = []
        self._posted_statuses: set[tuple[str, str, str]] = set()
        self._highest_status_rank: dict[str, int] = {}
        self._lock = state.lock
        self._poll_lock = threading.Lock()

    def poll_once(self) -> PmsPollReport:
        with self._poll_lock:
            return self._poll_once()

    def _poll_once(self) -> PmsPollReport:
        report = PmsPollReport(cursor_before=self.cursor, cursor_after=self.cursor)
        with self._lock:
            self._flush_pending_statuses(report)
        try:
            page = self.client.get_requests(since=self.cursor, limit=self.limit)
        except PmsError as exc:
            report.errors.append(str(exc))
            return report

        report.fetched = len(page["items"])
        report.has_more = page["has_more"]
        with self.state.transaction():
            for item in page["items"]:
                self._process_item(item, report)
            self.cursor = page["next_cursor"]
        with self._lock:
            self._flush_pending_statuses(report)

        report.cursor_after = self.cursor
        report.pending_statuses = len(self.pending_statuses)
        return report

    def poll_until_caught_up(self, max_pages: int = 20) -> PmsPollReport:
        with self._poll_lock:
            combined = PmsPollReport(cursor_before=self.cursor, cursor_after=self.cursor)
            pages = 0
            while pages < max_pages:
                pages += 1
                page_report = self._poll_once()
                self._merge_report(combined, page_report)
                if page_report.errors:
                    break
                if not page_report.has_more:
                    break

            return combined

    def report_job_update(self, job_id: str) -> PmsPollReport:
        """Report a later completion, rejection, or human escalation to PMS.

        PMS has no "escalated" status. A human-owned job remains ``accepted``
        and the escalation detail is placed in the note, as required by the
        partner contract.
        """

        with self.state.lock:
            job = self.state.jobs[job_id]
        with self._lock:
            report = PmsPollReport(cursor_before=self.cursor, cursor_after=self.cursor)
            if not job.pms_request_id:
                return report

            status, note = self._job_status(job)
            self._queue_status(job.pms_request_id, status, note)
            self.state.checkpoint()
            self._flush_pending_statuses(report)
            report.pending_statuses = len(self.pending_statuses)
            return report

    def queue_job_status(self, job):
        if not job.pms_request_id:
            return
        status, note = self._job_status(job)
        self._queue_status(job.pms_request_id, status, note)

    @staticmethod
    def _job_status(job):
        if job.cancelled_at is not None:
            return ('rejected', 'Cancelled by staff; guest delivery will not be completed. '
                    'Robot and cargo recovery is handled separately.')
        if job.state == JobState.DONE:
            return 'completed', 'completed: guest received the delivery'
        if job.state == JobState.WITH_HUMAN:
            team = job.assigned_team.value if job.assigned_team else 'human team'
            return 'accepted', f'accepted: escalated to {team}: {job.failure_reason or "human follow-up required"}'
        if job.state == JobState.FAILED:
            return 'rejected', f'rejected: nobody is completing the request: {job.failure_reason or "job failed"}'
        return 'accepted', f'accepted: job is {job.state.value}'

    def _process_item(self, item: dict, report: PmsPollReport) -> None:
        request_id = item["id"]
        if self.state.has_pms_request(request_id):
            if not any(p.request_id == request_id for p in self.pending_statuses) and not any(p[0] == request_id for p in self._posted_statuses):
                job = next((j for j in self.state.jobs.values() if j.pms_request_id == request_id), None)
                if job:
                    self.queue_job_status(job)
            report.duplicates += 1
            report.decisions.append(
                RuleDecision(
                    allowed=False,
                    action="duplicate_pms_request",
                    reason=f"PMS request {request_id} has already been processed",
                    audit_tags=["pms_duplicate"],
                )
            )
            return

        clarification_reason = _clarification_reason(item["text"])
        if clarification_reason:
            self.state.mark_pms_processed(request_id)
            decision = RuleDecision(
                allowed=False,
                action="reject",
                reason=clarification_reason,
                pms_status="rejected",
                audit_tags=["pms_needs_clarification"],
            )
            report.decisions.append(decision)
            self._post_status(request_id, "rejected", clarification_reason, report)
            report.processed += 1
            return

        if self.dispatch is None:
            decision = decide_guest_delivery(
                self.state,
                room_text=item.get("room"),
                item_text=item["text"],
                source=JobSource.PMS,
                priority=_priority_from_hint(item.get("priority_hint")),
                pms_request_id=request_id,
            )
        else:
            dispatch_result = self.dispatch.dispatch_guest_delivery(
                GuestDeliveryRequest(
                    room=item.get("room"),
                    item_text=item["text"],
                    source=JobSource.PMS,
                    priority=_priority_from_hint(item.get("priority_hint")),
                    pms_request_id=request_id,
                )
            )
            decision = _decision_from_dispatch(dispatch_result)
        report.decisions.append(decision)

        if decision.action == "duplicate_pms_request":
            report.duplicates += 1
            return

        status = decision.pms_status
        if not status and not decision.allowed and decision.action == "ask_clarifying_question":
            status = "rejected"
            self.state.mark_pms_processed(request_id)

        if status:
            self._post_status(request_id, status, _status_note(decision), report)

        report.processed += 1

    def _post_status(self, request_id: str, status: str, note: str, report: PmsPollReport) -> None:
        with self._lock:
            self._queue_status(request_id, status, note)

    def _queue_status(self, request_id: str, status: str, note: str) -> None:
        rank = _status_rank(status)
        highest = self._highest_status_rank.get(request_id, 0)
        if rank < highest:
            return
        self._highest_status_rank[request_id] = max(highest, rank)
        self.pending_statuses = [pending for pending in self.pending_statuses if pending.request_id != request_id]
        key = (request_id, status, note)
        if key in self._posted_statuses:
            return
        pending = PendingPmsStatus(request_id, status, note)
        if pending not in self.pending_statuses:
            self.pending_statuses.append(pending)

    def _flush_pending_statuses(self, report: PmsPollReport) -> None:
        remaining: list[PendingPmsStatus] = []
        for pending in self.pending_statuses:
            key = (pending.request_id, pending.status, pending.note)
            if key in self._posted_statuses:
                continue
            try:
                self.client.post_status(
                    request_id=pending.request_id,
                    status=pending.status,
                    note=pending.note,
                )
                self._posted_statuses.add(key)
                report.statuses_posted += 1
            except PmsError as exc:
                remaining.append(pending)
                report.errors.append(f"status update for {pending.request_id} failed: {exc}")
        self.pending_statuses = remaining
        report.pending_statuses = len(remaining)

    @staticmethod
    def _merge_report(combined: PmsPollReport, page_report: PmsPollReport) -> None:
        combined.fetched += page_report.fetched
        combined.processed += page_report.processed
        combined.duplicates += page_report.duplicates
        combined.statuses_posted += page_report.statuses_posted
        combined.errors.extend(page_report.errors)
        combined.decisions.extend(page_report.decisions)
        combined.cursor_after = page_report.cursor_after
        combined.has_more = page_report.has_more
        combined.pending_statuses = page_report.pending_statuses


def _priority_from_hint(priority_hint: Optional[str]) -> Priority:
    if priority_hint and priority_hint.lower() == "urgent":
        return Priority.URGENT
    return Priority.NORMAL


def _status_rank(status: str) -> int:
    if status in {"completed", "rejected"}:
        return 2
    return 1


def _clarification_reason(text: str) -> Optional[str]:
    normalized = text.strip().lower()
    if not normalized:
        return "request text is empty; front desk must clarify what the guest needs"
    if "usual" in normalized:
        return "request is ambiguous; front desk must clarify what 'the usual' means"
    return None


def _status_note(decision: RuleDecision) -> str:
    if decision.action == "assign_robot":
        return f"accepted: {decision.reason}"
    if decision.action == "queue_job":
        return f"accepted and queued: {decision.reason}"
    if decision.action.startswith("handoff"):
        return f"accepted for human follow-up: {decision.reason}"
    if decision.action in {"reject", "ask_clarifying_question"}:
        return f"rejected: {decision.reason}"
    return decision.reason


def _decision_from_dispatch(result) -> RuleDecision:
    actions = {
        DispatchAction.ASSIGNED: "assign_robot",
        DispatchAction.QUEUED: "queue_job",
        DispatchAction.HANDOFF: "handoff_to_housekeeping",
        DispatchAction.REJECTED: "reject",
        DispatchAction.NEEDS_CLARIFICATION: "ask_clarifying_question",
        DispatchAction.DUPLICATE: "duplicate_pms_request",
        DispatchAction.FAILED: "failed",
    }
    return RuleDecision(
        allowed=result.action in {DispatchAction.ASSIGNED, DispatchAction.QUEUED, DispatchAction.HANDOFF},
        action=actions[result.action],
        reason=result.reason,
        job_id=result.job_id,
        robot_id=result.robot_id,
        team=result.team,
        pms_status=result.pms_status,
        audit_tags=list(result.audit_tags),
    )
