"use strict";

const state = {
  snapshot: null,
  audit: [],
  chat: [],
  conversationId: globalThis.crypto?.randomUUID?.() || `session-${Date.now()}`,
  busy: false,
  activeView: "dashboard",
  dashboardModel: null,
  historyUi: {
    exception: {query: "", outcome: "all", page: 0, pageSize: 10},
    completed: {query: "", page: 0, pageSize: 10},
  },
  handoffLimit: 8,
  pendingActions: new Set(),
  liftReviewInitialized: false,
  markupCache: new Map(),
  incidentSignature: null,
  agentSetup: { status: null, token: null, requestSequence: 0, mutationGeneration: 0,
    pending: new Set(), dirtyModels: new Set(), statusError: false },
};

const viewTitles = {
  dashboard: ["Live operations", "Hotel operations"],
  chat: ["Rules-backed assistant", "Agent chat"],
  controls: ["Simulation tools", "Fault controls"],
  audit: ["Traceable decisions", "Audit log"],
  "agent-setup": ["Provider connections", "API / Agent setup"],
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function humanize(value) {
  return String(value ?? "--").replaceAll("_", " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

function formatTime(value) {
  if (!value) return "--";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "--" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function formatDuration(seconds) {
  const total = Math.round(Number(seconds) || 0);
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  return remainder ? `${minutes}m ${remainder}s` : `${minutes}m`;
}

function statusTone(value) {
  if (["stuck", "offline", "lost", "failed", "out_of_service", "inspection", "unreachable", "critical"].includes(value)) return "critical";
  if (["blocked", "low_battery", "queued", "with_human", "fault", "degraded", "warning"].includes(value)) return "warning";
  if (["moving", "busy", "assigned", "at_door", "robot", "info"].includes(value)) return "info";
  return "ok";
}

function pill(value, label = humanize(value)) {
  const tone = statusTone(value);
  return `<span class="status-pill ${tone === "ok" ? "" : `is-${tone}`}">${escapeHtml(label)}</span>`;
}

async function api(path, options = {}) {
  if (options.method && options.method !== "GET") state.snapshotRequest = (state.snapshotRequest || 0) + 1;
  const controller = path === "/operations/v1/snapshot" ? new AbortController() : null;
  const timeout = controller ? setTimeout(() => controller.abort(), 8000) : null;
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...(controller ? { signal: controller.signal } : {}),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `${response.status} ${response.statusText}`);
    return payload;
  } finally { if (timeout) clearTimeout(timeout); }
}

function formatDateTime(value) {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.valueOf()) ? date.toLocaleString() : "Unknown";
}

function timeMarkup(value, history = false) {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.valueOf())
    ? `<time datetime="${escapeHtml(date.toISOString())}">${escapeHtml(history ? formatDateTime(value) : formatTime(value))}</time>`
    : `<span>Unknown</span>`;
}

function setMarkup(selector, html) {
  if (state.markupCache.get(selector) === html) return;
  const root = $(selector);
  const active = root.contains(document.activeElement) ? document.activeElement : null;
  const jobId = active?.dataset.jobId;
  const robotId = active?.dataset.robotId;
  const action = active?.dataset.action;
  const openDetails = $$("details[open]", root).map((item) => item.dataset.detailId).filter(Boolean);
  root.innerHTML = html;
  state.markupCache.set(selector, html);
  for (const id of openDetails) {
    const detail = $$("details[data-detail-id]", root).find((item) => item.dataset.detailId === id);
    if (detail) detail.open = true;
  }
  if (active) {
    const next = $$('[data-job-id], [data-robot-id]', root).find((item) =>
      (jobId && item.dataset.jobId === jobId && item.dataset.action === action) ||
      (robotId && item.dataset.robotId === robotId && item.className === active.className));
    next?.focus({preventScroll: true});
  }
}

async function refreshSnapshot({ quiet = false } = {}) {
  if (state.snapshotFlight) {
    if (!quiet) state.refreshAgain = true;
    return state.snapshotFlight;
  }
  const generation = state.snapshotRequest || 0;
  state.snapshotFlight = (async () => {
    try {
      const snapshot = await api("/operations/v1/snapshot");
      if (generation !== (state.snapshotRequest || 0)) { state.refreshAgain = true; return; }
      if (snapshot.instance_id && snapshot.instance_id === state.snapshot?.instance_id && snapshot.snapshot_sequence < state.snapshot.snapshot_sequence) return;
      state.snapshot = snapshot;
      state.lastSnapshotAt = Date.now();
      renderSnapshot();
      setConnection(true);
    } catch (error) {
      setConnection(false);
      if (!quiet) showToast(error.message, true);
    } finally {
      state.snapshotFlight = null;
      if (state.refreshAgain) {
        state.refreshAgain = false;
        await refreshSnapshot({ quiet: true });
      }
    }
  })();
  return state.snapshotFlight;
}

function setConnection(connected) {
  const dot = $("#connection-dot");
  dot.className = `connection-dot ${connected ? "is-live" : "is-down"}`;
  $("#connection-label").textContent = connected ? "Live state" : (state.lastSnapshotAt ? "Updates delayed" : "Disconnected");
  $("#snapshot-stale").hidden = connected;
}

function classifyJob(job) {
  if (job.cancelled_at) return "exception";
  if (job.state === "failed") return "exception";
  if (job.state === "done") return "completed";
  if (job.state === "queued") return "queued";
  return "current";
}

function tripFailure(job) {
  if (job?.workflow?.status !== "failed") return null;
  return job.failure_reason || job.workflow.failure_reason || "Robot trip failed";
}

function activeRecovery(recovery) { return recovery && recovery.phase !== "completed" ? recovery : null; }
function timestamp(value) { const time = Date.parse(value || ""); return Number.isFinite(time) ? time : 0; }
function urgency(job) { return job.priority === "urgent" ? 0 : 1; }
function byId(a, b) { return String(a.job_id).localeCompare(String(b.job_id)); }
function internalJob(job) { return ["return_to_dock", "cancellation_recovery"].includes(job.type); }

function permittedJobAction(job) {
  if (internalJob(job)) return null;
  if (job.type === "logistics_run" && job.state === "assigned" && job.workflow?.status === "active" && job.workflow?.phase === "awaiting_load")
    return {kind: "loaded", label: "Cart loaded"};
  if ((job.state === "at_door" && job.workflow?.status !== "active") || job.state === "with_human") {
    const completion = job.type === "logistics_run" ? "cart_unloaded" : "guest_received";
    return {kind: "complete", completion, label: completion === "cart_unloaded" ? "Cart unloaded" : "Guest received"};
  }
  return null;
}

function deriveRobotIncidents(snapshot, jobsById) {
  const handoffs = snapshot.handoffs || [];
  const recoveries = snapshot.cancellation_recoveries || [];
  return (snapshot.robots || []).flatMap((robot) => {
    const ownership = [robot.current_job_id, robot.dispatch_current_job_id].filter(Boolean);
    const job = ownership.map((id) => jobsById.get(id)).find(Boolean) || null;
    const recovery = activeRecovery(robot.recovery) || recoveries.find((item) => item.robot_id === robot.robot_id && item.phase !== "completed" &&
      [item.current_job_id, item.recovery_job_id, item.original_job_id].some((id) => ownership.includes(id))) || null;
    const mismatch = robot.in_sync === false || (robot.current_job_id && robot.dispatch_current_job_id && robot.current_job_id !== robot.dispatch_current_job_id);
    const fault = ["blocked", "stuck", "offline", "lost"].includes(robot.state) || Boolean(robot.fault_reason);
    const maintenance = handoffs.find((item) => item.related_robot_id === robot.robot_id && item.team === "maintenance" && item.status !== "resolved" &&
      (!item.job_id ? (fault || recovery || mismatch) : ownership.includes(item.job_id) ||
        [recovery?.original_job_id, recovery?.recovery_job_id].includes(item.job_id)));
    const endedHeld = job && ["done", "failed", "with_human"].includes(job.state) &&
      (robot.current_job_id === job.job_id || robot.dispatch_current_job_id === job.job_id || robot.laden);
    const reasons = [tripFailure(job), recovery?.manual_reason, recovery?.failure_reason, robot.fault_reason,
      maintenance?.reason, mismatch ? "Robot and dispatch state disagree" : null,
      endedHeld ? "The request ended while the robot remains assigned or loaded" : null].filter(Boolean);
    if (!(fault || recovery || maintenance || mismatch || endedHeld || tripFailure(job))) return [];
    const reservation = (snapshot.lift_reservations || []).find((item) => item.robot_id === robot.robot_id && item.active);
    const liftBlocked = Boolean(robot.inside_lift || robot.crossing_uncertain || reservation);
    const canConfirm = !mismatch && !liftBlocked && job?.workflow?.status !== "active" &&
      (!recovery || ["awaiting_cargo", "manual_required", "restart_quarantined", "ready_to_release"].includes(recovery.phase));
    return [{robot, job, recovery, maintenance, reasons, reason: reasons[0] || "Robot requires staff review", liftBlocked, canConfirm,
      tone: fault || liftBlocked || ["manual_required", "restart_quarantined"].includes(recovery?.phase) ? "critical" : "warning"}];
  });
}

function buildDashboardModel(snapshot) {
  const jobsById = new Map((snapshot.jobs || []).map((job) => [job.job_id, job]));
  const childrenByParent = new Map();
  for (const job of snapshot.jobs || []) if (job.parent_job_id) {
    if (!childrenByParent.has(job.parent_job_id)) childrenByParent.set(job.parent_job_id, []);
    childrenByParent.get(job.parent_job_id).push(job);
  }
  const recoveryByOriginal = new Map((snapshot.cancellation_recoveries || []).map((recovery) => [recovery.original_job_id, recovery]));
  const robotsById = new Map((snapshot.robots || []).map((robot) => [robot.robot_id, robot]));
  const incidents = deriveRobotIncidents(snapshot, jobsById);
  const incidentByRobot = new Map(incidents.map((incident) => [incident.robot.robot_id, incident]));
  const groups = {current: [], queued: [], exception: [], completed: []};
  for (const job of snapshot.jobs || []) groups[classifyJob(job)].push(job);
  groups.current.sort((a, b) => Number(Boolean(permittedJobAction(b))) - Number(Boolean(permittedJobAction(a))) ||
    Number(Boolean(tripFailure(b))) - Number(Boolean(tripFailure(a))) || urgency(a) - urgency(b) || timestamp(a.created_at) - timestamp(b.created_at) || byId(a, b));
  groups.queued.sort((a, b) => urgency(a) - urgency(b) || (a.dispatch_sequence ?? Infinity) - (b.dispatch_sequence ?? Infinity) || byId(a, b));
  const linkedIncident = (job) => incidents.some((incident) => incident.job?.job_id === job.job_id ||
    [incident.recovery?.original_job_id, incident.recovery?.recovery_job_id].includes(job.job_id));
  groups.exception.sort((a, b) => Number(linkedIncident(b)) - Number(linkedIncident(a)) ||
    timestamp(b.cancelled_at || b.updated_at) - timestamp(a.cancelled_at || a.updated_at) || byId(a, b));
  groups.completed.sort((a, b) => timestamp(b.updated_at) - timestamp(a.updated_at) || byId(a, b));
  const robots = [...(snapshot.robots || [])].sort((a, b) => (a.kind === "delivery" ? 0 : 1) - (b.kind === "delivery" ? 0 : 1) ||
    String(a.name).localeCompare(String(b.name), undefined, {numeric: true}));
  const counts = {current: groups.current.length, queued: groups.queued.length, exception: groups.exception.length,
    completed: groups.completed.length, robots: robots.length, recovery: incidents.length};
  const model = {snapshot, jobsById, childrenByParent, recoveryByOriginal, robotsById, incidents, incidentByRobot, groups, robots, counts};
  counts.ready = robots.filter((robot) => robot.kind === "delivery" && robot.charging ? robot.charging.ready_for_delivery :
    getRobotPresentation(robot, model).operationalLabel === "Available").length;
  counts.charging = robots.filter((robot) => robot.kind === "delivery" && robot.charging?.active).length;
  counts.working = robots.filter((robot) => getRobotPresentation(robot, model).operationalLabel === "Working").length;
  return model;
}

function getRobotPresentation(robot, model) {
  const incident = model.incidentByRobot.get(robot.robot_id);
  const currentJob = model.jobsById.get(robot.current_job_id) || model.jobsById.get(robot.dispatch_current_job_id);
  const lowBattery = robot.battery_pct < (robot.kind === "delivery" ? 20 : 35);
  const liftWait = robot.lift_wait;
  const charging = robot.kind === "delivery" && robot.charging?.active && robot.state === "charging" && robot.dispatch_state === "charging";
  const fullAtDock = robot.kind === "delivery" && robot.battery_pct === 100 && robot.charging?.ready_for_delivery &&
    robot.level === 1 && robot.active_map_level === 1 && robot.nearest_waypoint === "DOCK";
  const operationalLabel = incident ? (incident.liftBlocked ? "Lift recovery required" : incident.recovery &&
    !["awaiting_cargo", "manual_required", "restart_quarantined", "ready_to_release"].includes(incident.recovery.phase) ? "Recovery in progress — unavailable" : "Staff recovery required")
    : liftWait ? (liftWait.routing_status === "waiting_for_available_lift" ? "Waiting for either elevator" : `Waiting for Elevator ${liftWait.lift_id} · #${liftWait.position}`) : currentJob ? "Working"
      : charging ? "Charging"
      : robot.dispatch_state === "available" && !robot.current_job_id && !robot.dispatch_current_job_id && !activeRecovery(robot.recovery) &&
        !robot.fault_reason && !robot.laden && robot.in_sync !== false && !robot.inside_lift && !robot.crossing_uncertain && !lowBattery &&
        (robot.kind !== "delivery" || !robot.charging || robot.charging.ready_for_delivery) ? "Available"
        : lowBattery ? "Low battery — unavailable" : robot.dispatch_state === "charging" ? "Unavailable" : humanize(robot.dispatch_state || robot.state);
  return {incident, currentJob, lowBattery, liftWait, operationalLabel,
    tone: incident?.tone || (charging ? "ok" : lowBattery ? "warning" : statusTone(robot.state)),
    phaseLabel: currentJob ? jobProgress(currentJob) : incident?.recovery ? recoveryProgress(incident.recovery) : charging ?
      `At ground-floor dock · ${robot.charging.ready_for_delivery ? "Ready for delivery work" : "Needs 20% to start a delivery"}${robot.charging.clock_mode === "simulation" ? " · Advance simulation time to charge" : ""}` :
      fullAtDock ? "Fully charged at dock" : "No current task"};
}

function renderSnapshot() {
  const snapshot = state.snapshot;
  if (!snapshot) return;
  const previousModel = state.dashboardModel;
  const model = buildDashboardModel(snapshot);
  state.dashboardModel = model;
  if (!state.liftReviewInitialized) {
    state.reviewedLift = liftReviewContext($("#recovery-robot").value);
    state.liftReviewInitialized = true;
  }
  if (previousModel) {
    const previous = new Set(previousModel.groups.exception.map((job) => job.job_id));
    const newlyClosed = model.groups.exception.filter((job) => !previous.has(job.job_id));
    const newlyFailedTrips = (snapshot.jobs || []).filter((job) => tripFailure(job) &&
      !tripFailure(previousModel.jobsById.get(job.job_id)) && !newlyClosed.some((item) => item.job_id === job.job_id));
    const changed = [...newlyClosed, ...newlyFailedTrips];
    if (changed.length) {
      const notice = $("#event-notice");
      notice.innerHTML = `${changed.length} job${changed.length === 1 ? "" : "s"} had a failure or cancellation: ${changed.map((job) =>
        `<a href="#${classifyJob(job)}-jobs" data-notice-job="${escapeHtml(job.job_id)}">${escapeHtml(job.job_id)}</a>`).join(", ")}`;
      notice.hidden = false;
      clearTimeout(state.eventNoticeTimer);
      state.eventNoticeTimer = setTimeout(() => { notice.hidden = true; }, 8000);
    }
  }
  $("#last-updated").textContent = formatTime(snapshot.generated_at);
  $("#header-health").textContent = `System ${humanize(snapshot.health.status)}`;
  $("#health-status").textContent = humanize(snapshot.health.status);
  $("#health-indicator").className = `health-indicator is-${snapshot.health.status}`;
  $("#count-robots").textContent = snapshot.counts.robots;
  $("#count-jobs").textContent = snapshot.counts.open_jobs;
  $("#count-handoffs").textContent = snapshot.counts.open_handoffs;
  $("#count-failures").textContent = snapshot.counts.failures;
  $("#sim-time").textContent = formatDuration(snapshot.simulated_time_s);
  $("#pms-feed").textContent = snapshot.pms?.last_poll?.errors?.length ? "Retrying" : (snapshot.pms?.enabled ? `Min ${snapshot.pms.clock_minutes}` : "Off");
  $("#control-sim-time").textContent = `${formatDuration(snapshot.simulated_time_s)} elapsed`;
  const execution = snapshot.execution;
  if (execution) {
    $("#execution-status").textContent = `${execution.time_mode === "realtime" ? "Real time · running" : "Simulation time · manual clock"} · ${execution.completion_mode === "return_to_dock" ? "Return to dock after completion" : "Take next queued task"}`;
    $("#execution-error").textContent = execution.scheduler_error || "";
    if (!state.executionDirty) {
      $("#time-mode").value = execution.time_mode;
      $("#completion-mode").value = execution.completion_mode;
    }
    $$("#time-control-form button, #time-control-form input").forEach(element => { element.disabled = execution.time_mode !== "simulation"; });
  }
  renderIncidents(model);
  renderRobots(model);
  $("#workload-fleet").textContent = `${model.counts.robots} robots`;
  $("#workload-current").textContent = model.counts.current;
  $("#workload-queued").textContent = model.counts.queued;
  $("#workload-exceptions").textContent = model.counts.exception;
  $("#workload-completed").textContent = model.counts.completed;
  $("#system-evidence").textContent = `${model.counts.current} current · ${model.counts.queued} queued · ${model.counts.exception} failed or cancelled · ${model.counts.completed} completed · ${model.counts.recovery} robots needing attention${snapshot.health.invariant_errors?.length ? ` · Invariant errors: ${snapshot.health.invariant_errors.join("; ")}` : ""}`;
  renderLifts(snapshot.lifts);
  renderJobs(model);
  renderHandoffs(snapshot.handoffs);
  renderFailures(snapshot.failures);
  renderChatContext(snapshot);
  renderRobotControlOptions(snapshot.robots);
  renderLiftControls(snapshot.lifts);
}

function renderIncidents(model) {
  const banner = $("#incident-banner");
  const incidents = model.incidents;
  const signature = incidents.map((item) => `${item.robot.robot_id}:${item.recovery?.phase || "fault"}:${item.reason}`).join("|");
  if (state.incidentSignature !== null && signature !== state.incidentSignature && incidents.length)
    $("#incident-announcement").textContent = `${incidents.length} robot${incidents.length === 1 ? "" : "s"} need attention. ${incidents.map((item) => item.robot.name).join(", ")}.`;
  state.incidentSignature = signature;
  if (!incidents.length) {
    banner.hidden = true;
    banner.innerHTML = "";
    return incidents;
  }
  const html = `<strong>${incidents.length} robot${incidents.length === 1 ? "" : "s"} need attention</strong><div class="incident-list">${incidents.map(({robot, job, reason}) =>
    `<span><b>${escapeHtml(robot.name)}</b> · ${escapeHtml(reason)} <button type="button" class="detail-command review-recovery" data-review-robot="${escapeHtml(robot.robot_id)}">Review robot</button>${job ? ` <small>${escapeHtml(job.job_id)}</small>` : ""}</span>`).join("")}</div>`;
  if (banner.innerHTML !== html) banner.innerHTML = html;
  banner.hidden = false;
  return incidents;
}

function renderRobots(model) {
  const robots = model.robots;
  $("#robots-meta").textContent = `${robots.length} robots · ${model.counts.ready} ready · ${model.counts.charging} charging · ${model.counts.working} working · ${model.counts.recovery} recovery`;
  setMarkup("#robot-grid", robots.map((robot) => {
    const {incident, currentJob, lowBattery, liftWait, tone, operationalLabel, phaseLabel} = getRobotPresentation(robot, model);
    const location = robot.point || robot.nearest_waypoint || "Location unknown";
    return `<article class="robot-card ${tone === "ok" ? "" : `is-${tone}`}" data-robot-id="${escapeHtml(robot.robot_id)}" tabindex="-1">
      <div class="entity-head"><div><strong>${escapeHtml(robot.name)}</strong><small>${escapeHtml(humanize(robot.kind))}</small></div>${lowBattery ? pill("low_battery", "Low battery") : ""}</div>
      <div class="robot-operational">${escapeHtml(operationalLabel)}</div><p class="robot-phase">${escapeHtml(phaseLabel)}</p>
      <div class="battery-row"><div class="battery-track" aria-label="Battery ${robot.battery_pct} percent"><i style="--battery:${Math.max(0, Math.min(100, robot.battery_pct))}%"></i></div><strong>${robot.battery_pct}%</strong></div>
      <div class="detail-grid">
        <div><span>Level</span><strong>${escapeHtml(robot.level)}</strong></div>
        <div><span>Location</span><strong>${escapeHtml(location)}</strong></div>
        <div><span>Current task</span><strong>${currentJob ? `<button class="link-button" type="button" data-job-id="${escapeHtml(currentJob.job_id)}">${escapeHtml(currentJob.job_id)}</button>` : "None"}</strong></div>
        <div><span>Load</span><strong>${incident?.recovery?.cargo_state === "unknown" ? "Unknown — inspect" : robot.laden ? "Loaded" : "Empty"}</strong></div>
      </div>
      ${currentJob ? `<p class="robot-task">${escapeHtml(humanize(currentJob.type))}${currentJob.item_text || currentJob.load_description ? ` · ${escapeHtml(currentJob.item_text || currentJob.load_description)}` : ""} · To ${escapeHtml(getJobPresentation(currentJob, model).destinationLabel)}</p>` : ""}
      ${liftWait ? `<p class="lift-queue-note">${liftWait.routing_status === "waiting_for_available_lift" ? "Waiting for either elevator" : `Waiting for Elevator ${escapeHtml(liftWait.lift_id)}`} · queue position ${escapeHtml(liftWait.position)} · ${escapeHtml(humanize(liftWait.priority))} priority${liftWait.enqueued_at ? ` · waiting ${escapeHtml(formatDuration(Math.max(0, (Date.now() - Date.parse(liftWait.enqueued_at)) / 1000)))}` : ""}${liftWait.previous_lift_id ? ` · rerouted from Elevator ${escapeHtml(liftWait.previous_lift_id)}` : ""}</p>` : ""}
      ${incident ? `<p class="trip-failure-note"><strong>${incident.canConfirm ? "Action required" : "Recovery / review"}</strong><span>${escapeHtml(incident.reasons.join(" · "))}</span><span>${incident.liftBlocked ? "Verify lift extraction in Fault controls." : incident.canConfirm ? "Inspect robot and remove cargo, then confirm physical recovery." : "Monitor recovery and review robot state."}</span></p>` : ""}
      ${robot.fault_reason ? `<p class="fault-note">${escapeHtml(robot.fault_reason)}</p>` : ""}
      <details class="robot-telemetry" data-detail-id="${escapeHtml(robot.robot_id)}"><summary>Robot and dispatch state</summary><p>Simulator: ${escapeHtml(humanize(robot.state))} · ${escapeHtml(robot.current_job_id || "No task")}<br>Dispatch: ${escapeHtml(humanize(robot.dispatch_state))} · ${escapeHtml(robot.dispatch_current_job_id || "No task")}<br>Selected elevator: ${escapeHtml(robot.selected_lift_id || "None")} · Occupied elevator: ${escapeHtml(robot.occupied_lift_id || "None")}${liftWait ? `<br>Lift wait ${escapeHtml(liftWait.request_id)} · original sequence ${escapeHtml(liftWait.sequence)} · route revision ${escapeHtml(liftWait.route_revision)}${liftWait.reroute_reason ? ` · ${escapeHtml(liftWait.reroute_reason)}` : ""}` : ""}</p></details>
      ${incident ? incident.liftBlocked
        ? `<button type="button" class="detail-command open-lift-recovery" data-robot-id="${escapeHtml(robot.robot_id)}" ${state.pendingActions.has(`robot:${robot.robot_id}`) ? "disabled" : ""}>Open lift recovery controls</button>`
        : incident.canConfirm
          ? `<button type="button" class="detail-command robot-recover" data-robot-id="${escapeHtml(robot.robot_id)}" ${state.pendingActions.has(`robot:${robot.robot_id}`) ? "disabled" : ""}>Confirm physical recovery</button>` : "" : ""}
    </article>`;
  }).join(""));
}

function renderLifts(lifts) {
  const reachable = lifts.filter((lift) => lift.reachable).length;
  $("#lifts-meta").textContent = `${reachable} of ${lifts.length} reachable`;
  $("#lift-grid").innerHTML = lifts.map((lift) => {
    const reservation = lift.active_reservation;
    const queue = lift.lift_wait_queue || [];
    return `<article class="lift-card">
      <div class="floor-readout"><span>Floor</span><strong>${escapeHtml(lift.current_floor ?? "--")}</strong></div>
      <div class="lift-detail">
        <div class="entity-head"><div><strong>Elevator ${escapeHtml(lift.lift_id)}</strong><small>${lift.reachable ? escapeHtml(humanize(lift.mode)) + " mode" : "Controller unavailable"}</small></div>${pill(lift.status)}</div>
        <div class="detail-grid">
          <div><span>Motion</span><strong>${escapeHtml(humanize(lift.motion))}</strong></div>
          <div><span>Doors</span><strong>${escapeHtml(humanize(lift.door_state))}</strong></div>
          <div><span>Control</span><strong>${lift.control_enabled ? "Enabled" : "Released"}</strong></div>
          <div><span>Reservation</span><strong>${escapeHtml(reservation?.robot_id || "None")}</strong></div>
        </div>
        <div class="lift-queue"><strong>Waiting for this elevator</strong>${queue.length
          ? `<ol>${queue.map((item) => `<li><span>${escapeHtml(item.job_id)} · ${escapeHtml(item.robot_id)}</span><b>${escapeHtml(humanize(item.priority))} · #${escapeHtml(item.position)}</b></li>`).join("")}</ol>`
          : `<span>None</span>`}</div>
        ${lift.routing_hold ? `<div class="lift-flags">Routing hold: ${escapeHtml(lift.routing_hold)} · use Restore after verifying the lift</div>` : lift.routing_health?.status === "unavailable" ? `<div class="lift-flags">Routing unavailable: ${escapeHtml(lift.routing_health.reason || "controller did not confirm availability")}</div>` : lift.error ? `<div class="lift-flags">${escapeHtml(lift.error)}</div>` : lift.status_flags.length ? `<div class="lift-flags">${escapeHtml(lift.status_flags.map(humanize).join(", "))}</div>` : ""}
      </div>
    </article>`;
  }).join("");
}

function getJobPresentation(job, model) {
  const section = classifyJob(job);
  const internal = internalJob(job);
  const trip = tripFailure(job);
  const outcomeLabel = job.cancelled_at ? "Cancelled" : job.state === "failed" ? "Failed" : job.state === "done"
    ? trip ? "Closed by staff — robot trip failed" : "Completed" : job.state === "queued" ? "Queued" :
      trip ? `Robot trip failed · ${job.state === "with_human" ? `With ${humanize(job.assigned_team || "staff")}` : humanize(job.state)}` :
      job.state === "new" ? "Awaiting dispatch" : job.state === "with_human" ? `With ${humanize(job.assigned_team || "staff")}` :
        ["assigned", "at_door"].includes(job.state) ? humanize(job.state) : "Unknown status — review";
  const recovery = job.recovery || model.recoveryByOriginal.get(job.job_id);
  const incident = model.incidents.find((item) => item.job?.job_id === job.job_id ||
    [item.recovery?.original_job_id, item.recovery?.recovery_job_id].includes(job.job_id));
  const recoveryLabel = incident ? incident.recovery ? recoveryProgress(incident.recovery) : "Robot recovery required"
    : recovery?.phase === "completed" ? "Recovery completed" : job.cancelled_at && !job.assigned_robot_id ? "No robot recovery required" :
      section === "exception" ? "No active robot recovery indicated" : "";
  const linked = [...(model.childrenByParent.get(job.job_id) || []),
    ...[job.parent_job_id, job.cancellation_recovery_id].map((id) => model.jobsById.get(id)).filter(Boolean)]
    .filter((item, index, items) => items.findIndex((other) => other.job_id === item.job_id) === index);
  const linkedIssue = linked.find((item) => item.state === "failed" || tripFailure(item));
  const destinationLabel = job.type === "logistics_run"
    ? `${job.origin_point || job.pickup_point || "Origin unknown"}${job.origin_level ? ` (L${job.origin_level})` : ""} → ${job.destination_point || job.room || "Destination unknown"}${job.destination_level || job.target_level ? ` (L${job.destination_level || job.target_level})` : ""}`
    : job.room || job.destination_point || (job.target_level ? `Level ${job.target_level}` : "Unknown");
  return {section, internal, outcomeLabel, outcomeTone: job.cancelled_at || job.state === "failed" || trip ? "failed" :
      !["new", "assigned", "at_door", "with_human", "queued", "done"].includes(job.state) ? "warning" : job.state,
    reason: job.failure_reason || trip || "", recoveryLabel, destinationLabel,
    handlerLabel: job.assigned_team || job.assigned_robot_id || "Unassigned", action: permittedJobAction(job), linked, linkedIssue};
}

function liftReviewContext(robotId) {
  const robot = state.snapshot?.robots.find((item) => item.robot_id === robotId);
  const reservation = state.snapshot?.lift_reservations?.find((item) => item.robot_id === robotId && item.active);
  return robot && reservation ? {robotId, reservationId: reservation.reservation_id, jobId: reservation.job_id,
    generation: robot.assignment_generation, currentJobId: robot.current_job_id} : null;
}

function sameLiftReview(a, b) {
  return Boolean(a && b && a.robotId === b.robotId && a.reservationId === b.reservationId && a.jobId === b.jobId &&
    a.generation === b.generation && a.currentJobId === b.currentJobId);
}

function jobSearchText(job, presentation) {
  return [job.job_id, job.type, job.item_text, job.load_description, job.assigned_robot_id, job.assigned_team,
    presentation.destinationLabel, presentation.reason, presentation.recoveryLabel].join(" ").toLowerCase();
}

function renderJobRow(job, model, section) {
  const info = getJobPresentation(job, model);
  const action = info.action;
  const actionHtml = action ? `<button class="detail-command job-${action.kind}" type="button" data-job-id="${escapeHtml(job.job_id)}" ${action.completion ? `data-completion="${action.completion}"` : ""} ${state.pendingActions.has(`job:${job.job_id}`) ? "disabled" : ""}>${escapeHtml(action.label)}</button>`
    : section === "exception" ? `<button class="detail-command" type="button" data-job-id="${escapeHtml(job.job_id)}">Review job</button>` : "—";
  const links = info.linked.map((item) => `<button class="link-button" type="button" data-job-id="${escapeHtml(item.job_id)}">${escapeHtml(item.job_id)}</button>`).join(", ");
  const description = job.item_text || job.load_description || "";
  return `<tr class="${tripFailure(job) ? "is-trip-failed" : ""}">
    <td><button class="link-button" type="button" data-job-id="${escapeHtml(job.job_id)}">${escapeHtml(job.job_id)}</button>
      <span class="job-subline">${escapeHtml(humanize(job.type))}${info.internal ? " · Internal robot task" : ""}${description ? ` · ${escapeHtml(description)}` : ""}</span>
      ${job.parent_job_id ? `<span class="job-subline">Parent <button class="link-button" type="button" data-job-id="${escapeHtml(job.parent_job_id)}">${escapeHtml(job.parent_job_id)}</button></span>` : ""}
      ${links ? `<span class="job-subline">Linked: ${links}</span>` : ""}${info.linkedIssue ? `<span class="job-reason">Linked task ${escapeHtml(info.linkedIssue.job_id)} failed — review robot and job</span>` : ""}</td>
    <td>${escapeHtml(info.destinationLabel)}</td><td>${escapeHtml(humanize(job.priority))}</td><td>${escapeHtml(humanize(info.handlerLabel))}</td>
    <td>${pill(info.outcomeTone, info.outcomeLabel)}<div class="job-progress">${escapeHtml(jobProgress(job))}</div>${info.reason && section === "exception" ? `<div class="job-reason">${escapeHtml(info.reason)}</div>` : ""}${info.recoveryLabel ? `<div class="job-recovery">${escapeHtml(info.recoveryLabel)}</div>` : ""}</td>
    <td class="mono">${timeMarkup(section === "queued" ? job.created_at : job.updated_at, section === "exception" || section === "completed")}</td><td>${actionHtml}</td>
  </tr>`;
}

function renderJobs(model) {
  const focused = $("#job-sections").contains(document.activeElement) ?
    {element: document.activeElement, jobId: document.activeElement.dataset.jobId, className: document.activeElement.className} : null;
  const names = {current: "current", queued: "queued", exception: "exception", completed: "completed"};
  for (const section of Object.keys(names)) {
    const all = model.groups[section];
    const count = all.length;
    const internal = all.filter(internalJob).length;
    $(`#${section}-jobs-count`).textContent = `${count} job${count === 1 ? "" : "s"}${internal ? ` · ${count - internal} service, ${internal} internal` : ""}`;
    let shown = all;
    if (section === "exception" || section === "completed") {
      const ui = state.historyUi[section];
      shown = all.filter((job) => {
        if (section === "exception" && ui.outcome !== "all" && (job.cancelled_at ? "cancelled" : "failed") !== ui.outcome) return false;
        return !ui.query || jobSearchText(job, getJobPresentation(job, model)).includes(ui.query);
      });
      const pages = Math.max(1, Math.ceil(shown.length / ui.pageSize));
      ui.page = Math.min(ui.page, pages - 1);
      const total = shown.length;
      shown = shown.slice(ui.page * ui.pageSize, (ui.page + 1) * ui.pageSize);
      $(`#${section}-results`).textContent = `Showing ${shown.length} of ${total}${total !== count ? ` matching (${count} total)` : ""}`;
      $(`#${section}-page-label`).textContent = `Page ${ui.page + 1} of ${pages}`;
      $(`[data-page="${section}:prev"]`).disabled = ui.page === 0;
      $(`[data-page="${section}:next"]`).disabled = ui.page >= pages - 1;
    }
    setMarkup(`#${section}-jobs-body`, shown.length ? shown.map((job) => renderJobRow(job, model, section)).join("") :
      `<tr><td colspan="7" class="empty-row">${section === "current" || section === "queued" ? `No ${section} jobs` : "No jobs match this view"}</td></tr>`);
  }
  if (focused?.jobId && !focused.element.isConnected) {
    const replacement = $$("#job-sections [data-job-id]").find((item) => item.dataset.jobId === focused.jobId && item.className === focused.className);
    replacement?.focus({preventScroll: true});
  }
}

function renderHandoffs(handoffs) {
  $("#handoffs-meta").textContent = `${handoffs.length} records`;
  $("#handoffs-more").hidden = handoffs.length <= state.handoffLimit;
  $("#handoffs-more").textContent = `Show more handoffs (${Math.max(0, handoffs.length - state.handoffLimit)} remaining)`;
  setMarkup("#handoff-list", handoffs.length ? [...handoffs].sort((a, b) => Number(a.status === "resolved") - Number(b.status === "resolved") || timestamp(b.updated_at) - timestamp(a.updated_at)).slice(0, state.handoffLimit).map((handoff) => `<article class="record-item">
    <i class="record-marker" aria-hidden="true"></i><div><strong>${escapeHtml(humanize(handoff.team))} ${pill(handoff.status)}</strong><span>${escapeHtml(handoff.reason)}<br>${escapeHtml(handoff.job_id)}</span></div><time>${formatTime(handoff.updated_at)}</time>
  </article>`).join("") : emptyState("No human handoffs"));
}

function renderFailures(failures) {
  $("#failures-meta").textContent = `${failures.length} records`;
  $("#failure-list").innerHTML = failures.length ? failures.map((failure) => `<article class="record-item">
    <i class="record-marker" aria-hidden="true"></i><div><strong>${escapeHtml(humanize(failure.source))} ${pill(failure.severity)}</strong><span>${escapeHtml(failure.reason)}${failure.job_id ? `<br>${escapeHtml(failure.job_id)}` : ""}</span></div><time>${formatTime(failure.timestamp)}</time>
  </article>`).join("") : emptyState("No failure records");
}

function emptyState(label) {
  return `<div class="empty-state"><strong>${escapeHtml(label)}</strong></div>`;
}

function renderChatContext(snapshot) {
  const available = state.dashboardModel?.counts.ready ?? 0;
  $("#chat-context").innerHTML = `
    <div class="context-metric"><span>Available robots</span><strong>${available}</strong></div>
    <div class="context-metric"><span>Open jobs</span><strong>${snapshot.counts.open_jobs}</strong></div>
    <div class="context-metric"><span>Open handoffs</span><strong>${snapshot.counts.open_handoffs}</strong></div>
    <div class="context-metric"><span>Active failures</span><strong>${snapshot.counts.failures}</strong></div>`;
}

function renderRobotControlOptions(robots) {
  const select = $("#control-robot");
  const current = select.value;
  select.innerHTML = robots.map((robot) => `<option value="${escapeHtml(robot.robot_id)}">${escapeHtml(robot.name)} - ${escapeHtml(humanize(robot.state))}</option>`).join("");
  if (robots.some((robot) => robot.robot_id === current)) select.value = current;
  syncForceFailureButton();
}

function syncForceFailureButton() {
  const robot = state.snapshot?.robots.find((item) => item.robot_id === $("#control-robot").value);
  $("#force-failure-button").disabled = !robot?.current_job_id || state.busy;
}

function renderLiftControls(lifts) {
  $("#lift-controls").innerHTML = lifts.map((lift) => `<article class="lift-control-row" data-lift-id="${escapeHtml(lift.lift_id)}">
    <div class="lift-control-label"><strong>Elevator ${escapeHtml(lift.lift_id)}</strong><span>${escapeHtml(humanize(lift.status))}</span></div>
    <label class="duration-field">Duration<input type="number" min="1" max="86400" step="1" value="90" aria-label="Elevator ${escapeHtml(lift.lift_id)} out of service duration in seconds"></label>
    <div class="lift-control-actions"><button class="danger-command lift-oos" type="button">Out of service</button><button class="secondary-command lift-restore" type="button">Restore</button></div>
  </article>`).join("");
}

function chatDetails(message) {
  if (!message.details?.length) return "";
  const sections = message.details.map((section) => `<section class="chat-detail-section">
    <h3>${escapeHtml(section.title)}</h3><dl>${(section.facts || []).map((fact) =>
      `<div><dt>${escapeHtml(fact.label)}</dt><dd>${escapeHtml(fact.value)}</dd></div>`).join("")}</dl>
  </section>`).join("");
  const checked = message.observedAt ? `<footer class="chat-detail-time">Status checked at <time datetime="${escapeHtml(message.observedAt)}">${escapeHtml(new Date(message.observedAt).toLocaleString())}</time></footer>` : "";
  return `<details class="chat-details" data-turn-id="${escapeHtml(message.turnId)}"${message.detailsOpen ? " open" : ""}>
    <summary>View details</summary><div class="chat-details-body">${sections}${checked}</div></details>`;
}

function jobProgress(job) {
  if (job.lift_wait) return `${job.lift_wait.routing_status === "waiting_for_available_lift" ? "Waiting for either elevator" : `Waiting for Elevator ${job.lift_wait.lift_id}`} · queue position ${job.lift_wait.position} · ${humanize(job.lift_wait.priority)} priority`;
  if (job.type === "cancellation_recovery") return job.state === "done" ? "Cancellation recovery completed" : "Recovery in progress";
  if (job.type === "return_to_dock") return job.state === "done" ? "At dock" : job.state === "failed" ? "Return to dock failed" : "Returning to dock";
  if (job.cancelled_at) return "Request cancelled";
  if (tripFailure(job)) return `${tripFailure(job)} · ${job.state === "done" ? "Job closed by staff" : humanize(job.state)}`;
  if (job.state === "done") return tripFailure(job) ? "Closed by staff after robot trip failed" : "Completed";
  if (["failed", "with_human"].includes(job.state)) return job.failure_reason || "Staff follow-up";
  if (job.state === "queued") return "Waiting for an eligible robot";
  const phase = job.workflow?.phase;
  const phases = {starting: "Starting", travelling_to_guest: "Travelling to guest", travelling_to_load: "Travelling to loading point",
    travelling_to_destination: "Travelling to destination", travelling_to_lift: "Travelling to lift", waiting_for_lift: "Waiting for an elevator",
    waiting_for_robot_mode: "Waiting for lift control", waiting_for_pickup: "Waiting for lift at pickup", boarding: "Boarding lift",
    riding: "Riding lift", localizing: "Checking position", alighting: "Leaving lift", returning_to_dock: "Returning to dock",
    awaiting_load: "Staff: load cart and confirm", awaiting_unload: "Staff: unload cart and confirm", awaiting_guest: "Waiting for guest receipt", docked: "At dock"};
  const text = phases[phase] || (phase ? humanize(phase) : "Waiting to start");
  const age = job.workflow?.updated_at ? Math.max(0, (Date.now() - Date.parse(job.workflow.updated_at)) / 1000) : 0;
  return `${text}${age >= 5 ? ` · ${formatDuration(age)} since last progress update (wall clock)` : ""}${age > 180 && phase !== "waiting_for_lift" && job.workflow?.status === "active" ? " · taking longer than expected" : ""}`;
}

function recoveryProgress(recovery) {
  if (recovery.phase === "completed") return "Recovery completed";
  if (recovery.phase === "stabilizing") return "Cancelled — finishing safe movement or lift exit";
  if (recovery.phase === "waiting_for_lift") return recovery.lift_wait?.routing_status === "waiting_for_available_lift" ? "Waiting for either elevator for recovery" : `Waiting for Elevator ${recovery.lift_wait?.lift_id || "?"} for recovery`;
  if (recovery.phase === "riding") return "Cancelled — riding to safe lift exit";
  if (recovery.phase === "awaiting_cargo") return "At recovery point — awaiting staff cargo confirmation";
  if (["manual_required", "restart_quarantined"].includes(recovery.phase)) return `Manual recovery required${recovery.manual_reason ? `: ${recovery.manual_reason}` : ""}`;
  if (recovery.phase === "returning") return recovery.target_reason === "recorded loading origin"
    ? "Returning cancelled Logistics load to origin" : `Returning cancelled robot to ${recovery.target_point || "recovery point"}`;
  if (recovery.phase === "ready_to_start") return "Cancelled — preparing recovery return";
  if (recovery.phase === "ready_to_release") return "Recovery point reached — releasing robot";
  return "Cancellation recovery requested";
}

function renderChat() {
  const feed = $("#chat-feed");
  const previousScroll = feed.scrollTop;
  const nearBottom = feed.scrollHeight - feed.clientHeight - previousScroll < 48;
  const focusedTurn = document.activeElement?.closest?.(".chat-details")?.dataset.turnId;
  $$(".chat-details", feed).forEach((panel) => {
    const message = state.chat.find((item) => item.turnId === panel.dataset.turnId);
    if (message) message.detailsOpen = panel.open;
  });
  const readingDetails = state.chat.some((message) => message.detailsOpen);
  if (!state.chat.length) {
    feed.innerHTML = `<div class="empty-state"><strong>No messages in this session</strong><span>Agent responses use the current operations state.</span></div>`;
    return;
  }
  feed.innerHTML = state.chat.map((message) => `<article class="chat-message ${message.role === "user" ? "is-user" : "is-agent"}">
    <span>${message.role === "user" ? "Staff" : "Operations agent"}</span><p>${escapeHtml(message.text)}</p>
    ${chatDetails(message)}
  </article>`).join("") + (state.chatPending ? `<div class="chat-pending" role="status">Checking your request…</div>` : "");
  if (focusedTurn) {
    const panel = $$(".chat-details", feed).find((item) => item.dataset.turnId === focusedTurn);
    $("summary", panel || feed)?.focus({ preventScroll: true });
  }
  feed.scrollTop = nearBottom && !readingDetails ? feed.scrollHeight : previousScroll;
}

async function agentConfigurationApi(path, body = null) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), body ? 20000 : 8000);
  try {
    const response = await fetch(path, {
      method: body ? "POST" : "GET",
      headers: { "Content-Type": "application/json", ...(body ? { "X-Agent-Setup-Token": state.agentSetup.token || "" } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: controller.signal,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.error || "Configuration request failed.");
      error.code = payload.code || "request_failed";
      error.httpStatus = response.status;
      throw error;
    }
    return payload;
  } finally { clearTimeout(timer); }
}

function acceptAgentStatus(status) {
  const setup = state.agentSetup;
  const old = setup.status;
  if (old?.instance_id === status.instance_id && Number(status.status_sequence) < Number(old.status_sequence)) return;
  if (old?.instance_id && old.instance_id !== status.instance_id) {
    setup.mutationGeneration += 1;
    setup.pending.clear();
    setup.selectedProvider = null;
    setup.dirtyModels.clear();
  }
  setup.status = status;
  if (status.managed) setup.selectedProvider = status.active_provider;
  setup.token = status.csrf_token;
  setup.statusError = false;
  if (old && (old.instance_id !== status.instance_id || old.context_generation !== status.context_generation)) {
    $("#agent-context-notice").hidden = false;
  }
  renderAgentConfiguration();
}

async function refreshAgentConfiguration() {
  const setup = state.agentSetup;
  const sequence = ++setup.requestSequence;
  const generation = setup.mutationGeneration;
  try {
    const status = await agentConfigurationApi("/agent/v1/configuration");
    if (sequence !== setup.requestSequence || generation !== setup.mutationGeneration) return;
    acceptAgentStatus(status);
  } catch (_) {
    if (sequence !== setup.requestSequence || generation !== setup.mutationGeneration) return;
    setup.statusError = true;
    renderAgentConfiguration();
  }
}

function renderAgentConfiguration() {
  const setup = state.agentSetup;
  const status = setup.status;
  if (!status) {
    $("#agent-setup-summary").textContent = setup.statusError ? "Configuration status unavailable" : "Reading agent configuration…";
    updateChatAvailability();
    return;
  }
  if (!setup.selectedProvider || !status.providers?.[setup.selectedProvider]) setup.selectedProvider = status.active_provider;
  $("#setup-provider-select").value = setup.selectedProvider;
  $("#setup-provider-select").hidden = !status.managed;
  const active = status.providers?.[status.active_provider];
  const label = { openai: "OpenAI", gemini: "Gemini", anthropic: "Claude (Anthropic)" }[status.active_provider] || "Injected agent";
  let summary = status.mode === "offline" ? "Offline mode active. Live providers are not used. Restart without HOTEL_AGENT_MODE=offline to enable live chat."
    : !status.managed ? "Injected agent model active. API setup is unavailable."
    : !status.chat_available && !active?.configured ? `${label} chat unavailable. Set ${active?.environment_variable || "its API key"} in the environment and restart.`
    : !status.chat_available ? `${label} chat unavailable. Check the environment key, model, and account permissions.`
    : `${label} · ${active?.model || ""} · ${active?.verification || "unchecked"}`;
  $("#agent-setup-summary").textContent = summary;
  $$(".setup-provider").forEach((form) => {
    const provider = form.dataset.provider;
    const item = status.providers?.[provider];
    if (!item) { form.hidden = true; return; }
    form.hidden = !status.managed || provider !== setup.selectedProvider;
    $(".setup-effective", form).textContent = item.configured
      ? `API credential: Configured via ${item.environment_variable}.`
      : `${item.environment_variable} is not configured. Set it in the environment before starting the application.`;
    $(".setup-verification", form).textContent = `Effective model: ${item.model} · Connection: ${item.verification}`;
    const modelSelect = $(".setup-model", form);
    const options = item.model_options || [];
    const signature = JSON.stringify(options);
    if (modelSelect.dataset.modelOptions !== signature) {
      modelSelect.innerHTML = `${options.map(model => `<option value="${escapeHtml(model)}">${escapeHtml(model)}</option>`).join("")}<option value="__custom__">Custom...</option>`;
      modelSelect.dataset.modelOptions = signature;
    }
    if (!setup.dirtyModels.has(provider)) setModelControls(form, item.model, options);
    else $(".setup-custom-model-wrap", form).hidden = modelSelect.value !== "__custom__";
    const pending = setup.pending.has(provider);
    $(".setup-save", form).disabled = pending;
  });
  updateChatAvailability();
}

function setModelControls(form, model, options) {
  const select = $(".setup-model", form);
  const custom = $(".setup-custom-model", form);
  const predefined = options.includes(model);
  select.value = predefined ? model : "__custom__";
  custom.value = predefined ? "" : model;
  $(".setup-custom-model-wrap", form).hidden = predefined;
}

function getSelectedModelId(form) {
  const select = $(".setup-model", form);
  return select.value === "__custom__" ? $(".setup-custom-model", form).value.trim() : select.value;
}

function selectSetupProvider(provider) {
  const setup = state.agentSetup;
  if (!setup.status?.providers?.[provider]) return;
  setup.selectedProvider = provider;
  setup.dirtyModels.delete(provider);
  renderAgentConfiguration();
  if (provider !== setup.status.active_provider) runAgentConfigurationAction(provider, "active");
}

function updateChatAvailability() {
  const setup = state.agentSetup;
  const status = setup.status;
  const available = Boolean(status?.chat_available);
  $("#chat-form button").disabled = state.busy || !available;
  const retryButton = $("#chat-retry");
  if (retryButton) retryButton.disabled = state.busy || !available;
  const banner = $("#agent-chat-status");
  if (setup.statusError) banner.textContent = "Configuration status unavailable";
  else if (!status) banner.textContent = "Reading agent configuration…";
  else if (status.mode === "offline") banner.textContent = "Offline heuristic mode active";
  else if (!status.managed) banner.textContent = "Injected agent model active";
  else if (!available) {
    const active = status.providers[status.active_provider];
    banner.textContent = active.configured
      ? "Selected provider rejected its environment configuration. Check the key, model, and account permissions."
      : `Selected provider is not configured. Set ${active.environment_variable} in the environment and restart.`;
  }
  else banner.textContent = `${{openai:"OpenAI", gemini:"Gemini", anthropic:"Claude (Anthropic)"}[status.active_provider]} · ${status.providers[status.active_provider].model} · ${status.providers[status.active_provider].verification}`;
}

async function submitAgentModel(form) {
  const provider = form.dataset.provider;
  if (state.agentSetup.pending.has(provider)) return;
  const model = getSelectedModelId(form);
  const modelInput = $(".setup-model", form).value === "__custom__" ? $(".setup-custom-model", form) : $(".setup-model", form);
  if (!model || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(model)) {
    $(".setup-error", form).textContent = model ? "Enter a valid model ID." : "Enter a model ID.";
    modelInput.focus();
    return;
  }
  await runAgentConfigurationAction(provider, "model", {model}, form);
}

async function runAgentConfigurationAction(provider, action, fields = {}, form = null) {
  const setup = state.agentSetup;
  form = form || $(`.setup-provider[data-provider="${provider}"]`);
  if (!setup.status || setup.pending.has(provider)) return;
  const generation = ++setup.mutationGeneration;
  setup.requestSequence += 1;
  setup.pending.add(provider);
  $(".setup-error", form).textContent = "";
  $(".setup-status", form).textContent = action === "model" ? "Applying model…" : "Selecting provider…";
  renderAgentConfiguration();
  try {
    const result = await agentConfigurationApi(`/agent/v1/configuration/${action}`,
      {provider, expected_revision: setup.status.revision, ...fields});
    if (generation !== setup.mutationGeneration) return;
    if (action === "model") setup.dirtyModels.delete(provider);
    acceptAgentStatus(result.configuration);
    $(".setup-status", form).textContent = action === "model"
      ? `Model applied: ${result.configuration.providers[provider].model}.`
      : "Provider selected for chat.";
  } catch (error) {
    if (generation !== setup.mutationGeneration) return;
    $(".setup-error", form).textContent = error.name === "AbortError" || error instanceof TypeError
      ? "Update outcome could not be confirmed. Refreshing configuration status."
      : error.message;
    if (error.code === "invalid_model") ($(".setup-model", form).value === "__custom__" ? $(".setup-custom-model", form) : $(".setup-model", form)).focus();
    if (action === "active") setup.selectedProvider = setup.status.active_provider;
    await refreshAgentConfiguration();
  } finally {
    if (generation === setup.mutationGeneration) {
      setup.pending.delete(provider);
      renderAgentConfiguration();
      refreshAgentConfiguration();
    }
  }
}

async function sendChat(message, clientMessageId = globalThis.crypto?.randomUUID?.() || `message-${Date.now()}`, retry = false) {
  if (!state.agentSetup.status?.chat_available || !state.agentSetup.token) return;
  if (!retry) state.chat.push({ role: "user", text: message });
  state.chatPending = true;
  $("#chat-retry").hidden = true;
  renderChat();
  setBusy(true);
  try {
    const result = await api("/agent/v1/chat", { method: "POST", headers: {"X-Agent-Setup-Token": state.agentSetup.token}, body: JSON.stringify({ message, conversation_id: state.conversationId, client_message_id: clientMessageId }) });
    if (!result || !(result.summary || result.reply)) throw new Error("The server returned no request outcome.");
    state.chatPending = false;
    state.unconfirmedChat = null;
    state.chat.push({ role: "agent", text: result.summary || result.reply, status: result.status,
      turnId: result.turn_id, details: result.details || [], observedAt: result.observed_at });
    renderChat();
    await Promise.all([refreshSnapshot(), refreshAudit()]);
  } catch (error) {
    state.chatPending = false;
    state.unconfirmedChat = /(?:^|\n)\s*(?:\d+[.)]|[-*])\s+.+\n\s*(?:\d+[.)]|[-*])\s+/m.test(message)
      ? {message, clientMessageId} : null;
    $("#chat-retry").hidden = !state.unconfirmedChat;
    state.chat.push({ role: "agent", text: "I couldn't confirm the outcome. Check the job list before submitting again.",
      status: "unconfirmed", turnId: `connection-${Date.now()}`,
      details: [{ title: "Connection issue", facts: [{ label: "Reason", value: error.message }] }] });
    renderChat();
    showToast(error.message, true);
  } finally {
    setBusy(false);
  }
}

async function runAction(path, body, successMessage) {
  setBusy(true);
  try {
    const result = await api(path, { method: "POST", body: JSON.stringify(body) });
    showToast(successMessage);
    await Promise.all([refreshSnapshot(), refreshAudit()]);
    return result;
  } catch (error) {
    showToast(error.message, true);
    await refreshAudit();
    throw error;
  } finally {
    setBusy(false);
  }
}

function setBusy(busy) {
  state.busy = busy;
  $("#refresh-button").disabled = busy;
  updateChatAvailability();
  syncForceFailureButton();
}

async function refreshAudit() {
  try {
    const payload = await api("/operations/v1/audit");
    state.audit = payload.events;
    renderAudit();
  } catch (error) {
    showToast(error.message, true);
  }
}

function renderAudit() {
  const kind = $("#audit-kind-filter").value;
  const status = $("#audit-status-filter").value;
  const search = $("#audit-search").value.trim().toLowerCase();
  const records = state.audit.filter((event) => {
    if (kind !== "all" && event.kind !== kind) return false;
    if (status !== "all" && event.status !== status) return false;
    return !search || JSON.stringify(event).toLowerCase().includes(search);
  });
  $("#audit-body").innerHTML = records.length ? records.map((event) => {
    const action = event.kind === "agent_turn" ? "Agent turn" : humanize(event.action);
    const target = event.kind === "agent_turn" ? truncate(event.user_message, 42) : `${humanize(event.target_type)} ${event.target_id}`;
    return `<tr><td class="mono">${formatTime(event.created_at)}</td><td>${escapeHtml(humanize(event.kind))}</td><td>${escapeHtml(action)}</td><td>${escapeHtml(target)}</td><td>${pill(event.status)}</td><td><button class="detail-command" type="button" data-audit-id="${escapeHtml(event.id)}">View</button></td></tr>`;
  }).join("") : `<tr><td colspan="6" class="empty-row">No audit records match these filters</td></tr>`;
}

function truncate(value, length) {
  const text = String(value || "");
  return text.length > length ? `${text.slice(0, length - 1)}...` : text;
}

async function showJobDetail(jobId) {
  try {
    const record = await api(`/operations/v1/jobs/${encodeURIComponent(jobId)}`);
    openDetail(jobId, record);
  } catch (error) {
    showToast(error.message, true);
  }
}

function openDetail(title, record) {
  $("#detail-title").textContent = title;
  $("#detail-content").textContent = JSON.stringify(record, null, 2);
  $("#detail-dialog").showModal();
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.className = `toast is-visible${isError ? " is-error" : ""}`;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { toast.className = "toast"; }, 3200);
}

function switchView(view) {
  if (!viewTitles[view]) view = "dashboard";
  state.activeView = view;
  $$("[data-view-panel]").forEach((panel) => panel.classList.toggle("is-visible", panel.dataset.viewPanel === view));
  $$("[data-view]").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("is-active", active);
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  });
  $("#view-eyebrow").textContent = viewTitles[view][0];
  $("#view-title").textContent = viewTitles[view][1];
  window.scrollTo({ top: 0, behavior: "auto" });
  if (view === "audit") refreshAudit();
  if (view === "agent-setup" || view === "chat") refreshAgentConfiguration();
}

function bindEvents() {
  $("#setup-provider-select").addEventListener("change", event => selectSetupProvider(event.target.value));
  $$(".setup-provider").forEach((form) => {
    form.addEventListener("submit", event => { event.preventDefault(); submitAgentModel(form); });
    $(".setup-model", form).addEventListener("change", () => {
      state.agentSetup.dirtyModels.add(form.dataset.provider);
      const custom = $(".setup-model", form).value === "__custom__";
      $(".setup-custom-model-wrap", form).hidden = !custom;
      if (custom) $(".setup-custom-model", form).focus();
    });
    $(".setup-custom-model", form).addEventListener("input", () => state.agentSetup.dirtyModels.add(form.dataset.provider));
  });
  window.addEventListener("focus", () => { if (["chat", "agent-setup"].includes(state.activeView)) refreshAgentConfiguration(); });
  $("#execution-form").addEventListener("change", () => { state.executionDirty = true; });
  $("#execution-form").addEventListener("submit", async event => {
    event.preventDefault();
    try {
      await runAction("/operations/v1/execution", {time_mode: $("#time-mode").value, completion_mode: $("#completion-mode").value}, "Operating modes updated");
      state.executionDirty = false;
      renderSnapshot();
    } catch (_) { /* runAction displays the error and retains the selected values. */ }
  });
  $("#lift-recovery-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const robotId = $("#recovery-robot").value;
    const reviewed = state.reviewedLift;
    if (!sameLiftReview(reviewed, liftReviewContext(robotId))) { showToast("Lift assignment changed. Review the robot and reservation again.", true); await refreshSnapshot(); return; }
    const actionKey = `robot:${robotId}`;
    if (state.pendingActions.has(actionKey)) return;
    state.pendingActions.add(actionKey);
    const body = {reservation_id: reviewed.reservationId, expected_job_id: reviewed.jobId,
      expected_generation: reviewed.generation, level: Number($("#recovery-level").value),
      confirmed: $("#recovery-extracted").checked, car_clear: $("#recovery-clear").checked,
      cargo_removed: $("#recovery-cargo").checked, recovered_by: $("#recovery-by").value.trim(), note: $("#recovery-note").value.trim()};
    try {
      await runAction(`/operations/v1/robots/${encodeURIComponent(robotId)}/recover-from-lift`, body, "Verified lift recovery recorded");
      event.target.reset();
      state.reviewedLift = null;
    } catch (_) { await refreshSnapshot(); } finally { state.pendingActions.delete(actionKey); }
  });
  $("#recovery-robot").addEventListener("change", (event) => { state.reviewedLift = liftReviewContext(event.target.value); });
  $("#recovery-robot").addEventListener("focus", (event) => { if (!state.reviewedLift) state.reviewedLift = liftReviewContext(event.target.value); });
  $$("[data-view]").forEach((button) => button.addEventListener("click", () => {
    window.location.hash = button.dataset.view;
  }));
  window.addEventListener("hashchange", () => switchView(window.location.hash.slice(1)));
  $("#incident-banner").addEventListener("click", (event) => {
    const button = event.target.closest(".review-recovery");
    if (!button) return;
    switchView("dashboard");
    window.history.replaceState(null, "", "#dashboard");
    const card = $$("#robot-grid .robot-card").find((item) => item.dataset.robotId === button.dataset.reviewRobot);
    card?.scrollIntoView({block: "center", behavior: "smooth"});
    card?.focus({preventScroll: true});
  });
  $("#refresh-button").addEventListener("click", () => refreshSnapshot());
  for (const section of ["exception", "completed"]) {
    $(`#${section}-search`).addEventListener("input", (event) => { state.historyUi[section].query = event.target.value.trim().toLowerCase(); state.historyUi[section].page = 0; renderJobs(state.dashboardModel); });
    $(`#${section}-page-size`).addEventListener("change", (event) => { state.historyUi[section].pageSize = Number(event.target.value); state.historyUi[section].page = 0; renderJobs(state.dashboardModel); });
  }
  $("#exception-filter").addEventListener("change", (event) => { state.historyUi.exception.outcome = event.target.value; state.historyUi.exception.page = 0; renderJobs(state.dashboardModel); });
  $("#job-sections").addEventListener("click", (event) => {
    const pageButton = event.target.closest("[data-page]");
    if (pageButton) {
      const [section, direction] = pageButton.dataset.page.split(":");
      state.historyUi[section].page += direction === "next" ? 1 : -1;
      renderJobs(state.dashboardModel);
      return;
    }
    const button = event.target.closest("[data-job-id]");
    if (!button) return;
    const job = state.dashboardModel?.jobsById.get(button.dataset.jobId);
    if (!job) { showToast("Job changed. Refresh the dashboard.", true); return; }
    const action = permittedJobAction(job);
    const actionKey = `job:${job.job_id}`;
    if (state.pendingActions.has(actionKey)) return;
    if (button.classList.contains("job-complete")) {
      if (action?.kind !== "complete" || action.completion !== button.dataset.completion) { showToast("Job action changed. Refresh the dashboard.", true); return; }
      state.pendingActions.add(actionKey);
      button.disabled = true;
      runAction(
        `/operations/v1/jobs/${encodeURIComponent(button.dataset.jobId)}/complete`,
        { completion: button.dataset.completion },
        button.dataset.completion === "cart_unloaded" ? "Cart unload recorded" : "Guest receipt recorded",
      ).catch(() => {}).finally(() => { state.pendingActions.delete(actionKey); if (button.isConnected) button.disabled = false; });
      return;
    }
    if (button.classList.contains("job-loaded")) {
      if (action?.kind !== "loaded") { showToast("Job action changed. Refresh the dashboard.", true); return; }
      state.pendingActions.add(actionKey);
      button.disabled = true;
      runAction(
        `/operations/v1/jobs/${encodeURIComponent(button.dataset.jobId)}/loaded`,
        {},
        "Cart load recorded",
      ).catch(() => {}).finally(() => { state.pendingActions.delete(actionKey); if (button.isConnected) button.disabled = false; });
      return;
    }
    showJobDetail(button.dataset.jobId);
  });
  $("#robot-grid").addEventListener("click", (event) => {
    const button = event.target.closest("[data-job-id]");
    if (button) showJobDetail(button.dataset.jobId);
  });
  $("#handoffs-more").addEventListener("click", () => { state.handoffLimit += 8; renderHandoffs(state.snapshot?.handoffs || []); });
  $$(".workload-rail a, .section-jumps a").forEach((link) => link.addEventListener("click", () => {
    const target = $(link.getAttribute("href"));
    const heading = target?.matches("section") ? $("h2", target) : target;
    setTimeout(() => heading?.focus({preventScroll: true}), 0);
  }));
  $("#chat-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $("#chat-message");
    const message = input.value.trim();
    if (!message || state.busy || !state.agentSetup.status?.chat_available || !state.agentSetup.token) return;
    input.value = "";
    sendChat(message);
  });
  $("#chat-retry").addEventListener("click", () => {
    if (state.unconfirmedChat && !state.busy) sendChat(state.unconfirmedChat.message, state.unconfirmedChat.clientMessageId, true);
  });
  $("#control-robot").addEventListener("change", syncForceFailureButton);
  $("#robot-control-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const robotId = $("#control-robot").value;
    const robotState = $("#control-robot-state").value;
    const reason = $("#control-robot-reason").value.trim();
    if (["stuck", "offline"].includes(robotState) && !reason) {
      showToast("A reason is required for robot faults", true);
      return;
    }
    await runAction(`/operations/v1/robots/${encodeURIComponent(robotId)}/state`, { state: robotState, reason }, `${robotId} set to ${humanize(robotState)}`).catch(() => {});
  });
  $("#force-failure-button").addEventListener("click", async () => {
    const robotId = $("#control-robot").value;
    const reason = $("#control-robot-reason").value.trim();
    if (!reason) { showToast("Enter a failure reason first", true); return; }
    const robot = state.snapshot?.robots.find(item => item.robot_id === robotId);
    if (!robot?.current_job_id) { showToast("Refresh the robot assignment first", true); return; }
    if (!window.confirm(`Force the current job on ${robotId} to fail?`)) return;
    await runAction(`/operations/v1/robots/${encodeURIComponent(robotId)}/fail-current-job`, { reason, expected_job_id: robot.current_job_id, expected_generation: robot.assignment_generation }, `Failure triggered for ${robotId}`).catch(() => {});
  });
  $("#lift-controls").addEventListener("click", async (event) => {
    const row = event.target.closest("[data-lift-id]");
    if (!row || state.busy) return;
    const liftId = row.dataset.liftId;
    if (event.target.closest(".lift-oos")) {
      const seconds = Number($("input", row).value);
      if (!window.confirm(`Take Elevator ${liftId} out of service for ${seconds} seconds?`)) return;
      await runAction(`/operations/v1/lifts/${encodeURIComponent(liftId)}/out-of-service`, { seconds }, `Elevator ${liftId} is out of service`).catch(() => {});
    }
    if (event.target.closest(".lift-restore")) {
      await runAction(`/operations/v1/lifts/${encodeURIComponent(liftId)}/restore`, {}, `Elevator ${liftId} restored`).catch(() => {});
    }
  });
  $$("[data-time-step]").forEach((button) => button.addEventListener("click", () => runAction("/operations/v1/time/advance", { seconds: Number(button.dataset.timeStep) }, `Advanced ${button.dataset.timeStep} seconds`).catch(() => {})));
  $("#time-control-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const seconds = Number($("#custom-time").value);
    runAction("/operations/v1/time/advance", { seconds }, `Advanced ${seconds} seconds`).catch(() => {});
  });
  ["#audit-kind-filter", "#audit-status-filter"].forEach((selector) => $(selector).addEventListener("change", renderAudit));
  $("#audit-search").addEventListener("input", renderAudit);
  $("#audit-body").addEventListener("click", (event) => {
    const button = event.target.closest("[data-audit-id]");
    if (!button) return;
    const record = state.audit.find((item) => item.id === button.dataset.auditId);
    if (record) openDetail(record.kind === "agent_turn" ? "Agent turn" : humanize(record.action), record);
  });
  $("#dialog-close").addEventListener("click", () => $("#detail-dialog").close());
  $("#detail-dialog").addEventListener("click", (event) => {
    if (event.target === $("#detail-dialog")) $("#detail-dialog").close();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && ["chat", "agent-setup"].includes(state.activeView)) refreshAgentConfiguration();
    if (!document.hidden) refreshSnapshot({ quiet: true });
  });
}

async function init() {
  bindEvents();
  switchView(window.location.hash.slice(1) || "dashboard");
  await Promise.all([refreshSnapshot(), refreshAudit(), refreshAgentConfiguration()]);
  const poll = async () => {
    if (!document.hidden) await refreshSnapshot({ quiet: true });
    window.setTimeout(poll, 1800);
  };
  window.setTimeout(poll, 1800);
  window.setInterval(() => {
    if (state.lastSnapshotAt && Date.now() - state.lastSnapshotAt > 8000) setConnection(false);
  }, 1000);
  window.setInterval(() => {
    if (!document.hidden && ["chat", "agent-setup"].includes(state.activeView)) refreshAgentConfiguration();
  }, 5000);
}

init();

document.querySelector('#robot-grid').addEventListener('click', async (event) => {
  const button = event.target.closest('.robot-recover, .open-lift-recovery');
  if (!button) return;
  const robot = state.snapshot?.robots.find(item => item.robot_id === button.dataset.robotId);
  const incident = state.dashboardModel?.incidentByRobot.get(button.dataset.robotId);
  if (!robot || !incident) return;
  const reservation = state.snapshot?.lift_reservations?.find(item => item.robot_id === button.dataset.robotId && item.active);
  if (button.classList.contains('open-lift-recovery') || reservation || robot?.inside_lift || robot?.crossing_uncertain) {
    $("#recovery-robot").value = button.dataset.robotId;
    state.reviewedLift = liftReviewContext(button.dataset.robotId);
    window.location.hash = 'controls';
    $("#recovery-level").focus();
    return;
  }
  if (!incident.canConfirm || robot.workflow?.status === 'active') return;
  const reviewed = {robotId: robot.robot_id, jobId: robot.current_job_id, dispatchJobId: robot.dispatch_current_job_id,
    generation: robot.assignment_generation, recoveryId: robot.recovery?.recovery_id};
  const note = window.prompt('Only after staff removed the goods and checked the robot outside the lift. Enter the recovery note:');
  if (!note?.trim()) return;
  const confirmedBy = window.prompt('Name of the staff member who recovered the goods and checked the robot:');
  if (!confirmedBy?.trim()) return;
  const latest = state.snapshot?.robots.find(item => item.robot_id === reviewed.robotId);
  if (!latest || latest.current_job_id !== reviewed.jobId || latest.dispatch_current_job_id !== reviewed.dispatchJobId ||
      latest.assignment_generation !== reviewed.generation || latest.recovery?.recovery_id !== reviewed.recoveryId) {
    showToast('Robot assignment changed. Review the robot again.', true);
    await refreshSnapshot();
    return;
  }
  const actionKey = `robot:${reviewed.robotId}`;
  if (state.pendingActions.has(actionKey)) return;
  state.pendingActions.add(actionKey);
  button.disabled = true;
  await runAction(`/operations/v1/robots/${encodeURIComponent(button.dataset.robotId)}/recover`, {
    confirmed:true, note, confirmed_by: confirmedBy.trim(),
    recovery_id: reviewed.recoveryId,
    expected_job_id: reviewed.jobId,
    expected_generation: reviewed.generation,
  }, 'Physical recovery recorded').catch(() => refreshSnapshot()).finally(() => { state.pendingActions.delete(actionKey); if (button.isConnected) button.disabled = false; });
});
