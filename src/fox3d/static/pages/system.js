(() => {
  const el = id => document.getElementById(id);
  const line = (parent, label, value, warning = false) => {
    const p = document.createElement('p');
    const name = document.createElement('span');
    name.className = 'label';
    name.textContent = `${label}：`;
    const content = document.createElement('span');
    content.textContent = value;
    if (warning) content.className = 'warning';
    p.append(name, content);
    parent.append(p);
  };
  const value = v => v === null || v === undefined || v === '' ? 'UNAVAILABLE（無資料）' : String(v);
  const flag = (v, mock) => mock === null ? 'UNAVAILABLE（模式未知）' : mock ? 'MOCK（模擬）' : v === true ? '已偵測' : 'UNAVAILABLE（不可用）';
  const list = (parent, items, render, empty) => {
    if (!Array.isArray(items) || !items.length) { line(parent, '清單', empty); return; }
    const ul = document.createElement('ul');
    items.forEach(item => { const li = document.createElement('li'); li.textContent = render(item); ul.append(li); });
    parent.append(ul);
  };
  const honest = text => ['MOCK', 'PARTIAL', 'UNAVAILABLE', 'draining', 'offline', 'disabled', 'BLOCKED', 'UNSIGNED', 'UNVERIFIED'].includes(text);
  let controlSeq = 0;
  const webCrypto = () => {
    try {
      if (typeof crypto !== 'undefined' && crypto) return crypto;
    } catch (_) { /* no crypto binding */ }
    try {
      if (window.crypto) return window.crypto;
    } catch (_) { /* no window */ }
    return null;
  };
  // A new confirmation gets a new key. The snapshot keeps that key for retries of the same dialog.
  const newControlKey = () => {
    const subtle = webCrypto();
    try {
      if (subtle && typeof subtle.randomUUID === 'function') {
        const id = subtle.randomUUID();
        if (typeof id === 'string' && id) return id;
      }
    } catch (_) { /* insecure context or disabled */ }
    controlSeq += 1;
    let entropy = '';
    try {
      if (subtle && typeof subtle.getRandomValues === 'function') {
        const bytes = new Uint8Array(16);
        subtle.getRandomValues(bytes);
        entropy = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
      }
    } catch (_) { /* fall through */ }
    if (!entropy) {
      entropy = Math.random().toString(16).slice(2) + Math.random().toString(16).slice(2);
    }
    return `local-${controlSeq.toString(16)}-${entropy}`;
  };
  const signatureText = (status) => {
    if (status === 'VERIFIED') return 'VERIFIED（已驗證）';
    if (status === 'UNSIGNED') return 'UNSIGNED（未簽章）';
    return '僅有簽章欄位／未驗證';
  };
  // The shipped session is the local administrator. A tenant saved by another page must not be sent.
  const currentTenant = () => 'sonaqueen-home';
  const setLocked = locked => {
    document.querySelectorAll('#node-reason, #refresh, .node-action').forEach(node => { node.disabled = locked; });
  };
  let snapshot = null;
  let inflight = false;
  const dialog = el('node-dialog');
  const finishDialog = (message) => {
    inflight = false;
    el('node-confirm').disabled = false;
    el('node-cancel').disabled = false;
    if (message) el('node-dialog-error').textContent = message;
  };
  const closeDialog = () => {
    snapshot = null;
    dialog.returnValue = '';
    if (dialog.open) dialog.close();
    setLocked(false);
    el('node-dialog-error').textContent = '';
    finishDialog('');
  };
  const openControl = (node, action) => {
    if (inflight || snapshot || dialog.open) return;
    const reason = el('node-reason').value.trim();
    if (!reason) { el('node-form-error').textContent = '請填寫原因'; return; }
    el('node-form-error').textContent = '';
    const idempotencyKey = newControlKey();
    snapshot = { targetKey: node.targetKey, action, reason, name: node.name || node.targetKey, idempotencyKey };
    el('node-dialog-title').textContent = '確認節點控制';
    el('node-dialog-summary').textContent = `節點 ${snapshot.name}（${snapshot.targetKey}）動作 ${snapshot.action}，原因：${snapshot.reason}`;
    el('node-dialog-error').textContent = '';
    setLocked(true);
    if (typeof dialog.showModal !== 'function') {
      snapshot = null;
      setLocked(false);
      el('node-form-error').textContent = '此瀏覽器無法開啟確認視窗';
      return;
    }
    dialog.returnValue = '';
    dialog.showModal();
  };
  async function submitControl() {
    if (!snapshot || inflight) return;
    const current = snapshot;
    inflight = true;
    el('node-confirm').disabled = true;
    el('node-cancel').disabled = true;
    el('node-dialog-error').textContent = '';
    let response;
    try {
      response = await fetch(`/api/pages/system/nodes/${encodeURIComponent(current.targetKey)}/control`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-Tenant-Id': currentTenant(), 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action: current.action,
          reason: current.reason,
          confirm: true,
          idempotencyKey: current.idempotencyKey,
        }),
      });
    } catch (_) {
      finishDialog('網路錯誤，連線失敗');
      return;
    }
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok) {
      const detail = data && typeof data.detail === 'string' ? data.detail : `操作失敗（HTTP ${response.status}）`;
      finishDialog(detail);
      return;
    }
    if (!data || data.killed !== false || data.liveCnc !== false) {
      finishDialog('控制結果不可信，沒有當成成功。');
      return;
    }
    closeDialog();
    await load();
  }
  el('node-cancel').addEventListener('click', () => { if (!inflight) closeDialog(); });
  el('node-confirm').addEventListener('click', () => { submitControl(); });
  dialog.addEventListener('cancel', event => {
    if (inflight) { event.preventDefault(); return; }
    snapshot = null;
    dialog.returnValue = '';
    setLocked(false);
  });
  function renderCoverage(data) {
    const parent = el('coverage');
    parent.textContent = '';
    const features = Array.isArray(data.features) ? data.features : [];
    const live = features.filter(feature => feature.kind !== 'blocked');
    line(parent, '非待資料功能', String(live.length));
    const missing = live.filter(feature => !Array.isArray(feature.routes) || !feature.routes.length);
    line(parent, '沒有路由的功能', missing.length ? missing.map(feature => feature.title || feature.id).join('、') : '0', missing.length > 0);
    const ul = document.createElement('ul');
    live.forEach(feature => {
      const li = document.createElement('li');
      li.className = 'coverage-live';
      const count = Array.isArray(feature.routes) ? feature.routes.length : 0;
      li.textContent = `${feature.title || feature.id}：${count} 條路由`;
      ul.append(li);
    });
    parent.append(ul);
    const unclaimed = Array.isArray(data.unclaimed) ? data.unclaimed : [];
    line(parent, '未認領路由', unclaimed.length ? String(unclaimed.length) : '0', unclaimed.length > 0);
  }
  function renderNodes(gov) {
    const parent = el('nodes');
    parent.textContent = '';
    const labels = gov.labels || {};
    line(parent, '機群真相', value(labels.fleet), honest(labels.fleet) || labels.fleet !== 'MOCK' && labels.fleet !== 'PARTIAL');
    line(parent, '機群控制', value(labels.clusterControl), true);
    if (labels.note) line(parent, '說明', labels.note, true);
    const nodes = Array.isArray(gov.nodes) ? gov.nodes : [];
    if (!nodes.length) { line(parent, '節點', 'UNAVAILABLE（沒有已登記節點）', true); return; }
    nodes.forEach(node => {
      const card = document.createElement('article');
      card.className = 'node-row';
      const title = document.createElement('h3');
      title.textContent = value(node.name);
      card.append(title);
      line(card, '代號', value(node.targetKey));
      line(card, '狀態', value(node.status), node.status === 'draining' || node.status === 'offline' || node.status === 'degraded' || node.status === 'disabled');
      line(card, '真相', value(node.truth), true);
      const caps = Array.isArray(node.capabilities) ? node.capabilities : [];
      line(card, '能力', caps.length ? caps.join(', ') : 'UNAVAILABLE（無能力資料）', !caps.length);
      const actions = document.createElement('div');
      actions.className = 'node-actions';
      [['drain', '排空'], ['resume', '恢復'], ['disable', '停用']].forEach(([action, label]) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'node-action';
        button.textContent = label;
        button.dataset.action = action;
        button.dataset.target = node.targetKey || '';
        button.addEventListener('click', () => openControl(node, action));
        actions.append(button);
      });
      card.append(actions);
      parent.append(card);
    });
  }
  function renderSandbox(gov) {
    const parent = el('sandbox');
    parent.textContent = '';
    const labels = gov.labels || {};
    line(parent, 'OS 沙箱', value(labels.osSandbox), labels.osSandbox !== 'PARTIAL');
    line(parent, 'liveCnc', labels.liveCnc === false ? 'false' : 'UNAVAILABLE（不可標成正式連線）', labels.liveCnc !== false);
    line(parent, '機群控制', value(labels.clusterControl), true);
    if (labels.note) line(parent, '說明', labels.note, true);
    const scripts = Array.isArray(gov.scripts) ? gov.scripts : [];
    if (!scripts.length) line(parent, '腳本', 'UNAVAILABLE（沒有已登記腳本）', true);
    scripts.forEach(script => {
      const card = document.createElement('article');
      card.className = 'script-card';
      line(card, '名稱', value(script.name));
      line(card, '雜湊', value(script.sha256));
      line(card, '簽章', signatureText(script.signatureStatus), script.signatureStatus !== 'VERIFIED');
      line(card, '狀態', value(script.status), script.status !== 'PRODUCTION');
      const limits = script.resourceLimits || {};
      line(card, '資源限制', `cpuSeconds=${value(limits.cpuSeconds)} memoryMb=${value(limits.memoryMb)}`);
      const network = Array.isArray(script.networkRestrictions) ? script.networkRestrictions : [];
      line(card, '網路限制', network.length ? network.join(', ') : 'UNAVAILABLE（無網路限制資料）', !network.length);
      const files = Array.isArray(script.filesystemRestrictions) ? script.filesystemRestrictions : [];
      line(card, '檔案限制', files.length ? files.join(', ') : 'UNAVAILABLE（無檔案限制資料）', !files.length);
      parent.append(card);
    });
    const sandbox = gov.sandbox || {};
    const backends = Array.isArray(sandbox.backends) ? sandbox.backends : [];
    if (!backends.length) line(parent, '沙箱後端', 'UNAVAILABLE（沒有後端）', true);
    backends.forEach(backend => {
      const status = value(backend.status);
      line(parent, value(backend.name), `${status} / osJail=${backend.osJail === true ? 'true' : 'false'}`, status !== 'PARTIAL' || backend.osJail === true);
    });
    const qa = gov.renderQa || {};
    line(parent, '算圖 QA 待審', Number.isInteger(qa.pendingCount) ? String(qa.pendingCount) : 'UNAVAILABLE（無資料）');
    line(parent, '血統筆數', Number.isInteger(qa.lineageCount) ? String(qa.lineageCount) : 'UNAVAILABLE（無資料）');
  }
  let latestLoad = 0;
  async function load() {
    const generation = ++latestLoad;
    ['health', 'blender', 'gpu', 'routes', 'coverage', 'nodes', 'sandbox'].forEach(id => { el(id).textContent = '載入中…'; });
    const tenant = currentTenant();
    const get = async path => {
      const response = await fetch(path, { credentials: 'same-origin', headers: { 'X-Tenant-Id': tenant } });
      if (!response.ok) throw new Error('request failed');
      return response.json();
    };
    const [health, probe, routes, governance] = await Promise.allSettled([
      get('/health'), get('/api/probe'), get('/api/admin/features'), get('/api/pages/system/governance'),
    ]);
    if (generation !== latestLoad) return;
    if (health.status === 'fulfilled') {
      const h = health.value; el('health').textContent = '';
      line(el('health'), '服務', h.status === 'ok' ? '可連線（ok）' : value(h.status), h.status !== 'ok');
      line(el('health'), '執行模式', h.mock === true ? 'MOCK（模擬）' : h.mock === false ? '非模擬模式' : 'UNAVAILABLE（無資料）', h.mock !== false);
    } else { el('health').textContent = '無法載入服務健康狀態。'; }
    if (probe.status === 'fulfilled' && probe.value && Object.keys(probe.value).length) {
      const p = probe.value;
      // An unknown execution mode cannot establish that a detection is real.
      const mock = health.status === 'fulfilled' && typeof health.value.mock === 'boolean' ? health.value.mock : null;
      el('blender').textContent = ''; el('gpu').textContent = '';
      line(el('blender'), 'Blender', flag(p.realBlender, mock), mock !== false || p.realBlender !== true);
      line(el('blender'), '版本', value(p.blenderVersion));
      line(el('blender'), 'Cycles', flag(p.realCycles, mock), mock !== false || p.realCycles !== true);
      line(el('blender'), 'OptiX', flag(p.realOptix, mock), mock !== false || p.realOptix !== true);
      line(el('blender'), '運算裝置', '');
      list(el('blender'), p.cyclesDevices, d => typeof d === 'object' && d !== null ? JSON.stringify(d) : String(d), '未提供運算裝置');
      line(el('gpu'), 'GPU', flag(p.realGPU, mock), mock !== false || p.realGPU !== true);
      line(el('gpu'), '名稱', value(p.gpuName));
      line(el('gpu'), '驅動程式', value(p.driver));
      line(el('gpu'), '偵測來源', value(p.discoverySource));
      line(el('gpu'), 'GPU 清單', '');
      list(el('gpu'), p.gpus, d => typeof d === 'object' && d !== null ? JSON.stringify(d) : String(d), '未提供 GPU');
      line(el('gpu'), '阻擋原因', '');
      list(el('gpu'), p.blocked, String, '無阻擋原因');
    } else { el('blender').textContent = 'UNAVAILABLE（無法取得主機偵測資料）'; el('gpu').textContent = 'UNAVAILABLE（無法取得主機偵測資料）'; }
    if (routes.status === 'fulfilled' && Array.isArray(routes.value.unclaimed)) {
      el('routes').textContent = '';
      list(el('routes'), routes.value.unclaimed, r => `${r.methods || ''} ${r.path || ''}`, '目前沒有未認領路由');
      renderCoverage(routes.value);
    } else { el('routes').textContent = '無法載入未認領路由。'; el('coverage').textContent = '無法載入功能路由覆蓋。'; }
    if (governance.status === 'fulfilled') {
      renderNodes(governance.value);
      renderSandbox(governance.value);
      if (snapshot) setLocked(true);
    } else {
      el('nodes').textContent = '無法載入算力節點。';
      el('sandbox').textContent = '無法載入沙箱邊界。';
    }
  }
  el('refresh').addEventListener('click', () => { if (!inflight && !snapshot) load(); });
  load();
})();
