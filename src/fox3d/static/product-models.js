'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const base = '/api/product-models';
  const DEFAULT_TENANT = 'sonaqueen-home';
  const TENANT_KEY = 'fox3d.tenant';
  let activeTenant = DEFAULT_TENANT;
  try {
    const saved = (window.localStorage && window.localStorage.getItem(TENANT_KEY) || '').trim();
    if (saved) activeTenant = saved;
  } catch { /* storage blocked */ }
  if ($('tenant')) $('tenant').value = activeTenant;

  function currentTenant() {
    const raw = ($('tenant') && $('tenant').value || '').trim();
    return raw || activeTenant || DEFAULT_TENANT;
  }

  // Build DOM elements safely; API strings are only assigned via textContent / Option / DOM properties.
  function h(tag, props = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null) continue;
      if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k === 'attrs') {
        for (const [ak, av] of Object.entries(v)) el.setAttribute(ak, String(av));
      } else el[k] = v;
    }
    for (const kid of kids) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(typeof kid === 'string' ? document.createTextNode(kid) : kid);
    }
    return el;
  }

  function opt(text, value, selected = false, disabled = false) {
    const o = new Option(String(text ?? ''), String(value ?? ''), selected, selected);
    o.disabled = Boolean(disabled);
    return o;
  }

  function fillSelect(selectEl, entries, current = '', leadText = null) {
    if (!selectEl) return;
    const cur = String(current ?? '');
    const nodes = [];
    if (leadText !== null) nodes.push(opt(leadText, '', cur === ''));
    for (const [k, v] of Object.entries(entries || {})) {
      nodes.push(opt(v, k, String(k) === cur));
    }
    selectEl.replaceChildren(...nodes);
    if (cur && nodes.some(n => n.value === cur)) selectEl.value = cur;
  }

  const form = $('master-form');
  let usageRoles = {}, reviewAsset = null, usageLimit = 20, draftSourceGroupId = '', draftRecipeReference = null, recipeReferences = [];
  let selected = null, group = null, dirty = false, offset = 0, fileOffset = 0, task = null, previewBinding = null;
  let assets = [], assetsTotal = 0, assetsSkipped = 0, dispose = null, viewId = '', busy = false;
  let confirmOpen = false, confirmInFlight = false, confirmSnapshot = null, lockedState = null, createAttempt = null;
  const cancelPending = new Map();
  let masterInventory = [], categoryTree = [], categoryNodes = new Map(), categoryFilter = 'all';
  let classification = null, classificationDirty = false, pendingNewCategory = null;
  let revisionRows = [], pickedRevision = null, restoreSnapshot = null, revisionPickToken = 0, mastersLoadToken = 0, revisionLoadToken = 0;
  let workspaceBootToken = 0, catalogLoadToken = 0, assetsLoadToken = 0, workspaceBooting = false;

  const numeric = ['widthMm', 'depthMm', 'heightMm', 'panelMm', 'backMm', 'doorMm', 'gapMm', 'rows'];
  const labels = {
    idle: '尚未生成',
    queued: '排隊中',
    running: 'Blender 生成中',
    succeeded: '預覽生成完成（非製造放行）',
    failed: '生成失敗',
    cancelled: '已取消',
    BLOCKED: 'BLOCKED（條件未滿足）',
    MOCK: 'MOCK（模擬環境，非真實算圖）',
  };

  function notice(text, error = false) {
    const el = $('notice');
    if (!el) return;
    el.textContent = String(text ?? '');
    el.className = error ? 'error' : '';
  }

  async function api(path = '', options = {}) {
    const reqTenant = options.tenant || currentTenant();
    const { tenant: _omit, ...fetchOptions } = options;
    let r;
    try {
      r = await fetch(base + path, {
        ...fetchOptions,
        headers: {
          'X-Tenant-Id': reqTenant,
          'Content-Type': 'application/json',
          ...(fetchOptions.headers || {}),
        },
      });
    } catch {
      throw new Error('網路連線失敗，請確認服務狀態後重試（已保留表單內容）');
    }
    let data = null;
    try { data = await r.json(); } catch { data = null; }
    if (!r.ok) {
      const detail = data && (Array.isArray(data.detail)
        ? data.detail.map(x => (x && x.msg) || String(x)).join('；')
        : data.detail);
      const err = new Error(typeof detail === 'string' && detail ? detail : `操作失敗（HTTP ${r.status}）`);
      err.status = r.status;
      throw err;
    }
    if (data === null) throw new Error('伺服器回應格式無效');
    return data;
  }

  const body = x => JSON.stringify(x);
  function run(fn) {
    return async e => {
      if (e && typeof e.preventDefault === 'function') e.preventDefault();
      try { await fn(e); }
      catch (err) { notice(err.message, true); }
    };
  }

  function setWorkspaceLocked(locked) {
    if (locked) {
      if (lockedState) return;
      lockedState = new Map();
      const nodes = document.querySelectorAll
        ? document.querySelectorAll('main input, main select, main textarea, main button, header input, header button')
        : [];
      nodes.forEach(el => {
        lockedState.set(el, Boolean(el.disabled));
        el.disabled = true;
      });
    } else if (lockedState) {
      for (const [el, wasDisabled] of lockedState.entries()) {
        if (el.isConnected !== false) el.disabled = wasDisabled;
      }
      lockedState = null;
      readiness();
    }
  }

  function canLeave() {
    if (busy || confirmOpen) {
      notice('正在儲存或等待確認操作，請稍候。');
      return false;
    }
    return !(dirty || classificationDirty) || window.confirm('有未儲存的修改，確定離開這筆資料？');
  }

  function staleForm() {
    window.dispatchEvent(new Event('product-master-dirty'));
    dirty = true;
    $('generate').disabled = true;
    $('downloads').replaceChildren();
    $('render-image').hidden = true;
    const rEl = $('readiness');
    rEl.textContent = '有未儲存修改；請先儲存，再檢查建模條件。';
    rEl.className = 'status-banner';
    if (dispose) { dispose(); dispose = null; }
    $('viewer').replaceChildren();
    viewId = '';
  }

  function clearTenantScopedUi() {
    mastersLoadToken++;
    revisionLoadToken++;
    revisionPickToken++;
    catalogLoadToken++;
    assetsLoadToken++;
    selected = null;
    group = null;
    dirty = false;
    classificationDirty = false;
    createAttempt = null;
    task = null;
    previewBinding = null;
    reviewAsset = null;
    masterInventory = [];
    categoryTree = [];
    categoryNodes = new Map();
    categoryFilter = 'all';
    revisionRows = [];
    pickedRevision = null;
    $('groups').replaceChildren();
    $('masters').replaceChildren();
    $('generated-masters').replaceChildren();
    $('category-tree').replaceChildren();
    $('usage-list').replaceChildren();
    $('source-files').replaceChildren();
    $('sources-panel').hidden = true;
    $('source-preview').hidden = true;
    $('usage-form').hidden = true;
    newMaster();
    window.dispatchEvent(new CustomEvent('product-master-selected', { detail: null }));
  }

  async function loadCatalog(append = false) {
    if (!append) offset = 0;
    const token = catalogLoadToken;
    const reqTenant = currentTenant();
    const p = new URLSearchParams({
      q: $('query').value,
      family: $('family').value,
      subtype: $('subtype').value,
      offset: String(offset),
    });
    const data = await api('/catalog?' + p, { tenant: reqTenant });
    if (token !== catalogLoadToken || currentTenant() !== reqTenant) return;
    if (!append) $('groups').replaceChildren();
    for (const g of (data.items || [])) {
      const detail = h('small', {
        textContent: `${data.families?.[g.family] ?? ''} · ${g.fileCount ?? 0} 個檔案 · ${data.subtypes?.[g.subtype] ?? ''}`,
      });
      const b = h('button', { type: 'button' }, String(g.name ?? ''), detail);
      b.onclick = run(async () => {
        group = g;
        $('source-preview').hidden = true;
        await loadFiles();
        notice('已開啟素材資料夾；不會自動建立或修改模板。');
      });
      $('groups').append(b);
    }
    offset += (data.items || []).length;
    $('more').hidden = offset >= data.total;
    $('catalog-note').textContent = `${data.total} 個待確認資料夾群組。${data.scannedAt ? '掃描時間 ' + new Date(data.scannedAt).toLocaleString() : '尚未掃描'}。`;
    $('file-count').textContent = Number(data.fileCount || 0).toLocaleString();
    $('scan').disabled = !data.configured;
    if (!data.configured) notice('尚未設定 NAS 來源，仍可手動建立模型資料。');
    return data;
  }

  async function loadFiles(append = false) {
    if (!group) return;
    if (!append) {
      fileOffset = 0;
      $('source-files').replaceChildren();
    }
    const gid = group.id;
    const reqTenant = currentTenant();
    const data = await api(`/catalog/${encodeURIComponent(gid)}/files?` + new URLSearchParams({
      q: $('file-query').value,
      offset: String(fileOffset),
    }), { tenant: reqTenant });
    if (group?.id !== gid) return;
    $('sources-panel').hidden = false;
    $('source-folder').textContent = String(data.group?.folder ?? '');
    $('file-note').textContent = `${data.total} 個檔案；檔名不作為尺寸依據。`;
    for (const f of (data.items || [])) {
      const row = h('div', { className: 'file' },
        h('strong', { textContent: String(f.name ?? '') }),
        h('small', { textContent: String(f.path ?? '') })
      );
      if (['.ai', '.pdf', '.jpg', '.jpeg', '.png', '.tif', '.tiff'].includes(f.extension)) {
        const b = h('button', { className: 'secondary', type: 'button', textContent: '預覽並分類素材' });
        b.onclick = run(async () => {
          b.disabled = true;
          try {
            const importTenant = currentTenant();
            const a = await api(`/files/${encodeURIComponent(f.id)}/import`, { method: 'POST', tenant: importTenant });
            await loadAssets();
            $('source-image').src = `/api/print-workspace/assets/${encodeURIComponent(a.id)}/preview?` + new URLSearchParams({ workspace: importTenant });
            $('source-preview').hidden = false;
            review(a.id);
            notice('素材已另存；請核對用途。待分類與參考圖不能選作套圖原稿，商品尺寸不會自動填入。');
          } finally { b.disabled = false; }
        });
        row.append(b);
      }
      $('source-files').append(row);
    }
    fileOffset += (data.items || []).length;
    $('files-more').hidden = fileOffset >= data.total;
  }

  function indexCategories(nodes, parents = []) {
    for (const n of (nodes || [])) {
      const path = [...parents, String(n.label ?? '')];
      categoryNodes.set(n.id, { ...n, path });
      indexCategories(n.children || [], path);
    }
  }

  function categoryMatches(item, key) {
    if (key === 'all') return true;
    const n = categoryNodes.get(key);
    return n?.children ? n.children.some(c => categoryMatches(item, c.id)) : item.classification?.categoryId === key;
  }

  function renderCategories() {
    const openDetails = $('category-tree').querySelectorAll ? $('category-tree').querySelectorAll('details[open]') : [];
    const expanded = new Set(Array.from(openDetails).map(e => e.dataset.category));
    const first = !$('category-tree').children.length;
    $('category-tree').replaceChildren();
    function count(key) { return masterInventory.filter(x => categoryMatches(x, key)).length; }
    function button(key, label, parent = false) {
      const b = h('button', {
        type: 'button',
        className: parent ? 'category-parent' : '',
        dataset: { category: String(key ?? '') },
        attrs: { 'aria-current': String(categoryFilter === key) },
      },
        h('span', { textContent: String(label ?? '') }),
        h('small', { textContent: String(count(key)) })
      );
      b.onclick = () => { categoryFilter = key; renderCategories(); renderInventory(); };
      return b;
    }
    $('category-tree').append(button('all', '全部模型'));
    function list(nodes) {
      const ul = document.createElement('ul');
      for (const n of (nodes || [])) {
        const li = document.createElement('li');
        if (n.children) {
          const d = document.createElement('details');
          d.dataset.category = String(n.id ?? '');
          d.open = (first && n.id === 'wood') || expanded.has(n.id);
          const summary = h('summary', { textContent: `${n.label ?? ''}（${count(n.id)}）` });
          d.append(summary, button(n.id, '查看全部' + (n.label ?? ''), true), list(n.children));
          li.append(d);
        } else {
          li.append(button(n.id, n.label));
        }
        ul.append(li);
      }
      return ul;
    }
    $('category-tree').append(list(categoryTree));
  }

  function renderInventory() {
    const q = $('model-query').value.trim().toLocaleLowerCase();
    const state = $('model-state').value;
    const found = masterInventory.filter(x =>
      categoryMatches(x, categoryFilter) &&
      (!state || x.templateState === state) &&
      (!q || [x.draft?.name ?? '', ...(x.draft?.variants || []).map(v => v.sku ?? ''), ...(x.classification?.path || [])].join(' ').toLocaleLowerCase().includes(q))
    );
    $('category-breadcrumb').textContent = categoryFilter === 'all'
      ? '全部模型'
      : (categoryNodes.get(categoryFilter)?.path.join(' › ') || '全部模型');
    const generated = found.filter(x => x.templateState === 'PREVIEW_AVAILABLE').length;
    $('model-filter-count').textContent = `此篩選共 ${found.length} 個模型：${generated} 個已生成、${found.length - generated} 個待完成草稿。分類中的數字不包含素材檔案。`;
    $('generated-section').hidden = state === 'DRAFT';
    $('draft-section').hidden = state === 'PREVIEW_AVAILABLE';
    $('masters').replaceChildren();
    $('generated-masters').replaceChildren();
    if (!generated) $('generated-masters').textContent = '此篩選尚無已生成模型。';
    if (found.length === generated) $('masters').textContent = '此篩選沒有待完成草稿。可選分類後建立新草稿，未知尺寸留白。';
    for (const item of found) {
      const path = h('small', { textContent: (item.classification?.path || []).join(' › ') });
      const stateSummary = item.templateState === 'PREVIEW_AVAILABLE'
        ? '已生成外形，待實物核對（非製造放行）'
        : (item.readiness?.previewReady ? '草稿：待生成或重新核對' : '草稿（BLOCKED）：待補尺寸／結構');
      const info = h('small', { textContent: `${stateSummary} · 第 ${item.revision ?? ''} 版` });
      const b = h('button', {
        type: 'button',
        attrs: { 'aria-pressed': String(selected?.id === item.id) },
      }, String(item.draft?.name ?? ''), path, info);
      b.onclick = run(async () => {
        if (!canLeave()) return;
        pendingNewCategory = null;
        const reqTenant = currentTenant();
        const detail = await api('/' + encodeURIComponent(item.id), { tenant: reqTenant });
        if (currentTenant() !== reqTenant) return;
        selected = detail;
        fill(selected.draft);
        group = null;
        $('sources-panel').hidden = true;
        $('source-preview').hidden = true;
        if (selected.draft?.sourceGroupId) {
          const srcInfo = await api(`/catalog/${encodeURIComponent(selected.draft.sourceGroupId)}/files`);
          group = srcInfo.group;
          await loadFiles();
        }
        renderInventory();
        switchView('models');
        await showStatus();
      });
      $(item.templateState === 'PREVIEW_AVAILABLE' ? 'generated-masters' : 'masters').append(b);
    }
  }

  async function loadMasters() {
    const token = ++mastersLoadToken;
    const reqTenant = currentTenant();
    let pageOffset = 0, total = 1, inv = [], tree = [];
    while (pageOffset < total) {
      const data = await api(`?offset=${pageOffset}&limit=200`, { tenant: reqTenant });
      if (token !== mastersLoadToken || currentTenant() !== reqTenant) return;
      tree = data.categoryTree || [];
      const pageItems = data.items || [];
      inv = inv.concat(pageItems);
      total = typeof data.total === 'number' ? data.total : inv.length;
      pageOffset += pageItems.length;
      if (!pageItems.length && pageOffset < total) {
        notice('模型清單分頁異常，已停止載入。', true);
        break;
      }
    }
    if (token !== mastersLoadToken || currentTenant() !== reqTenant) return;
    masterInventory = inv;
    categoryTree = tree;
    categoryNodes = new Map();
    indexCategories(categoryTree);
    if (categoryFilter !== 'all' && !categoryNodes.has(categoryFilter)) categoryFilter = 'all';
    const generated = masterInventory.filter(x => x.templateState === 'PREVIEW_AVAILABLE').length;
    $('generated-count').textContent = String(generated);
    $('master-count').textContent = String(masterInventory.length - generated);
    renderCategories();
    renderInventory();
    const old = $('model-category').value;
    const leafOptions = Array.from(categoryNodes.values())
      .filter(n => !n.children)
      .map(n => opt(n.path.join(' › '), n.id, n.id === old));
    $('model-category').replaceChildren(...leafOptions);
    if (categoryNodes.has(old)) $('model-category').value = old;
  }

  async function showClassification() {
    classification = null;
    classificationDirty = false;
    $('model-category').disabled = !selected;
    $('classification-save').disabled = true;
    $('classification-refresh').disabled = !selected;
    if (!selected) {
      $('model-category').value = pendingNewCategory || 'unclassified';
      $('classification-note').textContent = '先儲存模型，再保存所在分類。分類不會替你填入尺寸或建立特殊外形。';
      return;
    }
    const mid = selected.id;
    const reqTenant = currentTenant();
    const c = await api('/' + encodeURIComponent(mid) + '/classification', { tenant: reqTenant });
    if (selected?.id !== mid || currentTenant() !== reqTenant) return;
    classification = c;
    $('model-category').value = pendingNewCategory || c.categoryId;
    $('classification-save').disabled = false;
    $('classification-note').textContent = `${(c.path || []).join(' › ')} · ${c.source === 'OPERATOR' ? '已保存的分類' : '依模型欄位暫分，可調整'} · 分類第 ${c.revision} 版。`;
  }

  $('model-query').oninput = $('model-state').onchange = renderInventory;
  $('model-category').onchange = () => { classificationDirty = true; };
  $('classification-refresh').onclick = run(showClassification);
  $('classification-form').onsubmit = run(async () => {
    if (!selected || !classification || busy) return;
    const mid = selected.id;
    const key = $('model-category').value;
    const reqTenant = currentTenant();
    $('classification-save').disabled = true;
    $('classification-form').inert = true;
    try {
      await api('/' + encodeURIComponent(mid) + '/classification', {
        method: 'PUT',
        tenant: reqTenant,
        body: body({ categoryId: key, expectedRevision: classification.revision }),
      });
      pendingNewCategory = null;
      await showClassification();
      await loadMasters();
      notice('分類已儲存；模型尺寸、圖稿與已生成成果保持不變。');
    } finally {
      $('classification-form').inert = false;
      if (selected?.id === mid && classification) $('classification-save').disabled = false;
    }
  });

  const fetchAllPages = path => (window.fox3dFetchAllPages || globalThis.fox3dFetchAllPages || require('./src/fox3d/static/fox3d-pagination.js').fetchAllPages)(api, path);

  function populateAssetSelect(selectEl, current = '') {
    if (!selectEl) return;
    const cur = String(current ?? '');
    const allowed = assets.filter(a => a.usage?.canUseForModel);
    const nodes = [opt('尚未選印刷圖稿', '', cur === '')];
    if (cur && !allowed.some(a => a.id === cur)) {
      nodes.push(opt('原關聯素材未確認或已改用途，請重新選擇', cur, true, true));
    }
    for (const a of allowed) {
      nodes.push(opt(`${a.name ?? ''} · 已確認印刷用途`, a.id, a.id === cur));
    }
    selectEl.replaceChildren(...nodes);
    selectEl.value = cur;
  }

  function variantArtSelects() {
    const host = $('variants');
    if (host && typeof host.querySelectorAll === 'function') {
      const list = Array.from(host.querySelectorAll('.variant-art'));
      if (list.length) return list;
    }
    return Array.from(document.querySelectorAll ? document.querySelectorAll('.variant-art') : []);
  }

  async function loadAssets() {
    const token = assetsLoadToken;
    const reqTenant = currentTenant();
    const data = await fetchAllPages('/assets');
    if (token !== assetsLoadToken || currentTenant() !== reqTenant) return;
    assets = data.items || [];
    assetsTotal = Math.max(Number(data.total) || 0, assets.length);
    assetsSkipped = Number(data.skipped) || 0;
    usageRoles = data.roles || {};
    const filter = $('usage-filter').value;
    fillSelect($('usage-filter'), usageRoles, filter, '全部用途');
    fillSelect($('usage-role'), usageRoles, reviewAsset?.usage?.role || 'UNCLASSIFIED');
    variantArtSelects().forEach(s => populateAssetSelect(s, s.value));
    renderUsageList();
  }

  function renderUsageList() {
    const q = $('usage-query').value.toLocaleLowerCase();
    const role = $('usage-filter').value;
    const found = assets.filter(a =>
      (!role || a.usage?.role === role) &&
      ((a.name || '') + ' ' + (a.provenance?.relativePath || '')).toLocaleLowerCase().includes(q)
    );
    const shownTotal = (!q && !role) ? Math.max(assetsTotal, found.length) : found.length;
    const confirmedCount = assets.filter(a => a.usage?.canUseForModel).length;
    $('usage-count').textContent = `${shownTotal} 筆素材；${confirmedCount} 筆已確認印刷用途。${assetsSkipped > 0 ? `有 ${assetsSkipped} 筆無法讀取。` : ''}用途由人員核對，不依副檔名自動判定。`;
    $('usage-list').replaceChildren();
    for (const a of found.slice(0, usageLimit)) {
      const b = h('button', { type: 'button' },
        `${a.name ?? ''} `,
        h('span', { className: 'usage-badge', textContent: String(a.usage?.label ?? '') }),
        h('small', {
          textContent: `${a.provenance?.relativePath || a.provenance?.type || ''} · ${String(a.id ?? '').slice(0, 12)}`,
        })
      );
      b.onclick = () => review(a.id);
      $('usage-list').append(b);
    }
    $('usage-more').hidden = found.length <= usageLimit;
  }

  function review(id) {
    const a = assets.find(x => x.id === id);
    if (!a) return;
    reviewAsset = a;
    $('usage-form').hidden = false;
    $('usage-name').textContent = String(a.name ?? '');
    $('usage-source').textContent = String(a.provenance?.relativePath || a.provenance?.type || '');
    const pages = a.info?.pages || [];
    $('usage-page').replaceChildren(
      ...pages.map((_, i) => opt(`第 ${i + 1} 頁／共 ${pages.length} 頁`, String(i), i === 0))
    );
    usagePage();
    $('usage-role').value = a.usage?.role || 'UNCLASSIFIED';
    $('usage-note').value = a.usage?.note ?? '';
    $('artwork-check').checked = false;
    $('usage-status').textContent = `目前用途：${a.usage?.label ?? ''} · 第 ${a.usage?.revision ?? 0} 版`;
    toggleArtworkCheck();
  }

  function usagePage() {
    if (reviewAsset) {
      $('usage-image').src = `/api/print-workspace/assets/${encodeURIComponent(reviewAsset.id)}/preview?` + new URLSearchParams({
        workspace: currentTenant(),
        page: String($('usage-page').value || '0'),
      });
    }
  }
  $('usage-page').onchange = usagePage;

  function toggleArtworkCheck() {
    const artwork = $('usage-role').value === 'ARTWORK';
    $('artwork-check-label').hidden = !artwork;
    $('artwork-check').required = artwork;
  }
  $('usage-role').onchange = () => { $('artwork-check').checked = false; toggleArtworkCheck(); };
  $('usage-filter').onchange = $('usage-query').oninput = () => { usageLimit = 20; renderUsageList(); };
  $('usage-more').onclick = () => { usageLimit += 20; renderUsageList(); };

  $('usage-form').onsubmit = run(async () => {
    if (!reviewAsset || busy) return;
    const reqTenant = currentTenant();
    const assetId = reviewAsset.id;
    const expectedRevision = reviewAsset.usage.revision;
    const role = $('usage-role').value;
    const noteText = $('usage-note').value;
    $('usage-save').disabled = true;
    $('usage-panel').inert = true;
    try {
      const a = await api('/assets/' + encodeURIComponent(assetId) + '/usage', {
        method: 'PUT',
        tenant: reqTenant,
        body: body({ role, note: noteText, expectedRevision }),
      });
      await loadAssets();
      review(a.id);
      window.dispatchEvent(new Event('product-material-changed'));
      if (selected?.draft?.variants?.some(v => v.artworkAssetId === a.id)) staleForm();
      notice('素材用途已儲存：' + (a.usage?.label ?? '') + '。分類不代表已完成精準印刷校正。');
    } finally {
      $('usage-save').disabled = false;
      $('usage-panel').inert = false;
    }
  });

  function openActionConfirmDialog(snapshot, title, summary, details = []) {
    if (busy || confirmOpen || confirmInFlight) return;
    const dialog = $('model-confirm-dialog');
    confirmSnapshot = snapshot;
    confirmOpen = true;
    setWorkspaceLocked(true);
    if ($('model-confirm-title')) $('model-confirm-title').textContent = title;
    if ($('model-confirm-summary')) $('model-confirm-summary').textContent = summary;
    if ($('model-confirm-details')) {
      $('model-confirm-details').replaceChildren(
        ...details.map(item => h('li', { textContent: String(item ?? '') }))
      );
    }
    if (dialog && typeof dialog.showModal === 'function') {
      dialog.returnValue = '';
      dialog.showModal();
    } else {
      const ok = window.confirm(title + '\n' + summary);
      if (ok) executeConfirmedAction();
      else cancelActionConfirmDialog();
    }
  }

  function cancelActionConfirmDialog() {
    if (confirmInFlight) return;
    const dialog = $('model-confirm-dialog');
    confirmSnapshot = null;
    confirmOpen = false;
    if (dialog && dialog.open && typeof dialog.close === 'function') {
      dialog.returnValue = 'cancel';
      dialog.close('cancel');
    }
    setWorkspaceLocked(false);
  }

  async function executeConfirmedAction() {
    if (!confirmSnapshot || confirmInFlight) return;
    const snap = confirmSnapshot;
    const dialog = $('model-confirm-dialog');
    if (snap.kind === 'delete-variant' || snap.kind === 'delete-face') {
      confirmSnapshot = null;
      confirmOpen = false;
      if (dialog && dialog.open && typeof dialog.close === 'function') {
        dialog.returnValue = 'confirm';
        dialog.close('confirm');
      }
      setWorkspaceLocked(false);
      if (snap.row && typeof snap.row.remove === 'function') {
        snap.row.remove();
        staleForm();
      }
      notice(snap.kind === 'delete-variant'
        ? `已移除變體 SKU「${snap.sku || '未填 SKU'}」；請按儲存以更新母版。`
        : `已移除印刷面「${snap.faceName || '未填名稱'}」；請按儲存以更新母版。`);
      return;
    }
    if (snap.kind === 'generate-preview') {
      confirmInFlight = true;
      busy = true;
      const okBtn = $('model-confirm-ok');
      const cancelBtn = $('model-confirm-cancel');
      if (okBtn) okBtn.disabled = true;
      if (cancelBtn) cancelBtn.disabled = true;
      try {
        await api('/' + encodeURIComponent(snap.modelId) + '/preview', {
          method: 'POST',
          tenant: snap.tenant,
          body: body({
            expectedRevision: snap.expectedRevision,
            inputHash: snap.inputHash,
            assumptionsAccepted: snap.assumptionsAccepted,
          }),
        });
        confirmSnapshot = null;
        confirmOpen = false;
        if (dialog && dialog.open && typeof dialog.close === 'function') {
          dialog.returnValue = 'confirm';
          dialog.close('confirm');
        }
        notice('已送出 Blender 3D 母版預覽工作（非製造放行），畫面會更新進度。');
        if (selected?.id === snap.modelId) await showStatus();
      } catch (err) {
        confirmSnapshot = null;
        confirmOpen = false;
        if (dialog && dialog.open && typeof dialog.close === 'function') {
          dialog.returnValue = 'error';
          dialog.close('error');
        }
        notice(err.message, true);
        if (selected?.id === snap.modelId) {
          const rs = $('render-state');
          rs.textContent = `生成失敗 · ${err.message}`;
          rs.className = 'render-status error';
        }
      } finally {
        confirmInFlight = false;
        busy = false;
        if (okBtn) okBtn.disabled = false;
        if (cancelBtn) cancelBtn.disabled = false;
        setWorkspaceLocked(false);
      }
    }
  }

  if ($('model-confirm-cancel')) {
    $('model-confirm-cancel').addEventListener('click', cancelActionConfirmDialog);
  }
  if ($('model-confirm-dialog')) {
    $('model-confirm-dialog').addEventListener('close', () => {
      if (confirmInFlight) return;
      if ($('model-confirm-dialog').returnValue !== 'confirm') {
        confirmSnapshot = null;
        confirmOpen = false;
        setWorkspaceLocked(false);
      }
    });
  }
  if ($('model-confirm-form')) {
    $('model-confirm-form').addEventListener('submit', e => {
      e.preventDefault();
      if (e.submitter && e.submitter.value && e.submitter.value !== 'confirm') {
        cancelActionConfirmDialog();
        return;
      }
      executeConfirmedAction();
    });
  }

  function addVariant(v = {}) {
    const skuInput = h('input', { className: 'variant-sku', required: true, maxLength: 120 });
    skuInput.value = String(v.sku ?? '');
    const artSelect = h('select', { className: 'variant-art' });
    populateAssetSelect(artSelect, v.artworkAssetId ?? '');
    const noteInput = h('input', { className: 'variant-note', maxLength: 1000 });
    noteInput.value = String(v.note ?? '');
    const row = h('div', { className: 'row variant' },
      h('div', { className: 'fields' },
        h('label', {}, 'SKU', skuInput),
        h('label', {}, '圖稿', artSelect)
      ),
      h('label', {}, '圖案／版本備註', noteInput)
    );
    const removeBtn = h('button', {
      type: 'button',
      className: 'secondary remove-variant',
      textContent: '移除此筆',
    });
    removeBtn.onclick = () => {
      const skuVal = skuInput.value.trim();
      const artText = artSelect.selectedOptions?.[0]?.textContent || artSelect.value || '尚未選印刷圖稿';
      openActionConfirmDialog(
        {
          kind: 'delete-variant',
          row,
          sku: skuVal,
          artworkAssetId: artSelect.value,
          note: noteInput.value,
          tenant: currentTenant(),
        },
        '確認刪除關聯變體',
        `確定要從目前表單移除變體 SKU「${skuVal || '（未填 SKU）'}」嗎？`,
        [`SKU：${skuVal || '（未填）'}`, `關聯圖稿：${artText}`, `備註：${noteInput.value || '（無）'}`]
      );
    };
    row.append(removeBtn);
    $('variants').append(row);
  }

  function addFace(f = {}) {
    const nameInput = h('input', {
      dataset: { key: 'name' },
      required: true,
      maxLength: 100,
      placeholder: '例如 第一片門板正面',
    });
    nameInput.value = String(f.name ?? '');
    const widthInput = h('input', {
      dataset: { key: 'widthMm' },
      type: 'number',
      min: '0.01',
      max: '6000',
      step: 'any',
      required: true,
    });
    widthInput.value = f.widthMm === undefined || f.widthMm === null ? '' : String(f.widthMm);
    const heightInput = h('input', {
      dataset: { key: 'heightMm' },
      type: 'number',
      min: '0.01',
      max: '6000',
      step: 'any',
      required: true,
    });
    heightInput.value = f.heightMm === undefined || f.heightMm === null ? '' : String(f.heightMm);
    const bleedInput = h('input', {
      dataset: { key: 'bleedMm' },
      type: 'number',
      min: '0',
      max: '20',
      step: 'any',
      required: true,
    });
    bleedInput.value = String(f.bleedMm ?? 0);
    const evidenceInput = h('input', {
      dataset: { key: 'evidence' },
      required: true,
      maxLength: 1500,
    });
    evidenceInput.value = String(f.evidence ?? '');
    const originInput = h('input', {
      dataset: { key: 'originNote' },
      maxLength: 1500,
    });
    originInput.value = String(f.originNote ?? '');

    const row = h('div', { className: 'row face' },
      h('div', { className: 'fields' },
        h('label', {}, '印刷面名稱', nameInput),
        h('label', {}, '面寬（mm）', widthInput),
        h('label', {}, '面高（mm）', heightInput),
        h('label', {}, '出血（mm）', bleedInput)
      ),
      h('label', {}, '印刷面尺寸依據', evidenceInput),
      h('label', {}, '原點／治具方向紀錄', originInput)
    );
    const removeBtn = h('button', {
      type: 'button',
      className: 'secondary remove-face',
      textContent: '移除此筆',
    });
    removeBtn.onclick = () => {
      const faceName = nameInput.value.trim();
      openActionConfirmDialog(
        {
          kind: 'delete-face',
          row,
          faceName,
          tenant: currentTenant(),
        },
        '確認移除印刷面紀錄',
        `確定要移除印刷面「${faceName || '（未填名稱）'}」嗎？`,
        [`名稱：${faceName || '（未填）'}`, `尺寸：${widthInput.value || '—'} × ${heightInput.value || '—'} mm`]
      );
    };
    row.append(removeBtn);
    $('faces').append(row);
  }

  const masterLabels = {
    name: '模型名稱', family: '商品大類', subtype: '細部類型', geometry: '幾何結構',
    widthMm: '寬度', depthMm: '深度', heightMm: '高度', panelMm: '板厚', backMm: '背板厚',
    doorMm: '門厚', gapMm: '門縫', rows: '層數', dimensionEvidence: '尺寸依據',
    structureEvidence: '結構依據', notes: '備註',
  };

  function diffDraft(current, other) {
    const keys = new Set([...Object.keys(current || {}), ...Object.keys(other || {})]);
    const lines = [];
    for (const key of [...keys].sort()) {
      if (key === 'variants' || key === 'printFaces' || key === 'recipeReference' || key === 'sourceGroupId') continue;
      const a = current?.[key], b = other?.[key];
      if (JSON.stringify(a) !== JSON.stringify(b)) {
        lines.push(`${masterLabels[key] || key}：${String(b ?? '')} → ${String(a ?? '')}`);
      }
    }
    const sgA = current?.sourceGroupId || '', sgB = other?.sourceGroupId || '';
    if (sgA !== sgB) lines.push(`NAS 來源群組：${sgB || '（無）'} → ${sgA || '（無）'}`);
    if (JSON.stringify(current?.variants || []) !== JSON.stringify(other?.variants || [])) lines.push('關聯 SKU／圖稿組合已變更');
    if (JSON.stringify(current?.printFaces || []) !== JSON.stringify(other?.printFaces || [])) lines.push('印刷面尺寸紀錄已變更');
    if (JSON.stringify(current?.recipeReference) !== JSON.stringify(other?.recipeReference)) lines.push('Recipe 參考快照已變更');
    return lines;
  }

  function renderRevisionDiff(lines) {
    const box = $('revision-diff');
    box.replaceChildren();
    if (!lines.length) {
      box.textContent = '與目前版本相同。';
      return;
    }
    for (const line of lines) {
      box.append(h('p', { textContent: line }));
    }
  }

  function renderRevisionButtons(mid) {
    $('revision-list').replaceChildren();
    for (const row of revisionRows) {
      const b = h('button', {
        type: 'button',
        attrs: { role: 'listitem' },
        textContent: `第 ${row.revision} 版 · ${row.updatedAt ? new Date(row.updatedAt).toLocaleString() : '—'}`,
      });
      b.onclick = run(async () => {
        const token = ++revisionPickToken;
        pickedRevision = row.revision;
        $('revision-restore').disabled = true;
        renderRevisionDiff([]);
        try {
          const detail = await api(`/${encodeURIComponent(mid)}/revisions/${encodeURIComponent(row.revision)}`);
          if (selected?.id !== mid || token !== revisionPickToken) return;
          renderRevisionDiff(diffDraft(selected.draft, detail.draft));
          $('revision-restore').disabled = row.revision === selected.revision;
        } catch (err) {
          if (selected?.id === mid && token === revisionPickToken) notice(err.message, true);
        }
      });
      $('revision-list').append(b);
    }
  }

  async function loadRevisions() {
    const card = $('revision-history-card');
    const token = ++revisionLoadToken;
    revisionRows = [];
    pickedRevision = null;
    revisionPickToken++;
    $('revision-restore').disabled = true;
    renderRevisionDiff([]);
    $('revision-list').replaceChildren();
    if (!selected?.id) {
      card.hidden = true;
      return;
    }
    card.hidden = false;
    const mid = selected.id;
    let pageOffset = 0, total = 1, rows = [];
    while (pageOffset < total) {
      const data = await api(`/${encodeURIComponent(mid)}/revisions?offset=${pageOffset}&limit=40`);
      if (selected?.id !== mid || token !== revisionLoadToken) return;
      const items = data.items || [];
      rows = rows.concat(items);
      total = typeof data.total === 'number' ? data.total : rows.length;
      pageOffset += items.length;
      if (!items.length && pageOffset < total) {
        notice('版本紀錄分頁異常，已停止載入。', true);
        break;
      }
    }
    if (selected?.id !== mid || token !== revisionLoadToken) return;
    revisionRows = rows;
    renderRevisionButtons(mid);
  }

  function setRestoreLocked(locked) {
    form.inert = locked;
    $('save').disabled = locked;
    if ($('tenant')) $('tenant').disabled = locked;
    if (!locked && selected && pickedRevision) {
      $('revision-restore').disabled = pickedRevision === selected.revision;
    } else if (locked) {
      $('revision-restore').disabled = true;
    }
  }

  function openRestoreDialog() {
    if (!selected || !pickedRevision || busy || confirmOpen) return;
    if ((dirty || classificationDirty) && !window.confirm('有未儲存的修改或分類變更，還原會覆寫編輯內容。請先儲存，或確定放棄並還原？')) return;
    const dialog = $('restore-revision-dialog');
    dialog.returnValue = '';
    restoreSnapshot = {
      modelId: selected.id,
      targetRevision: pickedRevision,
      expectedRevision: selected.revision,
      tenant: currentTenant(),
    };
    setRestoreLocked(true);
    $('restore-revision-summary').textContent = `將還原至第 ${pickedRevision} 版內容，並以目前第 ${selected.revision} 版為基礎另存新版本（租戶：${restoreSnapshot.tenant}）。`;
    dialog.showModal();
  }

  $('restore-revision-dialog').addEventListener('close', () => {
    if (!busy && $('restore-revision-dialog').returnValue !== 'confirm') {
      restoreSnapshot = null;
      setRestoreLocked(false);
    }
  });

  $('restore-revision-form').addEventListener('submit', async e => {
    if (e.submitter?.value !== 'confirm') {
      restoreSnapshot = null;
      setRestoreLocked(false);
      return;
    }
    e.preventDefault();
    const snap = restoreSnapshot;
    restoreSnapshot = null;
    if (!snap || !selected) {
      setRestoreLocked(false);
      return;
    }
    const mid = snap.modelId;
    const btn = $('restore-revision-confirm');
    const cancelBtn = $('restore-revision-cancel');
    const dialog = $('restore-revision-dialog');
    busy = true;
    btn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = true;
    $('revision-history-card').inert = true;
    try {
      selected = await api(`/${encodeURIComponent(mid)}/revisions/${encodeURIComponent(snap.targetRevision)}/restore`, {
        method: 'POST',
        tenant: snap.tenant,
        body: body({ expectedRevision: snap.expectedRevision }),
      });
      dialog.returnValue = 'confirm';
      dialog.close('confirm');
      fill(selected.draft);
      await loadMasters();
      await loadRevisions();
      await showStatus();
      notice(`已還原第 ${snap.targetRevision} 版內容並另存為第 ${selected.revision} 版。`);
    } catch (err) {
      if (dialog.open) {
        dialog.returnValue = 'error';
        dialog.close('error');
      }
      notice(err.message, true);
    } finally {
      busy = false;
      btn.disabled = false;
      if (cancelBtn) cancelBtn.disabled = false;
      $('revision-history-card').inert = false;
      setRestoreLocked(false);
    }
  });
  $('revision-restore').onclick = openRestoreDialog;

  function makeIdempotencyKey() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
    return `pm-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  function fill(d = {}) {
    createAttempt = null;
    draftRecipeReference = d.recipeReference || null;
    draftSourceGroupId = d.sourceGroupId || '';
    form.reset();
    for (const [key, value] of Object.entries(d)) {
      const input = form.elements.namedItem(key);
      if (input) input.value = value ?? '';
    }
    $('variants').replaceChildren();
    (d.variants || []).forEach(addVariant);
    $('faces').replaceChildren();
    (d.printFaces || []).forEach(addFace);
    dirty = false;
    task = null;
    previewBinding = null;
    showClassification().catch(err => notice(err.message, true));
    loadRevisions().catch(err => notice(err.message, true));
    $('accept').checked = false;
    $('cancel').disabled = true;
    $('status').disabled = !selected;
    $('revision').textContent = selected ? `第 ${selected.revision} 版` : '新模型資料';
    $('render-image').hidden = true;
    $('downloads').replaceChildren();
    $('render-state').textContent = '';
    $('render-state').className = 'muted';
    if (dispose) { dispose(); dispose = null; }
    $('viewer').replaceChildren();
    viewId = '';
    readiness();
    toggleCabinet();
    window.dispatchEvent(new CustomEvent('product-master-selected', { detail: selected }));
  }

  function newMaster(g = null) {
    selected = null;
    const category = !g ? categoryNodes.get(categoryFilter) : null;
    pendingNewCategory = category?.draftDefaults?.family ? category.id : null;
    $('file-query').value = '';
    $('source-preview').hidden = true;
    $('sources-panel').hidden = !g;
    fill({
      name: g?.name || (category?.draftDefaults?.family && category.label) || '',
      family: g?.family || category?.draftDefaults?.family || 'coaster',
      subtype: g?.subtype || category?.draftDefaults?.subtype || 'other',
      rows: category?.draftDefaults?.rows ?? null,
      geometry: 'PENDING',
      sourceGroupId: g?.id || '',
    });
    notice(g ? '已選來源群組；請確認名稱、結構與實際尺寸，再儲存。' : '請填模型資料；尺寸未知可以先留白儲存。');
  }

  function toggleCabinet() {
    $('cabinet-fields').hidden = !form.elements.geometry.value.endsWith('CABINET');
    for (const key of ['widthMm', 'depthMm', 'heightMm']) {
      form.elements.namedItem(key).readOnly = form.elements.geometry.value === 'RECIPE_REFERENCE';
    }
  }

  function readiness() {
    const r = selected?.readiness;
    const rEl = $('readiness');
    if (!r) {
      rEl.textContent = '先儲存商品資料；不確定的尺寸請留白。';
      rEl.className = 'status-banner';
    } else if (r.previewReady) {
      rEl.textContent = '資料足以生成簡化外形預覽（previewReady）；尚未完成實物／印刷校正與製造放行。';
      rEl.className = 'status-banner ready';
    } else {
      rEl.textContent = r.missing ? `BLOCKED · ${r.missing}` : 'BLOCKED · 尚缺必要尺寸或結構依據';
      rEl.className = 'status-banner blocked';
    }
    $('assumptions').replaceChildren(
      ...((r?.assumptions || []).map(x => h('li', { textContent: String(x ?? '') })))
    );
    $('generate').disabled = dirty || !r?.previewReady || !$('accept').checked || busy || confirmOpen;
  }

  function draft() {
    const d = {};
    for (const k of ['name', 'family', 'subtype', 'geometry', 'dimensionEvidence', 'structureEvidence', 'notes']) {
      d[k] = form.elements.namedItem(k).value;
    }
    for (const k of numeric) {
      const v = form.elements.namedItem(k).value;
      d[k] = v === '' ? null : Number(v);
    }
    d.sourceGroupId = draftSourceGroupId;
    d.recipeReference = draftRecipeReference;
    const variantRows = $('variants').children || [];
    d.variants = Array.from(variantRows).map(r => ({
      sku: r.querySelector('.variant-sku').value,
      artworkAssetId: r.querySelector('.variant-art').value,
      note: r.querySelector('.variant-note').value,
    }));
    const faceRows = $('faces').children || [];
    d.printFaces = Array.from(faceRows).map(r => {
      const f = {};
      r.querySelectorAll('[data-key]').forEach(e => {
        f[e.dataset.key] = e.type === 'number' ? Number(e.value) : e.value;
      });
      return f;
    });
    return d;
  }

  async function showStatus() {
    if (!selected) return;
    const id = selected.id;
    const reqTenant = currentTenant();
    const s = await api('/' + encodeURIComponent(id) + '/preview', { tenant: reqTenant });
    if (selected?.id !== id || currentTenant() !== reqTenant) return;
    const active = ['queued', 'running'].includes(s.state);
    const taskId = active ? s.taskId : null;
    task = taskId;
    previewBinding = taskId ? { modelId: id, taskId } : (previewBinding?.modelId === id ? null : previewBinding);
    const cancelLocked = cancelPending.get(id)?.has(taskId);
    $('cancel').disabled = Boolean(cancelLocked || !active || !taskId);

    const isMock = Boolean(s.renderInfo?.usedMock || s.usedMock || s.state === 'MOCK' || s.truth === 'MOCK');
    const isBlocked = Boolean(s.state === 'BLOCKED' || s.status === 'BLOCKED');
    const isFailed = Boolean(s.state === 'failed' || isBlocked || (s.error && !active));
    let stateText;
    if (isMock) {
      stateText = `MOCK · 模擬模式（非真實 Blender 算圖，不可製造放行）${s.error ? ' · ' + s.error : ''}`;
    } else if (isBlocked) {
      stateText = `BLOCKED · ${s.error || s.reason || '條件未滿足，無法生成'}`;
    } else {
      stateText = `${labels[s.state] || s.state || '未知狀態'}${s.error ? ' · ' + s.error : ''}${s.stale ? ' · 模型已修改，需重新生成' : ''}`;
    }
    const rs = $('render-state');
    rs.textContent = stateText;
    rs.className = (isFailed || isMock) ? 'render-status error' : 'muted';
    $('generate').disabled = Boolean(active || dirty || !selected.readiness?.previewReady || !$('accept').checked || busy || confirmOpen);

    const canShowFiles = Boolean(s.generated && !s.stale && !dirty && !isMock && !isBlocked && s.generationId);
    if (canShowFiles) {
      const url = fmt => `${base}/${encodeURIComponent(id)}/files/${encodeURIComponent(fmt)}?` + new URLSearchParams({
        workspace: reqTenant,
        generation: String(s.generationId),
      });
      const downloadLabels = {
        png: '下載棚拍預覽',
        blend: '下載 Blender 模型',
        glb: '下載 GLB 模型',
        geometry: '下載尺寸紀錄',
      };
      const formats = ['png', 'blend', 'glb', 'geometry'].filter(fmt => !s.assets || s.assets[fmt] !== false);
      if (viewId !== s.generationId) {
        if (dispose) dispose();
        try {
          dispose = window.mountRecipeViewer ? window.mountRecipeViewer($('viewer'), s.spec) : null;
        } catch {
          dispose = null;
        }
        viewId = s.generationId;
        await loadMasters();
      }
      if (formats.includes('png')) {
        $('render-image').src = url('png');
        $('render-image').hidden = false;
      } else {
        $('render-image').hidden = true;
      }
      $('downloads').replaceChildren(
        ...formats.map(f => h('a', { href: url(f), download: '', textContent: downloadLabels[f] }))
      );
    } else {
      if (dispose) { dispose(); dispose = null; }
      $('viewer').replaceChildren();
      viewId = '';
      $('downloads').replaceChildren();
      $('render-image').hidden = true;
    }
  }

  window.addEventListener('product-composition-finished', () => loadMasters().catch(err => notice(err.message, true)));
  $('search-form').onsubmit = run(() => loadCatalog());
  $('more').onclick = run(() => loadCatalog(true));
  $('file-search').onsubmit = run(() => loadFiles());
  $('files-more').onclick = run(() => loadFiles(true));
  $('scan').onclick = run(async () => {
    $('scan').disabled = true;
    notice('正在唯讀掃描已設定的 NAS 商品資料夾…');
    try {
      const s = await api('/catalog/refresh', { method: 'POST' });
      await loadCatalog();
      notice(`掃描完成：${s.fileCount} 個檔案、${s.groupCount} 個待確認群組。`);
    } finally {
      $('scan').disabled = false;
    }
  });

  $('load-recipe-reference').onclick = () => {
    const r = recipeReferences.find(x => x.sku === $('recipe-reference').value);
    if (r && canLeave()) {
      selected = null;
      pendingNewCategory = null;
      fill(r.draft);
      switchView('models');
      notice('已載入原有 Recipe 快照；保留原尺寸依據與預覽假設。請儲存後生成，不會修改原始配方。');
    }
  };
  $('new').onclick = () => { if (canLeave()) { newMaster(); switchView('models'); } };

  function switchView(view) {
    const models = view === 'models';
    $('library-view').hidden = !models;
    $('material-view').hidden = models;
    $('show-models').setAttribute('aria-pressed', String(models));
    $('show-materials').setAttribute('aria-pressed', String(!models));
    if ($('step-filter-bar')) $('step-filter-bar').hidden = !models;
  }
  $('show-models').onclick = () => switchView('models');
  $('show-materials').onclick = () => switchView('materials');

  if (document.querySelectorAll) {
    document.querySelectorAll('[data-step-filter]').forEach(btn => {
      btn.onclick = () => {
        const target = btn.dataset.stepFilter;
        document.querySelectorAll('[data-step-filter]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
        document.querySelectorAll('[data-step-group]').forEach(g => {
          g.hidden = target !== 'all' && g.dataset.stepGroup !== target;
        });
      };
    });
  }

  $('create-from-source').onclick = () => {
    if (group && canLeave()) {
      newMaster(group);
      switchView('models');
    }
  };

  form.addEventListener('input', staleForm);
  form.elements.geometry.addEventListener('change', toggleCabinet);
  $('add-variant').onclick = () => { addVariant(); staleForm(); };
  $('add-face').onclick = () => { addFace(); staleForm(); };

  form.onsubmit = run(async () => {
    if (busy || confirmOpen || workspaceBooting) return;
    const reqTenant = currentTenant();
    const payloadDraft = draft();
    const expectedRevision = selected?.revision || 0;
    const targetId = selected?.id || null;
    let savePayload;
    if (targetId) {
      savePayload = { draft: payloadDraft, expectedRevision };
    } else {
      const draftSig = JSON.stringify(payloadDraft);
      if (!createAttempt || createAttempt.tenant !== reqTenant || createAttempt.draftSig !== draftSig) {
        createAttempt = { tenant: reqTenant, draftSig, key: makeIdempotencyKey() };
      }
      savePayload = { draft: payloadDraft, expectedRevision, idempotencyKey: createAttempt.key };
    }
    busy = true;
    form.inert = true;
    $('save').disabled = true;
    $('generate').disabled = true;
    try {
      selected = await api(targetId ? '/' + encodeURIComponent(targetId) : '', {
        method: targetId ? 'PUT' : 'POST',
        tenant: reqTenant,
        body: body(savePayload),
      });
      if (currentTenant() !== reqTenant) return;
      if (pendingNewCategory) {
        try {
          const c = await api('/' + encodeURIComponent(selected.id) + '/classification', { tenant: reqTenant });
          await api('/' + encodeURIComponent(selected.id) + '/classification', {
            method: 'PUT',
            tenant: reqTenant,
            body: body({ categoryId: pendingNewCategory, expectedRevision: c.revision }),
          });
          pendingNewCategory = null;
        } catch (err) {
          fill(selected.draft);
          await loadMasters();
          throw new Error('模型已儲存；分類尚未完成，請使用「儲存分類」重試：' + err.message);
        }
      }
      fill(selected.draft);
      await loadMasters();
      await showStatus();
      notice('模型資料已儲存。' + (selected.readiness?.missing || '可確認簡化說明後生成 3D。'));
    } finally {
      busy = false;
      form.inert = false;
      $('save').disabled = false;
      readiness();
    }
  });

  $('accept').onchange = readiness;

  $('generate').onclick = () => {
    if (!selected || dirty || busy || confirmOpen) return;
    if (!selected.readiness?.previewReady || !$('accept').checked) return;
    const snapTenant = currentTenant();
    const assumptions = [...(selected.readiness?.assumptions || [])];
    openActionConfirmDialog(
      {
        kind: 'generate-preview',
        tenant: snapTenant,
        modelId: selected.id,
        modelName: selected.draft?.name || '',
        expectedRevision: selected.revision,
        inputHash: selected.inputHash,
        assumptionsAccepted: Boolean($('accept').checked),
      },
      '確認接受假設並觸發 3D 母版算圖',
      `將對模型「${selected.draft?.name || selected.id}」（第 ${selected.revision} 版，租戶：${snapTenant}）送出 Blender 外形預覽工作。此預覽含簡化假設，非實物量測或製造放行。`,
      assumptions.length ? assumptions : ['已確認目前尺寸與結構依據，僅供幾何預覽，不可直接用於製造放行。']
    );
  };

  $('status').onclick = run(showStatus);
  $('cancel').onclick = run(async () => {
    if (!selected) return;
    const modelId = selected.id;
    const taskId = previewBinding?.modelId === modelId ? previewBinding.taskId : task;
    if (!taskId) return;
    const pending = cancelPending.get(modelId) || new Set();
    if (pending.has(taskId)) return;
    pending.add(taskId);
    cancelPending.set(modelId, pending);
    const reqTenant = currentTenant();
    $('cancel').disabled = true;
    try {
      await api('/' + encodeURIComponent(modelId) + '/cancel', {
        method: 'POST',
        tenant: reqTenant,
        body: body({ taskId }),
      });
      notice('已送出取消要求。');
    } finally {
      pending.delete(taskId);
      if (!pending.size) cancelPending.delete(modelId);
      if (selected?.id === modelId) await showStatus();
    }
  });

  async function bootWorkspace(isTenantSwitch = false) {
    const token = ++workspaceBootToken;
    const bootTenant = currentTenant();
    if (isTenantSwitch) {
      workspaceBooting = true;
      setWorkspaceLocked(true);
      clearTenantScopedUi();
      notice(`正在切換至租戶「${bootTenant}」…`);
    }
    try {
      const data = await api('/catalog', { tenant: bootTenant });
      if (token !== workspaceBootToken || currentTenant() !== bootTenant) return;
      fillSelect($('family'), data.families, $('family').value, '全部七類');
      fillSelect($('subtype'), data.subtypes, $('subtype').value, '所有櫃型');
      fillSelect($('edit-family'), { ...(data.families || {}), mat: '地墊／洗漱墊' }, 'coaster');
      fillSelect($('edit-subtype'), data.subtypes, 'other');
      recipeReferences = (await api('/recipe-references', { tenant: bootTenant })).items || [];
      if (token !== workspaceBootToken || currentTenant() !== bootTenant) return;
      $('recipe-reference').replaceChildren(
        ...recipeReferences.map(r => opt(r.draft?.name ?? '', r.sku ?? ''))
      );
      await loadAssets();
      if (token !== workspaceBootToken || currentTenant() !== bootTenant) return;
      await loadCatalog();
      if (token !== workspaceBootToken || currentTenant() !== bootTenant) return;
      await loadMasters();
      if (token !== workspaceBootToken || currentTenant() !== bootTenant) return;
      newMaster();
      if (!isTenantSwitch && window.location.hash === '#usage-panel') switchView('materials');
      notice(isTenantSwitch
        ? `已切換至租戶「${bootTenant}」；從左側分類找模型。`
        : '從左側分類找模型。分類可展開到櫃型與層數；歷史圖片請切換「素材資料庫」。');
    } catch (err) {
      if (token === workspaceBootToken && currentTenant() === bootTenant) {
        clearTenantScopedUi();
        notice(err.message, true);
      }
    } finally {
      if (token === workspaceBootToken && currentTenant() === bootTenant) {
        workspaceBooting = false;
        setWorkspaceLocked(false);
      }
    }
  }

  if ($('tenant')) {
    $('tenant').addEventListener('change', run(async () => {
      if (!canLeave()) {
        $('tenant').value = activeTenant;
        return;
      }
      const next = ($('tenant').value || '').trim() || DEFAULT_TENANT;
      activeTenant = next;
      $('tenant').value = next;
      try {
        if (window.localStorage) window.localStorage.setItem(TENANT_KEY, next);
      } catch { /* storage blocked */ }
      await bootWorkspace(true);
    }));
  }

  window.addEventListener('beforeunload', e => {
    if (dirty || classificationDirty) {
      e.preventDefault();
      e.returnValue = '';
    }
  });

  setInterval(() => {
    if (task) showStatus().catch(err => notice(err.message, true));
  }, 5000);

  run(() => bootWorkspace(false))();
})();
