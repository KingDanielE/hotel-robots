// Unit-level execution of the actual UI refresh function; no browser or external I/O.
const fs = require('fs');
const assert = require('node:assert/strict');
const vm = require('vm');
const path = require('path');
const source = fs.readFileSync(path.join(__dirname, '../app/operations/static/app.js'), 'utf8');
const refresh = source.match(/async function refreshSnapshot[\s\S]*?(?=\nfunction setConnection)/)[0];
const pending = [];
const rendered = [];
const context = vm.createContext({
  state: {busy: true, snapshot: null},
  api: () => new Promise((resolve, reject) => pending.push({resolve, reject})),
  renderSnapshot: () => rendered.push(context.state.snapshot.lifts[0].status),
  setConnection: () => {}, showToast: () => {},
});
vm.runInContext(refresh, context);
(async () => {
  const first = context.refreshSnapshot({quiet: true});
  assert.equal(pending.length, 1, 'chat busy must not block reads');
  const overlap = context.refreshSnapshot({quiet: true});
  assert.equal(pending.length, 1, 'slow polls must not overlap');
  pending[0].resolve({snapshot_sequence:1, lifts:[{status:'available'}]});
  await Promise.all([first, overlap]);
  assert.deepEqual(rendered, ['available']);
  const stale = context.refreshSnapshot({quiet: true});
  context.state.snapshotRequest = 1;
  pending[1].resolve({snapshot_sequence:2, lifts:[{status:'available'}]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pending.length, 3, 'pre-mutation response must trigger a fresh read');
  pending[2].resolve({snapshot_sequence:3, lifts:[{status:'out_of_service'}]});
  await stale;
  assert.deepEqual(rendered, ['available', 'out_of_service']);
  const failed = context.refreshSnapshot({quiet:true});
  pending[3].reject(new Error('request timeout'));
  await failed;
  assert.equal(context.state.snapshotFlight, null);
  const retry = context.refreshSnapshot({quiet:true});
  pending[4].resolve({snapshot_sequence:4,lifts:[{status:'out_of_service'}]});
  await retry;
  const restarted = context.refreshSnapshot({quiet:true});
  pending[5].resolve({instance_id:'new-server',snapshot_sequence:1,lifts:[{status:'out_of_service'}]});
  await restarted;
  assert.equal(context.state.snapshot.instance_id, 'new-server');
  console.log(JSON.stringify({rendered, final:context.state.snapshot.lifts[0].status,
    passed:context.state.snapshot.lifts[0].status === 'out_of_service'}));
})().catch(error => { console.error(error); process.exitCode = 2; });
