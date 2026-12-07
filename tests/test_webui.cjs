const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

function element() {
  return { textContent: '', value: '', dataset: {}, children: [],
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    setAttribute() {}, addEventListener() {},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; } };
}
const nodes = new Map();
const context = vm.createContext({ console, Map, Set,
  document: { getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  }, createElement: element, createElementNS: element, querySelectorAll: () => [],
  body: element(), addEventListener() {} },
  window: { AstrBotPluginPage: {}, matchMedia: () => ({ matches: false }),
    setTimeout() {}, clearTimeout() {} },
});
let source = readFileSync(require.resolve('../pages/inspector/app.js'), 'utf8');
source = source.slice(0, source.indexOf('elements.captureToggle.addEventListener'));
vm.runInContext(source, context);
context.assert = assert;
vm.runInContext(`(async () => {
  const toolCall = {call_id: 4, scope: 'Runner / 工具 search'};
  const request = (source, input, fields = {}) => ({event_type: 'provider.request',
    payload: {source, ...fields, request: {stats: {input_chars: input},
      media: {image_bytes: 8, audio_bytes: 1, video_bytes: 2, total_bytes: 11, unknown_refs: 0}}}});
  const mainHook = {event_type: 'llm.request', payload: {request: {stats: {input_chars: 100}}}};
  selectedRun = {events: [mainHook, request('main_provider_call', 80), request('main_provider_call', 9),
    request('experimental_provider_probe', 555, toolCall)]};
  renderCharacterStats();
  const cell = label => elements.charStats.children.find(c => c.children[0].textContent === label);
  assert.equal(cell('最终请求字符').children[1].textContent, '9');
  assert.equal(cell('媒体').children[1].textContent, '11');
  assert.ok(cell('媒体').title.includes('图片: 8 字节'));
  selectedRun.events = [mainHook];
  renderCharacterStats();
  assert.equal(cell('最终请求字符').children[1].textContent, '-');
  selectedRun.events = [request('experimental_provider_probe', 90, {runner_call: true, scope: 'Runner'}),
    request('experimental_provider_probe', 44, toolCall)];
  renderCharacterStats();
  assert.equal(cell('最终请求字符').children[1].textContent, '90');
  selectedRun = null;
  for (const type of ['provider.request', 'provider.response', 'provider.error', 'provider.cancelled']) {
    assert.ok(eventSummary({event_type: type, payload: toolCall}).startsWith('#4 · Runner / 工具 search'));
  }
  const summary = {run_id: 'a', model: 'primary', actual_model: 'backup',
    status: 'completed', started_at: 1, finished_at: 2, event_count: 1};
  const event = {sequence: 1, timestamp: 1, event_type: 'llm.request',
    payload_loaded: false, payload: {request: {stats: {input_chars: 100}}}};
  let calls = 0;
  bridge.apiGet = async (path, params) => {
    calls++;
    if (params?.event_sequence) return {...event, payload_loaded: true,
      payload: {request: {contexts: ['original context'], prompt: 'original prompt'}}};
    return {...summary, run_id: path.split('/')[1], events: [{...event}]};
  };
  runs = [summary, {...summary, run_id: 'b'}];
  await handleRunClick('a');
  assert.equal(expandedRunId, 'a');
  assert.equal(elements.detailStatus.textContent, '已完成');
  assert.equal(elements.detailActualModel.textContent, '⤷ backup');
  assert.equal(calls, 1);
  await selectEvent(selectedRun.events[0], null);
  assert.match(elements.payloadView.textContent, /original context/);
  assert.equal(calls, 2);
  // Reuse the original button's summary reference after loading its payload.
  await selectEvent(event, null);
  assert.equal(calls, 2);
  assert.match(elements.payloadView.textContent, /original context/);
  await loadRun('a');
  assert.match(elements.payloadView.textContent, /original context/);
  assert.equal(calls, 3);
  const loading = handleRunClick('b');
  assert.equal(selectedEvent, null);
  assert.equal(elements.payloadView.textContent, '{}');
  await loading;
  assert.equal(selectedEvent, null);
  exportSelection = new Set([0]);
  await loadExportPayloads();
  assert.match(buildTraceExport(), /original context/);
  await handleRunClick('a');
  const beforeReload = calls;
  await selectEvent(selectedRun.events[0], null);
  assert.equal(calls, beforeReload + 1);
  await selectEvent(event, null);
  assert.equal(calls, beforeReload + 1);
})()`, context).then(() => console.log('WebUI interaction tests passed'))
  .catch(error => { console.error(error); process.exitCode = 1; });
