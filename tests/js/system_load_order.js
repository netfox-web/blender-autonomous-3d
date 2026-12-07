const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

class Element {
  constructor() { this.children = []; this._text = ''; this.dataset = {}; this.disabled = false; }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  addEventListener(_event, callback) { this.click = callback; }
}
const ids = ['health', 'blender', 'gpu', 'routes', 'coverage', 'nodes', 'sandbox', 'refresh', 'node-dialog', 'node-cancel', 'node-confirm', 'node-reason', 'node-dialog-title', 'node-dialog-summary', 'node-dialog-error', 'node-form-error'];
const elements = Object.fromEntries(ids.map(id => [id, new Element()]));
const pending = [];
const context = {
  document: {
    getElementById: id => elements[id],
    createElement: () => new Element(),
    querySelectorAll: () => [],
  },
  localStorage: { getItem: () => null },
  fetch: path => new Promise((resolve, reject) => pending.push({ path, resolve, reject })),
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), context);
assert.strictEqual(pending.length, 4);
elements.refresh.click();
assert.strictEqual(pending.length, 8);
const reply = (request, body) => request.resolve({ ok: true, json: async () => body });
const tick = () => new Promise(resolve => setImmediate(resolve));
const shown = ['health', 'blender', 'gpu', 'routes', 'coverage', 'nodes', 'sandbox'];
(async () => {
  // The newer load fails; an older successful response must not mask it.
  pending.slice(4).forEach(request => request.reject(new Error('offline')));
  await tick();
  const failed = shown.map(id => elements[id].textContent);
  assert(failed[0].includes('無法載入'));
  assert(failed[1].includes('UNAVAILABLE'));
  assert(failed[2].includes('UNAVAILABLE'));
  assert(failed[3].includes('無法載入'));
  assert(failed[4].includes('無法載入'));
  assert(failed[5].includes('無法載入'));
  assert(failed[6].includes('無法載入'));
  reply(pending[0], { status: 'ok', mock: false });
  reply(pending[1], { realBlender: true, realGPU: true });
  reply(pending[2], { unclaimed: [{ methods: 'GET', path: '/old' }], features: [] });
  reply(pending[3], { labels: {}, nodes: [], scripts: [], sandbox: { backends: [] }, renderQa: { pendingCount: 0, lineageCount: 0 } });
  await tick();
  assert.deepStrictEqual(shown.map(id => elements[id].textContent), failed);
  // A subsequent load still renders normally.
  elements.refresh.click();
  assert.strictEqual(pending.length, 12);
  reply(pending[8], { status: 'ok', mock: false });
  reply(pending[9], { realBlender: true, realGPU: true });
  reply(pending[10], { unclaimed: [{ methods: 'GET', path: '/new' }], features: [] });
  reply(pending[11], { labels: { fleet: 'MOCK', osSandbox: 'PARTIAL', liveCnc: false, clusterControl: 'UNAVAILABLE' }, nodes: [], scripts: [], sandbox: { backends: [] }, renderQa: { pendingCount: 0, lineageCount: 0 } });
  await tick();
  assert(elements.health.textContent.includes('可連線'));
  assert(elements.gpu.textContent.includes('已偵測'));
  assert(elements.routes.textContent.includes('/new'));
  assert(elements.nodes.textContent.includes('UNAVAILABLE'));
  assert(elements.sandbox.textContent.includes('PARTIAL'));
})().catch(error => { console.error(error); process.exitCode = 1; });
