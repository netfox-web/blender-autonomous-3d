const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[2], 'utf8');

class Element {
  constructor() {
    this.children = [];
    this._text = '';
    this.dataset = {};
    this.disabled = false;
    this.className = '';
    this.value = '';
    this.open = false;
    this.returnValue = '';
    this.listeners = {};
  }
  set textContent(value) {
    this._text = value == null ? '' : String(value);
    this.children = [];
  }
  get textContent() {
    return this._text + this.children.map(child => child.textContent).join('');
  }
  append(...children) {
    this.children.push(...children);
  }
  addEventListener(event, callback) {
    this.listeners[event] = callback;
  }
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
  }
}

function actions(root) {
  const found = [];
  const walk = (node) => {
    if (!node) return;
    if (node.className && String(node.className).split(/\s+/).includes('node-action')) found.push(node);
    (node.children || []).forEach(walk);
  };
  walk(root);
  return found;
}

const tick = () => new Promise(resolve => setImmediate(resolve));

async function flush() {
  for (let i = 0; i < 8; i += 1) await tick();
}

function governance(status) {
  return {
    labels: { fleet: 'MOCK', osSandbox: 'PARTIAL', liveCnc: false, clusterControl: 'UNAVAILABLE' },
    nodes: [{ targetKey: '5080-1', name: 'GPU', status, truth: 'MOCK', capabilities: ['BLENDER_PREVIEW'] }],
    scripts: [{ name: 'blender_job.py', sha256: 'abc', signatureStatus: 'UNVERIFIED', status: 'PRODUCTION', resourceLimits: {}, networkRestrictions: [], filesystemRestrictions: [] }],
    sandbox: { backends: [] },
    renderQa: { pendingCount: 0, lineageCount: 0 },
  };
}

async function replyLoads(pending, status) {
  const batch = pending.filter(request => !request.settled && !(request.init && request.init.method === 'POST'));
  for (const request of batch) {
    request.settled = true;
    const path = String(request.path);
    let body = {};
    if (path.includes('/health')) body = { status: 'ok', mock: true };
    else if (path.includes('/api/probe')) body = { realBlender: true, realGPU: false };
    else if (path.includes('/api/admin/features')) body = { unclaimed: [], features: [] };
    else if (path.includes('/governance')) body = governance(status);
    request.resolve({ ok: true, json: async () => body });
  }
  await flush();
}

async function exercise(crypto, mathRandom) {
  const ids = ['health', 'blender', 'gpu', 'routes', 'coverage', 'nodes', 'sandbox', 'refresh', 'node-dialog', 'node-cancel', 'node-confirm', 'node-reason', 'node-dialog-title', 'node-dialog-summary', 'node-dialog-error', 'node-form-error'];
  const elements = Object.fromEntries(ids.map(id => [id, new Element()]));
  const pending = [];
  const math = Object.create(Math);
  math.random = mathRandom;
  const context = {
    document: {
      getElementById: id => elements[id],
      createElement: () => new Element(),
      querySelectorAll: () => [],
    },
    localStorage: { getItem: () => null },
    fetch: (path, init) => new Promise((resolve, reject) => pending.push({ path, init: init || {}, resolve, reject })),
    crypto,
    window: { crypto },
    Math: math,
    Uint8Array,
    Array,
    Object,
    String,
    JSON,
    Promise,
    encodeURIComponent,
  };
  vm.runInNewContext(source, context);
  assert.strictEqual(pending.length, 4);
  await replyLoads(pending, 'online');
  elements['node-reason'].value = 'hold';

  const clickAction = (action) => {
    const button = actions(elements.nodes).find(node => node.dataset.action === action && node.dataset.target === '5080-1');
    assert(button, `missing ${action} button`);
    button.listeners.click();
    assert.strictEqual(elements['node-dialog'].open, true);
  };
  const confirm = () => {
    elements['node-confirm'].listeners.click();
  };
  const postedKey = () => {
    const post = pending.filter(request => request.init && request.init.method === 'POST').at(-1);
    assert(post, 'missing control POST');
    return JSON.parse(post.init.body).idempotencyKey;
  };

  clickAction('drain');
  confirm();
  await flush();
  const drain1 = postedKey();
  const failed = pending.filter(request => request.init && request.init.method === 'POST').at(-1);
  failed.reject(new Error('offline'));
  await flush();
  assert(elements['node-dialog-error'].textContent.includes('連線失敗'));
  assert.strictEqual(elements['node-dialog'].open, true);
  confirm();
  await flush();
  const drainRetry = postedKey();
  const retry = pending.filter(request => request.init && request.init.method === 'POST').at(-1);
  retry.resolve({ ok: true, json: async () => ({ killed: false, liveCnc: false, status: 'draining' }) });
  await flush();
  await replyLoads(pending, 'online');

  clickAction('resume');
  confirm();
  await flush();
  const resume = postedKey();
  pending.filter(request => request.init && request.init.method === 'POST').at(-1)
    .resolve({ ok: true, json: async () => ({ killed: false, liveCnc: false, status: 'online' }) });
  await flush();
  await replyLoads(pending, 'online');

  clickAction('drain');
  confirm();
  await flush();
  const drain2 = postedKey();
  assert(elements.sandbox.textContent.includes('僅有簽章欄位／未驗證'));
  assert(!elements.sandbox.textContent.includes('SIGNED'));
  return { drain1, drainRetry, resume, drain2 };
}

(async () => {
  const constantBytes = {
    getRandomValues(bytes) {
      bytes.fill(7);
      return bytes;
    },
  };
  const withBytes = await exercise(constantBytes, () => 0.25);
  assert.strictEqual(withBytes.drain1, withBytes.drainRetry);
  assert.notStrictEqual(withBytes.drain1, withBytes.resume);
  assert.notStrictEqual(withBytes.drain1, withBytes.drain2);
  assert.notStrictEqual(withBytes.resume, withBytes.drain2);
  assert.notStrictEqual(withBytes.drain1, 'local-drain-5080-1');
  assert.notStrictEqual(withBytes.drain2, 'local-drain-5080-1');

  const withoutCrypto = await exercise({}, () => 0.25);
  assert.strictEqual(withoutCrypto.drain1, withoutCrypto.drainRetry);
  assert.notStrictEqual(withoutCrypto.drain1, withoutCrypto.drain2);
  assert.notStrictEqual(withoutCrypto.drain1, withoutCrypto.resume);
  assert.notStrictEqual(withoutCrypto.drain1, 'local-drain-5080-1');
  // Same Math.random still yields different keys because each confirmation advances a counter.
  assert.notStrictEqual(withoutCrypto.drain1, withBytes.drain1);
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
