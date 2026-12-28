"""Composition root shared by every Phase 8 surface."""

from __future__ import annotations

import threading
import os
from dataclasses import dataclass
from typing import Optional

from app.agent.audit import AgentAuditLog
from app.agent.openai_model import OpenAIResponsesAgentModel
from app.agent.runner import AgentModel, AgentRunner, HeuristicAgentModel
from app.agent.configuration import AgentConfiguration
from app.agent.tools import AgentTools
from app.dispatch import DispatchEngine
from app.domain.state import SystemState
from app.lifts.client import LiftClient
from app.operations.audit import OperationAuditLog
from app.operations.service import OperationsService
from app.orchestrator import LiftRideOrchestrator
from app.pms.client import PmsClient
from app.pms.mock_service import MockPmsService
from app.pms.poller import PmsPoller
from app.robots.service import RobotService


@dataclass
class OperationsRuntime:
    state: SystemState
    robot_service: RobotService
    dispatch: DispatchEngine
    agent_audit: AgentAuditLog
    operation_audit: OperationAuditLog
    agent_runner: AgentRunner
    operations: OperationsService
    lock: threading.RLock
    pms_service: Optional[MockPmsService]
    pms_poller: PmsPoller
    lift_orchestrator: LiftRideOrchestrator
    agent_configuration: Optional[AgentConfiguration] = None


def create_runtime(
    *,
    state: Optional[SystemState] = None,
    robot_service: Optional[RobotService] = None,
    lift_clients: Optional[dict[str, LiftClient]] = None,
    agent_model: Optional[AgentModel] = None,
    agent_configuration: Optional[AgentConfiguration] = None,
    pms_service: Optional[MockPmsService] = None,
    pms_client: Optional[PmsClient] = None,
    database_path: Optional[str] = None,
    time_mode: Optional[str] = None,
    completion_mode: Optional[str] = None,
    start_execution: bool = False,
) -> OperationsRuntime:
    from app.persistence import CheckpointLock, DurableStore
    shared_state = state or SystemState()
    database_path = database_path or os.environ.get('HOTEL_STATE_DB')
    if database_path:
        shared_state.lock = CheckpointLock()
    robots = robot_service or RobotService()
    dispatch = DispatchEngine(shared_state, robots)
    clients = lift_clients or {
        lift_id: LiftClient(lift_id,
            base_url=os.environ.get("ATLANTIC_LIFT_BASE_URL", "http://127.0.0.1:8420"),
            request_timeout_s=0.35)
        for lift_id in ("1", "2")
    }
    agent_audit = AgentAuditLog()
    operation_audit = OperationAuditLog()
    lock = shared_state.lock
    selected_pms_client = pms_client
    if selected_pms_client is None:
        if pms_service is not None:
            selected_pms_client = PmsClient(service=pms_service)
        else:
            selected_pms_client = PmsClient(
                base_url=os.environ.get("PMS_BASE_URL", "http://127.0.0.1:8430"),
                timeout_s=float(os.environ.get("PMS_TIMEOUT_S", "0.75")),
            )
    pms_poller = PmsPoller(selected_pms_client, shared_state, dispatch=dispatch)
    lift_orchestrator = LiftRideOrchestrator(
        state=shared_state,
        robot_service=robots,
        lift_clients=clients,
        automatic_fallback=True,
    )
    operations = OperationsService(
        shared_state,
        robots,
        dispatch,
        clients,
        operation_audit,
        lock=lock,
        pms_service=pms_service,
        pms_poller=pms_poller,
        lift_orchestrator=lift_orchestrator,
    )
    tools = AgentTools(
        shared_state,
        dispatch,
        robots,
        lift_status_provider=lambda: operations.snapshot()["lifts"],
        pms_status_reporter=pms_poller.report_job_update,
        operations=operations,
    )
    if agent_model is not None and agent_configuration is not None:
        raise ValueError("agent_model and agent_configuration are mutually exclusive")
    config = None if agent_model is not None else agent_configuration or AgentConfiguration.from_environment(os.environ)
    runner = (AgentRunner(tools, agent_audit, model=agent_model)
              if agent_model is not None else
              AgentRunner(tools, agent_audit, model_factory=config.capture_turn,
                          result_callback=config.record_call_result))
    operations.set_agent_audit_source(agent_audit)
    runtime = OperationsRuntime(
        state=shared_state,
        robot_service=robots,
        dispatch=dispatch,
        agent_audit=agent_audit,
        operation_audit=operation_audit,
        agent_runner=runner,
        operations=operations,
        lock=lock,
        pms_service=pms_service,
        pms_poller=pms_poller,
        lift_orchestrator=lift_orchestrator,
        agent_configuration=config,
    )
    operations.time_mode = "realtime" if start_execution else "simulation"
    if database_path:
        store = DurableStore(database_path, runtime)
        shared_state.store = store
        shared_state.lock.store = store
        operation_audit.checkpoint = shared_state.checkpoint
        if store.restored:
            from app.domain.constants import JobState, JobType, RobotState, Team
            with shared_state.lock:
                shared_state.quarantine_restored_lift_waits()
                for recovery in shared_state.cancellation_recoveries.values():
                    if recovery.phase != 'completed':
                        recovery.transition('restart_quarantined')
                        recovery.failure_reason = 'application restarted; staff reconciliation required'
                        shared_state.recovery_event(recovery, 'restart_quarantined')
                for robot in shared_state.robots.values():
                    simulator = robots.get(robot.id)
                    reservations = [r for r in shared_state.active_lift_reservations() if r.robot_id == robot.id]
                    if robot.current_job_id or simulator.current_job_id or reservations:
                        simulator.set_blocked('application restarted; staff reconciliation required')
                        simulator.crossing_uncertain = bool(reservations)
                        robot.state = RobotState.BLOCKED
                        job_id = robot.current_job_id or simulator.current_job_id
                        if job_id:
                            simulator.current_job_id = job_id
                            job = shared_state.jobs[job_id]
                            if job.state in {JobState.ASSIGNED, JobState.AT_DOOR}:
                                if job.type == JobType.RETURN_TO_DOCK:
                                    job.fail('restart interrupted empty dock return; maintenance reconciliation required')
                                elif job.type == JobType.CANCELLATION_RECOVERY:
                                    job.fail('restart quarantined cancellation recovery')
                                else:
                                    shared_state.create_handoff(job_id=job_id, team=Team.HOUSEKEEPING,
                                        reason='restart interrupted robot work; reconcile delivery', related_robot_id=robot.id)
                            recovery = next((r for r in shared_state.cancellation_recoveries.values()
                                if r.robot_id == robot.id and r.phase == 'restart_quarantined'), None)
                            handoff = shared_state.create_handoff(job_id=recovery.original_job_id if recovery else job_id, team=Team.MAINTENANCE,
                                reason='restart: verify robot, cargo and lift occupancy', related_robot_id=robot.id, update_job=False)
                            if recovery and handoff.id not in recovery.maintenance_handoff_ids:
                                recovery.maintenance_handoff_ids.append(handoff.id)
                for job in shared_state.jobs.values():
                    if job.pms_request_id:
                        pms_poller.queue_job_status(job)
        shared_state.checkpoint()
    if time_mode is not None:
        if time_mode not in {"realtime", "simulation"}:
            raise ValueError("invalid time mode")
        operations.time_mode = time_mode
    if completion_mode is not None:
        if completion_mode not in {"next_task", "return_to_dock"}:
            raise ValueError("invalid completion mode")
        operations.completion_mode = completion_mode
    with shared_state.lock:
        operations._reconcile_all_delivery_charging(
            operations._charging_now_us() if operations.time_mode == 'realtime' else None)
    if start_execution:
        shared_state.checkpoint()
        operations.start_execution()
    return runtime
