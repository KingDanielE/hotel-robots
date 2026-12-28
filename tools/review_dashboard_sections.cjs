const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../app/operations/static/app.js'), 'utf8');
const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {innerHTML: '', textContent: '', hidden: false, disabled: false,
    contains: () => false, querySelectorAll: () => []});
  return elements.get(selector);
}
const document = {querySelector: element, querySelectorAll: () => [], activeElement: null};
const context = vm.createContext({document, window: {}, setTimeout, clearTimeout, console});
vm.runInContext(source.slice(0, source.indexOf('async function init()')), context);
vm.runInContext('setMarkup = (selector, html) => { document.querySelector(selector).innerHTML = html; }', context);
const call = (expression) => vm.runInContext(expression, context);
const evaluate = (name, ...args) => { context.__args = args; return call(`${name}(...__args)`); };

const baseRobot = (id, name, kind = 'delivery') => ({robot_id: id, name, kind, state: 'idle', dispatch_state: 'available',
  battery_pct: 90, level: 1, nearest_waypoint: 'DOCK', point: null, current_job_id: null, dispatch_current_job_id: null,
  assignment_generation: 1, laden: false, inside_lift: false, crossing_uncertain: false, in_sync: true, lift_wait: null, recovery: null});
const baseJob = (id, state, extra = {}) => ({job_id: id, type: 'chat_delivery', state, priority: 'normal', room: '304',
  created_at: '2026-09-29T10:00:00Z', updated_at: '2026-09-29T11:00:00Z', workflow: null, ...extra});
const snapshot = (jobs = [], robots = [baseRobot('delivery_1', 'Delivery 1'), baseRobot('delivery_2', 'Delivery 2'),
  baseRobot('logistics_1', 'Logistics 1', 'logistics')], extra = {}) => ({jobs, robots, handoffs: [],
  cancellation_recoveries: [], lift_reservations: [], ...extra});
const build = (snap) => evaluate('buildDashboardModel', snap);
const markup = (selector) => element(selector).innerHTML;

let model = build(snapshot());
assert.equal(model.incidents.length, 0);
context.__model = model;
call('state.dashboardModel = __model');
evaluate('renderChatContext', {...model.snapshot, counts: {open_jobs: 0, open_handoffs: 0, failures: 0}});
assert.match(markup('#chat-context'), /Available robots<\/span><strong>3<\/strong>/);
evaluate('renderJobs', model);
for (const section of ['current', 'queued', 'exception', 'completed']) assert.match(markup(`#${section}-jobs-body`), /No .*jobs/);
evaluate('renderRobots', model);
assert.equal((markup('#robot-grid').match(/>Available</g) || []).length, 3);

const charger = (battery, ready = false) => ({...baseRobot('delivery_1', 'Delivery 1'), battery_pct: battery,
  state: 'charging', dispatch_state: 'charging', charging: {active: true, ready_for_delivery: ready,
    clock_mode: 'simulation', start_threshold_pct: 20}});
model = build(snapshot([], [charger(19)]));
evaluate('renderRobots', model);
assert.equal(model.counts.charging, 1);
assert.equal(model.counts.ready, 0);
assert.match(markup('#robot-grid'), /Charging/);
assert.match(markup('#robot-grid'), /Low battery/);
assert.match(markup('#robot-grid'), /Needs 20% to start a delivery/);
assert.match(markup('#robot-grid'), /Advance simulation time to charge/);
model = build(snapshot([], [charger(20, true)]));
evaluate('renderRobots', model);
assert.equal(model.counts.ready, 1);
assert.match(markup('#robot-grid'), /Ready for delivery work/);
model = build(snapshot([], [{...baseRobot('delivery_1', 'Delivery 1'), battery_pct: 100,
  active_map_level: 1, charging: {active: false, ready_for_delivery: true}}]));
evaluate('renderRobots', model);
assert.match(markup('#robot-grid'), /Fully charged at dock/);
assert.doesNotMatch(markup('#robot-grid'), />Charging</);
model = build(snapshot([], [{...charger(19), fault_reason: 'motor fault', state: 'stuck', dispatch_state: 'stuck'}]));
evaluate('renderRobots', model);
assert.doesNotMatch(markup('#robot-grid'), />Charging</);

const queuedNormal = baseJob('queued_old', 'queued', {created_at: '2026-09-29T08:00:00Z'});
const queuedUrgent = baseJob('queued_urgent', 'queued', {priority: 'urgent'});
const waiter = baseJob('waiter', 'assigned', {assigned_robot_id: 'delivery_1', lift_wait: {lift_id: '1', position: 2, priority: 'normal'}});
const load = baseJob('load', 'assigned', {type: 'logistics_run', workflow: {status: 'active', phase: 'awaiting_load'}});
const cancelled = baseJob('cancelled', 'failed', {cancelled_at: '2026-09-29T11:00:00Z', failure_reason: 'No longer needed'});
const done = baseJob('done', 'done');
const failedTrip = baseJob('trip', 'with_human', {assigned_team: 'housekeeping', assigned_robot_id: 'delivery_2',
  workflow: {status: 'failed', failure_reason: 'Lift fault'}, failure_reason: 'Lift fault'});
const jobs = [queuedNormal, queuedUrgent, waiter, load, cancelled, done, failedTrip];
model = build(snapshot(jobs, [baseRobot('delivery_1', 'Delivery 1'), baseRobot('delivery_2', 'Delivery 2', 'delivery'),
  baseRobot('logistics_1', 'Logistics 1', 'logistics')]));
assert.deepEqual([model.counts.current, model.counts.queued, model.counts.exception, model.counts.completed], [3, 2, 1, 1]);
assert.equal(Object.values(model.counts).slice(0, 4).reduce((a, b) => a + b, 0), jobs.length);
assert.equal(model.groups.queued[0].job_id, 'queued_urgent');
assert.deepEqual(Array.from(model.groups.current.slice(0, 2), (job) => job.job_id), ['trip', 'load']);
evaluate('renderJobs', model);
assert.match(markup('#current-jobs-body'), /Cart loaded/);
assert.match(markup('#current-jobs-body'), /queue position 2/);
assert.doesNotMatch(markup('#queued-jobs-body'), /waiter/);
assert.match(markup('#exception-jobs-body'), /Cancelled/);
assert.match(markup('#exception-jobs-body'), /No robot recovery required/);
assert.match(markup('#current-jobs-body'), /Robot trip failed/);

const heldRobot = {...baseRobot('delivery_2', 'Delivery 2'), current_job_id: 'trip', dispatch_current_job_id: 'trip',
  dispatch_state: 'busy', laden: true};
model = build(snapshot(jobs, [heldRobot]));
assert.equal(model.incidents.length, 1);
evaluate('renderIncidents', model);
evaluate('renderRobots', model);
assert.match(markup('#incident-banner'), /Delivery 2/);
assert.match(markup('#robot-grid'), /Confirm physical recovery/);
assert.match(markup('#robot-grid'), /Lift fault/);
model = build(snapshot(jobs, [{...heldRobot, inside_lift: true}], {lift_reservations: [{robot_id: 'delivery_2', active: true}]}));
assert.equal(model.incidents[0].liftBlocked, true);
evaluate('renderRobots', model);
assert.match(markup('#robot-grid'), /Open lift recovery controls/);
assert.doesNotMatch(markup('#robot-grid'), /Confirm physical recovery/);
model = build(snapshot(jobs, [{...heldRobot, current_job_id: null, dispatch_current_job_id: null,
  dispatch_state: 'available', laden: false}]));
assert.equal(model.incidents.length, 0, 'historical failure must not attach to now idle robot');

const internal = baseJob('recovery_child', 'assigned', {type: 'cancellation_recovery', parent_job_id: 'cancelled'});
const recovering = {...baseRobot('delivery_1', 'Delivery 1'), current_job_id: internal.job_id,
  dispatch_current_job_id: internal.job_id, dispatch_state: 'busy', recovery: {phase: 'returning', recovery_id: 'r1',
    original_job_id: 'cancelled', recovery_job_id: internal.job_id, target_point: 'DOCK'}};
model = build(snapshot([...jobs, internal], [recovering]));
assert.equal(model.incidents.length, 1);
evaluate('renderJobs', model);
assert.match(markup('#exception-jobs-body'), /Returning cancelled robot/);
assert.match(markup('#current-jobs-body'), /Internal robot task/);
assert.match(markup('#current-jobs-body'), /Parent/);
assert.equal(evaluate('permittedJobAction', internal), null);

const lift = {lift_id: '1', reachable: true, status: 'available', current_floor: 0, mode: 'passenger',
  motion: 'idle', door_state: 'open', control_enabled: false, status_flags: [], lift_wait_queue: [
    {job_id: 'urgent', robot_id: 'delivery_1', priority: 'urgent', position: 1},
    {job_id: 'normal', robot_id: 'delivery_2', priority: 'normal', position: 2}]};
evaluate('renderLifts', [lift]);
assert.ok(markup('#lift-grid').indexOf('urgent') < markup('#lift-grid').indexOf('normal'));
assert.match(markup('#lift-grid'), /Urgent · #1/);
evaluate('renderLifts', [{...lift, lift_wait_queue: [
  {job_id: 'normal', robot_id: 'delivery_2', priority: 'urgent', position: 1},
  {job_id: 'urgent', robot_id: 'delivery_1', priority: 'normal', position: 2}]}]);
assert.ok(markup('#lift-grid').indexOf('normal') < markup('#lift-grid').indexOf('urgent'));
assert.match(markup('#lift-grid'), /Normal · #2/);

const closedTrip = {...failedTrip, state: 'done'};
model = build(snapshot([closedTrip], [heldRobot]));
evaluate('renderJobs', model);
assert.equal(model.counts.completed, 1);
assert.match(markup('#completed-jobs-body'), /Closed by staff — robot trip failed/);
assert.equal(model.incidents.length, 1);
const activeRecoveryRobot = {...heldRobot, recovery: {phase: 'stabilizing', recovery_id: 'r2', original_job_id: 'trip'}};
model = build(snapshot([closedTrip], [activeRecoveryRobot]));
assert.equal(model.incidents[0].canConfirm, false);
evaluate('renderRobots', model);
assert.doesNotMatch(markup('#robot-grid'), /Confirm physical recovery/);
const oldFailedJob = {...failedTrip, state: 'failed'};
model = build(snapshot([oldFailedJob], [{...heldRobot, current_job_id: null, dispatch_current_job_id: null,
  dispatch_state: 'available', laden: false}]));
evaluate('renderIncidents', model);
assert.equal(element('#incident-banner').hidden, true);
const unknown = baseJob('unknown', 'unexpected_state', {item_text: '<img src=x onerror=alert(1)>', updated_at: 'invalid'});
model = build(snapshot([unknown]));
evaluate('renderJobs', model);
assert.equal(model.counts.current, 1);
assert.match(markup('#current-jobs-body'), /Unknown status — review/);
assert.match(markup('#current-jobs-body'), /Unknown/);
assert.match(markup('#current-jobs-body'), /&lt;img/);
assert.doesNotMatch(markup('#current-jobs-body'), /<img/);
console.log('Dashboard grouping, queue, recovery, actions, links, and lift rendering passed.');
