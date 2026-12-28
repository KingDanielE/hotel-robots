// Exercise the real setup controller with a small DOM and fake HTTP seam.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, '../app/operations/static/index.html'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../app/operations/static/app.js'), 'utf8');
assert.doesNotMatch(html, /class="setup-key"|type="password"|Show typed key|Test current connection|Disconnect/);
assert.match(html, /id="setup-provider-select"/);
assert.equal((html.match(/class="setup-model"/g) || []).length, 3);
assert.equal((html.match(/class="setup-custom-model"/g) || []).length, 3);
assert.doesNotMatch(source, /api_key|configuration\/credentials|clearAgentKeyInputs|submitAgentCredential/);

const controller = source.slice(source.indexOf('async function agentConfigurationApi'), source.indexOf('async function sendChat'));
const choices = {openai:['gpt-5.4-mini-2026-03-17','gpt-5.4'],
  gemini:['gemini-3.8-flash','gemini-3.7-flash'], anthropic:['claude-sonnet-5','claude-sonnet-4-6']};
const variables = {openai:'OPENAI_API_KEY',gemini:'GEMINI_API_KEY',anthropic:'ANTHROPIC_API_KEY'};
function element(extra = {}) { return {value:'',textContent:'',hidden:false,disabled:false,dataset:{},
  focus() { this.focused = true; }, ...extra}; }
function form(provider) {
  const children = Object.fromEntries(['.setup-effective','.setup-verification','.setup-model',
    '.setup-custom-model','.setup-custom-model-wrap','.setup-save','.setup-status','.setup-error']
    .map(name => [name,element()]));
  return {dataset:{provider},children,querySelector:selector => children[selector]};
}
const forms = ['openai','gemini','anthropic'].map(form);
const globals = Object.fromEntries(['#agent-setup-summary','#agent-chat-status','#agent-context-notice',
  '#chat-form button','#setup-provider-select'].map(name => [name,element()]));
function status(revision=0, active='openai', configured=['openai'], instance='server-a') {
  return {instance_id:instance,revision,status_sequence:revision+1,csrf_token:'test-token',
    mode:'live',managed:true,active_provider:active,chat_available:configured.includes(active),
    context_generation:revision,providers:Object.fromEntries(forms.map(f => [f.dataset.provider,{
      configured:configured.includes(f.dataset.provider),environment_variable:variables[f.dataset.provider],
      model:choices[f.dataset.provider][0],model_options:choices[f.dataset.provider],verification:'unchecked'
    }]))};
}
const requests = [];
let nextFetch = () => {throw Error('unexpected fetch');};
const context = vm.createContext({
  state:{agentSetup:{status:null,token:null,requestSequence:0,mutationGeneration:0,
    pending:new Set(),dirtyModels:new Set(),statusError:false},busy:false},
  $:(selector,root) => root ? root.querySelector(selector) : selector.startsWith('.setup-provider[')
    ? forms.find(f => f.dataset.provider === selector.match(/data-provider="([^"]+)/)[1]) : globals[selector],
  $$:selector => selector === '.setup-provider' ? forms : [],
  escapeHtml:value => String(value).replaceAll('&','&amp;').replaceAll('"','&quot;').replaceAll('<','&lt;').replaceAll('>','&gt;'),
  fetch:(url,options) => {requests.push({url,options}); return nextFetch(url,options);},
  AbortController,setTimeout,clearTimeout,Date,console,
});
vm.runInContext(controller,context);
const response = body => ({ok:true,json:async()=>body});
const tick = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  context.acceptAgentStatus(status());
  assert.equal(globals['#setup-provider-select'].value,'openai');
  assert.match(forms[0].children['.setup-effective'].textContent,/Configured via OPENAI_API_KEY/);
  assert.match(forms[1].children['.setup-effective'].textContent,/GEMINI_API_KEY is not configured/);
  for (const f of forms) {
    const select = f.children['.setup-model'];
    assert.deepEqual([...select.innerHTML.matchAll(/<option value="([^"]+)">/g)].map(m => m[1]),
      [...choices[f.dataset.provider],'__custom__']);
    assert.equal(select.value,choices[f.dataset.provider][0]);
    assert.equal(f.children['.setup-custom-model-wrap'].hidden,true);
  }
  const openai = forms[0];
  openai.children['.setup-model'].value = '__custom__';
  openai.children['.setup-custom-model'].value = '   ';
  await context.submitAgentModel(openai);
  assert.match(openai.children['.setup-error'].textContent,/Enter a model ID/);
  assert.equal(requests.length,0);
  openai.children['.setup-custom-model'].value = '  my-model-v2  ';
  const customStatus = status(1);
  customStatus.providers.openai.model = 'my-model-v2';
  nextFetch = url => Promise.resolve(response(url.endsWith('/model')
    ? {configuration:customStatus} : customStatus));
  await context.submitAgentModel(openai);
  const posted = requests.find(r => r.url.endsWith('/model'));
  assert.deepEqual(JSON.parse(posted.options.body),
    {provider:'openai',expected_revision:0,model:'my-model-v2'});
  assert.equal(openai.children['.setup-model'].value,'__custom__');
  assert.equal(openai.children['.setup-custom-model'].value,'my-model-v2');
  context.acceptAgentStatus(status(2));
  assert.equal(openai.children['.setup-model'].value,choices.openai[0]);
  const geminiStatus = status(3,'gemini',['openai']);
  nextFetch = url => Promise.resolve(response(url.endsWith('/active')
    ? {configuration:geminiStatus} : geminiStatus));
  context.selectSetupProvider('gemini');
  await tick();
  assert.equal(context.state.agentSetup.status.active_provider,'gemini');
  assert.equal(context.getSelectedModelId(forms[1]),choices.gemini[0]);
  assert.equal(globals['#chat-form button'].disabled,true);
  assert.match(globals['#agent-chat-status'].textContent,/GEMINI_API_KEY/);
  const activePost = requests.find(r => r.url.endsWith('/active'));
  assert.deepEqual(JSON.parse(activePost.options.body),{provider:'gemini',expected_revision:2});
  assert.equal(JSON.stringify(requests).includes('api_key'),false);
  context.acceptAgentStatus(status(0,'openai',[],'server-b'));
  assert.equal(context.state.agentSetup.token,'test-token');
  assert.equal(globals['#chat-form button'].disabled,true);
  console.log('Agent setup: environment-only status, provider switching, custom model, and secret-free requests passed.');
})().catch(error => {console.error(error);process.exitCode=1;});
