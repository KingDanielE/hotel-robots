const { chromium } = require('C:/Users/User/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

async function saveScreenshot(page, file) {
  try { await page.screenshot({path: file, fullPage: true, animations: 'disabled'}); }
  catch (error) {
    if (!/Unable to capture screenshot/.test(String(error))) throw error;
    await page.waitForTimeout(250);
    await page.screenshot({path: file, fullPage: true, animations: 'disabled'});
  }
}

const output = path.join(__dirname, '../docs/dashboard-redesign-qa');
fs.mkdirSync(output, {recursive: true});
const job = (id, state, extra = {}) => ({job_id: id, type: 'chat_delivery', state, priority: 'normal', room: '304',
  created_at: '2026-09-29T10:00:00Z', updated_at: '2026-09-29T11:00:00Z', workflow: null, ...extra});
const robot = (id, name, kind = 'delivery') => ({robot_id: id, name, kind, state: 'idle', dispatch_state: 'available',
  battery_pct: 89, level: 1, point: 'DOCK', nearest_waypoint: 'DOCK', current_job_id: null,
  dispatch_current_job_id: null, assignment_generation: 1, laden: false, inside_lift: false,
  crossing_uncertain: false, in_sync: true, lift_wait: null, recovery: null});
let sequence = 1;
let incident = false;
let chargingStage = null;
const history = Array.from({length: 56}, (_, i) => job(`completed_${String(i).padStart(2, '0')}`, 'done',
  {updated_at: new Date(Date.UTC(2026, 8, 29, 11, i)).toISOString()}));
const makeSnapshot = () => {
  const jobs = [job('current_delivery', 'assigned', {room: '511', item_text: 'Extra towels', assigned_robot_id: 'delivery_1',
    workflow: {status: 'active', phase: 'travelling_to_guest'}}),
    job('queued_urgent', 'queued', {priority: 'urgent', room: '620'}),
    job('cancelled_unassigned', 'failed', {cancelled_at: '2026-09-29T12:00:00Z', failure_reason: 'Guest cancelled'})];
  const robots = [robot('delivery_1', 'Delivery 1'), robot('delivery_2', 'Delivery 2'), robot('logistics_1', 'Logistics 1', 'logistics')];
  robots[0].current_job_id = 'current_delivery'; robots[0].dispatch_current_job_id = 'current_delivery';
  robots[0].dispatch_state = 'busy';
  if (chargingStage) {
    const battery = chargingStage === 'low' || chargingStage === 'recovery' ? 19 : chargingStage === 'ready' ? 20 : 100;
    robots[1] = {...robots[1], battery_pct: battery, active_map_level: 1,
      state: chargingStage === 'full' ? 'idle' : 'charging',
      dispatch_state: chargingStage === 'full' ? 'available' : 'charging',
      charging: {active: chargingStage !== 'full', ready_for_delivery: ['ready', 'full'].includes(chargingStage),
        clock_mode: 'simulation', start_threshold_pct: 20},
      recovery: chargingStage === 'recovery' ? {phase: 'manual_required', failure_reason: 'staff inspection required'} : null};
  }
  if (incident) {
    jobs.push(job('trip_failed', 'with_human', {assigned_robot_id: 'delivery_2', assigned_team: 'housekeeping',
      workflow: {status: 'failed', failure_reason: 'Lift controller refused robot mode'},
      failure_reason: 'Lift controller refused robot mode'}));
    robots[1] = {...robots[1], state: 'stuck', dispatch_state: 'busy', current_job_id: 'trip_failed',
      dispatch_current_job_id: 'trip_failed', fault_reason: 'Lift controller refused robot mode', point: 'ELEV_WAIT', laden: true};
  }
  return {instance_id: 'dashboard-fixture', snapshot_sequence: sequence++, generated_at: new Date().toISOString(),
    simulated_time_s: 830, health: {status: 'ok'}, counts: {robots: 3, open_jobs: incident ? 3 : 2,
      open_handoffs: 0, failures: incident ? 1 : 0}, pms: {enabled: false},
    execution: {time_mode: 'realtime', completion_mode: 'next_task'},
    robots, jobs: [...jobs, ...history], handoffs: [], failures: [], lifts: [], lift_reservations: [], cancellation_recoveries: []};
};

(async () => {
  const browser = await chromium.launch({headless: true});
  const results = [];
  try {
    for (const [width, height] of [[1440,900], [1280,800], [768,1024], [390,844]]) {
      incident = false;
      const page = await browser.newPage({viewport: {width, height}, reducedMotion: 'reduce'});
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.route('**/operations/v1/snapshot', async (route) => route.fulfill({status: 200,
        contentType: 'application/json', body: JSON.stringify(makeSnapshot())}));
      await page.goto('http://127.0.0.1:8450/', {waitUntil: 'networkidle'});
      await page.locator('.robot-card').first().waitFor();
      assert.equal(await page.locator('.robot-card').count(), 3);
      assert.equal(await page.locator('.job-section').count(), 4);
      assert.equal(await page.locator('#completed-jobs-count').innerText(), '56 jobs');
      assert.equal(await page.locator('#completed-jobs-body tr').count(), 10);
      await saveScreenshot(page, path.join(output, `dashboard-${width}x${height}.png`));
      const horizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
      const currentTop = await page.locator('#current-jobs').evaluate((el) => el.getBoundingClientRect().top);
      await page.locator('#completed-search').fill('completed_42');
      assert.equal(await page.locator('#completed-jobs-body tr').count(), 1);
      await page.locator('#completed-search').fill('');
      await page.locator('[data-page="completed:next"]').click();
      assert.match(await page.locator('#completed-page-label').innerText(), /Page 2/);
      if (width === 1440) {
        chargingStage = 'low';
        await page.locator('#refresh-button').click();
        await assert.doesNotReject(() => page.locator('[data-robot-id="delivery_2"]').getByText('Charging', {exact: true}).waitFor());
        assert.match(await page.locator('[data-robot-id="delivery_2"]').innerText(), /Needs 20% to start a delivery/);
        assert.match(await page.locator('[data-robot-id="delivery_2"]').innerText(), /Advance simulation time to charge/);
        await saveScreenshot(page, path.join(output, 'dashboard-charging-1440x900.png'));
        chargingStage = 'ready';
        await page.locator('#refresh-button').click();
        await page.getByText('Ready for delivery work').waitFor();
        chargingStage = 'full';
        await page.locator('#refresh-button').click();
        await page.getByText('Fully charged at dock').waitFor();
        chargingStage = 'recovery';
        await page.locator('#refresh-button').click();
        await page.locator('[data-robot-id="delivery_2"]').getByText('Staff recovery required').waitFor();
        chargingStage = null;
        incident = true;
        await page.locator('#refresh-button').click();
        await page.waitForTimeout(100);
        assert.match(await page.locator('#incident-banner').innerText(), /Delivery 2/);
        assert.match(await page.locator('#current-jobs-body').innerText(), /Robot trip failed/i);
        await saveScreenshot(page, path.join(output, 'dashboard-incident-1440x900.png'));
        let recoveryPosts = 0;
        page.on('dialog', (dialog) => dialog.accept(dialog.message().includes('Name of') ? 'Fixture operator' : 'Inspected robot'));
        await page.route('**/operations/v1/robots/delivery_2/recover', async (route) => {
          recoveryPosts++;
          await new Promise((resolve) => setTimeout(resolve, 120));
          await route.fulfill({status: 200, contentType: 'application/json', body: '{}'});
        });
        await page.locator('.robot-recover').evaluate((button) => { button.click(); button.click(); });
        await page.waitForTimeout(250);
        assert.equal(recoveryPosts, 1, 'double click must send one recovery request');
        for (const view of ['chat', 'audit', 'controls', 'agent-setup']) {
          await page.locator(`[data-view="${view}"]`).click();
          await page.locator(`#view-${view}`).waitFor({state: 'visible'});
        }
      }
      results.push({viewport: `${width}x${height}`, pageErrors: errors, horizontalOverflow, currentTop,
        sections: 4, completedRecords: 56, historySearchAndPaging: 'passed'});
      await page.close();
    }
  } finally { await browser.close(); }
  fs.writeFileSync(path.join(output, 'results.json'), JSON.stringify(results, null, 2));
  console.log(JSON.stringify(results));
  if (results.some((item) => item.pageErrors.length || item.horizontalOverflow)) process.exitCode = 1;
})().catch((error) => { console.error(error); process.exitCode = 1; });
