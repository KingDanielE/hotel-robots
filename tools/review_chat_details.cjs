// Execute the real chat renderer and request handler with an in-memory DOM seam.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../app/operations/static/app.js'), 'utf8');
const escape = source.slice(source.indexOf('function escapeHtml'), source.indexOf('function humanize'));
const chat = source.slice(source.indexOf('function chatDetails'), source.indexOf('async function runAction'));
let panels = [];
let focused = false;
const feed = {scrollTop: 0, scrollHeight: 100, clientHeight: 100,
  querySelectorAll: () => panels,
  set innerHTML(value) {
    this.html = value;
    panels = [...value.matchAll(/<details class="chat-details" data-turn-id="([^"]*)"( open)?>/g)].map(match => ({
      dataset: {turnId: match[1]}, open: Boolean(match[2]),
      querySelector: () => ({focus: () => { focused = true; }}),
    }));
  },
  get innerHTML() { return this.html; },
};
let request, calls = 0;
const context = vm.createContext({
  state: {chat: [], conversationId: 'test', agentSetup: {status: {chat_available: true}, token: 'fake-test-token'}},
  document: {activeElement: null},
  $: (selector, root) => root ? root.querySelector(selector) : feed,
  $$: (selector, root) => root.querySelectorAll(selector),
  api: () => { calls++; return request(); },
  setBusy: busy => { context.state.busy = busy; },
  refreshSnapshot: async () => {}, refreshAudit: async () => {}, showToast: () => {},
});
vm.runInContext(escape + chat, context);
const message = {role: 'agent', turnId: 'turn-1', text: 'Assigned to Delivery 1.', observedAt: '2026-09-25T12:00:00Z',
  details: [{title: '<script>alert(1)</script>', facts: [{label: 'Item', value: '<img src=x onerror=alert(1)>'}]}]};
context.state.chat.push(message);
context.renderChat();
assert.equal(panels[0].open, false);
assert.match(feed.innerHTML, /View details/);
assert.match(feed.innerHTML, /Status checked at/);
assert.ok(!feed.innerHTML.includes('<script>'));
assert.ok(!feed.innerHTML.includes('<img'));
panels[0].open = true;
feed.scrollHeight = 1000;
feed.clientHeight = 300;
feed.scrollTop = 120;
context.document.activeElement = {closest: () => panels[0]};
context.state.chat.push({role: 'user', text: 'fleet status'});
context.renderChat();
assert.equal(panels[0].open, true);
assert.equal(feed.scrollTop, 120);
assert.equal(focused, true);
assert.equal(calls, 0, 'expanding details must not send requests');
panels[0].open = false;
context.renderChat();
assert.equal(panels[0].open, false);

(async () => {
  let resolve;
  request = () => new Promise(done => { resolve = done; });
  const sending = context.sendChat('send towels');
  assert.match(feed.innerHTML, /Checking your request/);
  resolve({summary: 'Delivery is queued.', reply: 'Long legacy answer', turn_id: 'turn-2',
    status: 'queued', details: [{title: 'Delivery', facts: [{label: 'Room', value: '304'}]}]});
  await sending;
  assert.match(feed.innerHTML, /Delivery is queued/);
  assert.ok(!feed.innerHTML.includes('Long legacy answer'));
  assert.ok(!feed.innerHTML.includes('Checking your request'));
  request = async () => ({reply: 'Legacy reply', turn_id: 'turn-3'});
  await context.sendChat('old API');
  assert.match(feed.innerHTML, /Legacy reply/);
  request = async () => { throw new Error('Connection lost'); };
  await context.sendChat('uncertain outcome');
  assert.match(feed.innerHTML, /Check the job list before submitting again/);
  assert.match(feed.innerHTML, /Connection lost/);
  assert.equal(calls, 3, 'transport failure must not automatically resubmit');
  request = async () => ({});
  await context.sendChat('invalid response');
  assert.equal(context.state.chat.at(-1).status, 'unconfirmed');
  assert.match(feed.innerHTML, /server returned no request outcome/);
  assert.equal(context.state.busy, false);
  console.log('Chat details: rendering, escaping, disclosure state, focus, scroll, pending, compatibility, and errors passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
