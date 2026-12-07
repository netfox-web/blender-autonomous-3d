'use strict';
(() => {
  const $ = (id) => document.getElementById(id);

  const DEFAULT_TENANT = 'sonaqueen-home';
  const PRESETS_URL = '/api/pages/render/studio-presets';
  const COMPILE_URL = '/api/pages/render/studio-compile';
  const MATERIAL_URL = '/api/pages/render/material-suggestions';
  const INTEL_URL = '/api/pages/render/recipe-intelligence';
  const RESEARCH_URL = '/api/pages/render/recipe-research/idle';

  const state = {
    selectedRecipeId: null,
    presetsLoaded: false,
  };

  let activeTenant = DEFAULT_TENANT;
  let pendingConfirm = null;
  let postLock = false;
  let listGeneration = 0;
  const autoKeys = new Map();

  function storedTenant() {
    try {
      return (localStorage.getItem('fox3d.tenant') || '').trim();
    } catch (e) {
      return '';
    }
  }

  function initTenant() {
    const el = $('rd-tenant');
    const typed = (el && el.value.trim()) || '';
    const stored = storedTenant();
    activeTenant = stored || typed || DEFAULT_TENANT;
  }

  function showStatus(msg, kind) {
    const el = $('rd-studio-status');
    if (!el) return;
    if (!msg) {
      el.hidden = true;
      el.textContent = '';
      el.classList.remove('error', 'blocked');
      return;
    }
    el.hidden = false;
    el.textContent = msg;
    el.classList.toggle('error', kind === true || kind === 'error');
    el.classList.toggle('blocked', kind === 'blocked');
  }

  function failureText(e) {
    const msg = (e && e.message) || String(e || '請求失敗');
    if ((e && e.network) || /Failed to fetch|NetworkError|Load failed/i.test(msg)) {
      return msg.indexOf('連線失敗') >= 0 ? msg : `連線失敗，請稍後再試：${msg}`;
    }
    return msg;
  }

  async function api(url, options = {}) {
    const { tenant, ...rest } = options;
    const headers = { ...(rest.headers || {}), 'X-Tenant-Id': tenant || activeTenant };
    if (rest.method && rest.method !== 'GET' && !(rest.body instanceof FormData)) {
      headers['Content-Type'] = 'application/json';
    }
    let res;
    try {
      res = await fetch(url, { ...rest, headers });
    } catch (e) {
      const err = new Error(`連線失敗，請稍後再試：${(e && e.message) || e}`);
      err.network = true;
      throw err;
    }
    let data = {};
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      data = await res.json().catch(() => ({}));
    } else if (!res.ok) {
      data = { detail: await res.text().catch(() => '請求失敗') };
    }
    if (!res.ok) {
      const detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data);
      const err = new Error(detail || `HTTP ${res.status}`);
      err.httpStatus = res.status;
      throw err;
    }
    return data;
  }

  function pretty(obj) {
    return JSON.stringify(obj, null, 2);
  }

  function recipeStatusClass(status) {
    const s = String(status || '').toUpperCase();
    if (s === 'PRODUCTION') return 'st-production';
    if (s === 'APPROVED') return 'st-approved';
    if (s === 'CANDIDATE') return 'st-candidate';
    if (s === 'EXPERIMENTAL') return 'st-experimental';
    if (s === 'MOCK') return 'st-mock';
    if (s === 'BLOCKED') return 'st-blocked';
    return 'st-partial';
  }

  function createStatusBadge(record) {
    const status = String((record && record.status) || 'UNKNOWN');
    const badge = document.createElement('span');
    badge.className = recipeStatusClass(status);
    badge.textContent = status;
    if (status === 'BLOCKED') {
      badge.title = String((record && record.blockedReason) || 'GPU 未閒置，未寫入');
    } else if (status === 'PRODUCTION') {
      badge.title = '系統正式 Recipe';
    } else if (status === 'EXPERIMENTAL') {
      badge.title = '實驗 Recipe';
    }
    return badge;
  }

  function isBlockedResearch(out) {
    return out && (out.status === 'BLOCKED' || out.truthLabel === 'BLOCKED');
  }

  function fillSelect(el, values, selected) {
    if (!el) return;
    el.textContent = '';
    (values || []).forEach((v) => {
      const opt = document.createElement('option');
      opt.value = v;
      opt.textContent = v;
      if (v === selected) opt.selected = true;
      el.appendChild(opt);
    });
  }

  async function loadPresets() {
    if (state.presetsLoaded) return;
    const data = await api(PRESETS_URL);
    fillSelect($('rd-studio-scene'), data.scenes, 'WHITE_STUDIO');
    fillSelect($('rd-studio-camera'), data.cameras, 'HERO_SHOT');
    fillSelect($('rd-studio-lighting'), data.lighting, 'SOFTBOX');
    state.presetsLoaded = true;
  }

  function cellText(value) {
    const td = document.createElement('td');
    td.textContent = value == null ? '' : String(value);
    return td;
  }

  function renderDetailMeta(record) {
    const meta = $('rd-studio-detail-meta');
    if (!meta) return;
    meta.textContent = '';
    if (!record || typeof record !== 'object') {
      meta.hidden = true;
      return;
    }
    meta.appendChild(createStatusBadge(record));
    const span = document.createElement('span');
    span.textContent = `${record.type || ''} · v${record.version || 1} · 成功率 ${Math.round((record.successRate || 0) * 100)}%`;
    meta.appendChild(span);
    meta.hidden = false;
  }

  function resetDetail() {
    state.selectedRecipeId = null;
    const empty = $('rd-studio-detail-empty');
    const detail = $('rd-studio-detail');
    const actions = $('rd-studio-detail-actions');
    if (empty) empty.hidden = false;
    if (detail) {
      detail.hidden = true;
      detail.textContent = '';
    }
    if (actions) actions.hidden = true;
    renderDetailMeta(null);
  }

  function showRecipeDetail(recipe) {
    state.selectedRecipeId = recipe && recipe.recipeId;
    const empty = $('rd-studio-detail-empty');
    const detail = $('rd-studio-detail');
    const actions = $('rd-studio-detail-actions');
    if (empty) empty.hidden = true;
    if (detail) {
      detail.hidden = false;
      detail.textContent = pretty(recipe);
    }
    const canPromote =
      recipe &&
      recipe.status !== 'PRODUCTION' &&
      String(recipe.tenantId || '') !== 'system';
    if (actions) actions.hidden = !canPromote;
    renderDetailMeta(recipe);
  }

  async function loadRecipes() {
    const gen = ++listGeneration;
    const loading = $('rd-studio-loading');
    const empty = $('rd-studio-empty');
    const err = $('rd-studio-error');
    const table = $('rd-studio-table');
    const body = $('rd-studio-body');
    if (loading) loading.hidden = false;
    if (empty) empty.hidden = true;
    if (err) {
      err.hidden = true;
      err.textContent = '';
    }
    if (table) table.hidden = true;
    if (body) body.textContent = '';

    try {
      const tenant = activeTenant;
      const items = [];
      let offset = 0;
      while (true) {
        const data = await api(`${INTEL_URL}?limit=100&offset=${offset}`, { tenant });
        if (gen !== listGeneration) return;
        const page = data.items || [];
        items.push(...page);
        offset += page.length;
        if (!page.length || offset >= data.total) break;
      }
      if (loading) loading.hidden = true;
      if (!items.length) {
        if (empty) empty.hidden = false;
        resetDetail();
        return;
      }
      if (table) table.hidden = false;
      items.forEach((recipe) => {
        const tr = document.createElement('tr');
        tr.dataset.recipeId = recipe.recipeId;
        tr.appendChild(cellText(recipe.recipeId));
        tr.appendChild(cellText(recipe.type));
        const statusTd = document.createElement('td');
        statusTd.appendChild(createStatusBadge(recipe));
        tr.appendChild(statusTd);
        tr.appendChild(cellText(recipe.usageCount));
        tr.appendChild(cellText(recipe.name || recipe.recipeId));
        tr.addEventListener('click', () => showRecipeDetail(recipe));
        body.appendChild(tr);
      });
    } catch (e) {
      if (gen !== listGeneration) return;
      if (loading) loading.hidden = true;
      if (err) {
        err.hidden = false;
        err.textContent = failureText(e);
      }
    }
  }

  function lockFields(fields, on) {
    (fields || []).forEach((el) => {
      if (!el) return;
      if (on) {
        if (!el.hasAttribute('data-rd-studio-lock')) {
          el.setAttribute('data-rd-studio-lock', el.disabled ? '1' : '0');
        }
        el.disabled = true;
      } else if (el.hasAttribute('data-rd-studio-lock')) {
        el.disabled = el.getAttribute('data-rd-studio-lock') === '1';
        el.removeAttribute('data-rd-studio-lock');
      }
    });
  }

  function fieldsOf(ids) {
    const out = [];
    (ids || []).forEach((id) => {
      const el = $(id);
      if (el && out.indexOf(el) < 0) out.push(el);
    });
    const tenantEl = $('rd-tenant');
    if (tenantEl && out.indexOf(tenantEl) < 0) out.push(tenantEl);
    return out;
  }

  function makeIdempotencyKey(scope, input) {
    const attemptKey = JSON.stringify([activeTenant, scope, input]);
    if (!autoKeys.has(attemptKey)) {
      const rand =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `sr-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
      autoKeys.set(attemptKey, rand);
    }
    return autoKeys.get(attemptKey);
  }

  function finishAttempt(tenant, scope, input, key) {
    const attemptKey = JSON.stringify([tenant, scope, input]);
    if (autoKeys.get(attemptKey) === key) autoKeys.delete(attemptKey);
  }

  function closeConfirm() {
    const dialog = $('rd-confirm-studio');
    if (dialog) {
      dialog.returnValue = '';
      if (dialog.open) dialog.close();
    }
    const p = pendingConfirm;
    pendingConfirm = null;
    if (!p) return null;
    lockFields(p.fields, false);
    if (p.returnFocus && typeof p.returnFocus.focus === 'function') {
      try {
        p.returnFocus.focus();
      } catch (e) {
        /* detached */
      }
    }
    return p;
  }

  async function withPostLock(triggers, confirmBtn, fn) {
    if (postLock) return;
    postLock = true;
    const list = (Array.isArray(triggers) ? triggers : [triggers]).filter(Boolean);
    list.forEach((el) => {
      el.disabled = true;
    });
    if (confirmBtn) confirmBtn.disabled = true;
    try {
      await fn();
    } finally {
      postLock = false;
      list.forEach((el) => {
        el.disabled = false;
      });
      if (confirmBtn) confirmBtn.disabled = false;
    }
  }

  function openConfirm(message, snapshot, fieldIds, trigger, onYes) {
    if (postLock || pendingConfirm) return;
    const dialog = $('rd-confirm-studio');
    if (!dialog) return;
    const fields = fieldsOf(fieldIds);
    $('rd-confirm-studio-text').textContent = message;
    $('rd-confirm-studio-snap').textContent = pretty({ tenant: activeTenant, ...snapshot });
    pendingConfirm = { snapshot, tenant: activeTenant, fields, trigger, returnFocus: document.activeElement, onYes };
    lockFields(fields, true);
    dialog.returnValue = '';
    dialog.showModal();
    const noBtn = $('rd-confirm-studio-no');
    if (noBtn) noBtn.focus();
  }

  function wireConfirmDialog() {
    const dialog = $('rd-confirm-studio');
    const yesBtn = $('rd-confirm-studio-yes');
    const noBtn = $('rd-confirm-studio-no');
    if (!dialog || !yesBtn || !noBtn) return;

    yesBtn.addEventListener('click', () => {
      const p = pendingConfirm;
      if (!p || postLock) return;
      const trigger = p.trigger;
      closeConfirm();
      withPostLock(trigger, yesBtn, () => p.onYes(p.snapshot, p.tenant));
    });

    noBtn.addEventListener('click', () => closeConfirm());

    dialog.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      closeConfirm();
    });

    dialog.addEventListener('close', () => {
      if (pendingConfirm) closeConfirm();
    });
  }

  function parseImagesInput(raw) {
    const text = (raw || '').trim();
    if (!text) return [];
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch (e) {
      throw new Error('images 須為 JSON 陣列');
    }
    if (!Array.isArray(parsed)) throw new Error('images 須為 JSON 陣列');
    return parsed;
  }

  function wireForms() {
    const compileForm = $('rd-form-studio-compile');
    const materialForm = $('rd-form-material');
    const researchForm = $('rd-form-research');
    const compileBtn = $('rd-studio-compile-submit');
    const materialBtn = $('rd-studio-material-submit');
    const researchBtn = $('rd-studio-research-submit');
    const promoteCandidate = $('rd-studio-promote-candidate');
    const promoteApproved = $('rd-studio-promote-approved');
    const recordUsage = $('rd-studio-record-usage');

    if (compileForm) {
      compileForm.addEventListener('submit', (ev) => {
        ev.preventDefault();
        const twinId = $('rd-studio-compile-twin').value.trim();
        const snapshot = {
          twinId,
          studio: $('rd-studio-scene').value,
          camera: $('rd-studio-camera').value,
          lighting: $('rd-studio-lighting').value,
        };
        openConfirm('確認編譯場景 DSL？', snapshot, ['rd-studio-compile-twin'], compileBtn, async (snap, tenant) => {
          showStatus('');
          try {
            const out = await api(COMPILE_URL, {
              method: 'POST',
              tenant,
              body: JSON.stringify(snap),
            });
            if (tenant !== activeTenant) return;
            const pre = $('rd-studio-compile-out');
            if (pre) {
              pre.hidden = false;
              pre.textContent = pretty(out);
            }
            showStatus('場景 DSL 編譯完成');
          } catch (e) {
            if (tenant !== activeTenant) return;
            showStatus(failureText(e), true);
          }
        });
      });
    }

    if (materialForm) {
      materialForm.addEventListener('submit', (ev) => {
        ev.preventDefault();
        let images = [];
        try {
          images = parseImagesInput($('rd-studio-images').value);
        } catch (e) {
          showStatus(failureText(e), true);
          return;
        }
        const twinId = $('rd-studio-material-twin').value.trim();
        let idem = $('rd-studio-material-idem').value.trim();
        if (!idem) idem = makeIdempotencyKey('material', { twinId, images });
        const snapshot = { twinId, images, idempotencyKey: idem };
        openConfirm('確認建立實驗材質 Recipe？', snapshot, ['rd-studio-material-twin', 'rd-studio-images', 'rd-studio-material-idem'], materialBtn, async (snap, tenant) => {
          showStatus('');
          try {
            const out = await api(MATERIAL_URL, {
              method: 'POST',
              tenant,
              body: JSON.stringify({ ...snap, metadata: {} }),
            });
            finishAttempt(tenant, 'material', { twinId: snap.twinId, images: snap.images }, snap.idempotencyKey);
            if (tenant !== activeTenant) return;
            if (out.overwroteTwin) {
              showStatus('錯誤：不得覆寫官方數位分身', true);
              return;
            }
            showStatus(`已建立實驗材質 Recipe：${out.recipeId || ''}`);
            await loadRecipes();
          } catch (e) {
            if (tenant !== activeTenant) return;
            showStatus(failureText(e), true);
          }
        });
      });
    }

    if (researchForm) {
      researchForm.addEventListener('submit', (ev) => {
        ev.preventDefault();
        const gpuIdle = $('rd-studio-gpu-idle').checked;
        let idem = $('rd-studio-research-idem').value.trim();
        if (!idem) idem = makeIdempotencyKey('research', { gpuIdle });
        const snapshot = { gpuIdle, idempotencyKey: idem };
        openConfirm('確認執行離線 Recipe 研究？', snapshot, ['rd-studio-gpu-idle', 'rd-studio-research-idem'], researchBtn, async (snap, tenant) => {
          showStatus('');
          try {
            const out = await api(RESEARCH_URL, {
              method: 'POST',
              tenant,
              body: JSON.stringify(snap),
            });
            finishAttempt(tenant, 'research', { gpuIdle: snap.gpuIdle }, snap.idempotencyKey);
            if (tenant !== activeTenant) return;
            if (isBlockedResearch(out)) {
              showStatus(`已封鎖：${out.blockedReason || 'GPU 未閒置'}`, 'blocked');
              return;
            }
            showStatus(`離線研究完成，建立 ${out.createdCount || 0} 筆 Recipe`);
            await loadRecipes();
          } catch (e) {
            if (tenant !== activeTenant) return;
            showStatus(failureText(e), true);
          }
        });
      });
    }

    async function promoteTo(toStatus) {
      const rid = state.selectedRecipeId;
      if (!rid) return;
      const snapshot = { recipeId: rid, to: toStatus };
      openConfirm(`確認晉升至 ${toStatus}？`, snapshot, [], toStatus === 'CANDIDATE' ? promoteCandidate : promoteApproved, async (snap, tenant) => {
        showStatus('');
        try {
          await api(`/api/pages/render/recipe-research/${encodeURIComponent(rid)}/promote`, {
            method: 'POST',
            tenant,
            body: JSON.stringify({ to: toStatus }),
          });
          if (tenant !== activeTenant) return;
          showStatus(`已晉升至 ${toStatus}`);
          await loadRecipes();
        } catch (e) {
          if (tenant !== activeTenant) return;
          showStatus(failureText(e), true);
        }
      });
    }

    if (promoteCandidate) {
      promoteCandidate.addEventListener('click', () => promoteTo('CANDIDATE'));
    }
    if (promoteApproved) {
      promoteApproved.addEventListener('click', () => promoteTo('APPROVED'));
    }

    if (recordUsage) {
      recordUsage.addEventListener('click', () => {
        const rid = state.selectedRecipeId;
        if (!rid) return;
        const idem = makeIdempotencyKey(`usage-${rid}`);
        const snapshot = { recipeId: rid, idempotencyKey: idem, success: true };
        openConfirm('確認記錄一次成功使用？', snapshot, [], recordUsage, async (snap, tenant) => {
          showStatus('');
          try {
            await api(`/api/pages/render/recipe-intelligence/${encodeURIComponent(rid)}/usage`, {
              method: 'POST',
              tenant,
              body: JSON.stringify({ idempotencyKey: idem, success: true }),
            });
            finishAttempt(tenant, `usage-${rid}`, undefined, idem);
            if (tenant !== activeTenant) return;
            showStatus('已記錄使用');
            await loadRecipes();
          } catch (e) {
            if (tenant !== activeTenant) return;
            showStatus(failureText(e), true);
          }
        });
      });
    }
  }

  function wireRefresh() {
    const btn = $('rd-studio-refresh');
    if (btn) btn.addEventListener('click', () => loadRecipes());
  }

  function init() {
    if (!$('studio-recipes')) return;
    initTenant();
    wireConfirmDialog();
    wireForms();
    wireRefresh();
    document.addEventListener('render-tenant-committed', (ev) => {
      const next = String(ev.detail || '').trim() || DEFAULT_TENANT;
      if (next === activeTenant) return;
      activeTenant = next;
      if (pendingConfirm) closeConfirm();
      listGeneration += 1;
      resetDetail();
      showStatus('');
      ['rd-studio-compile-twin', 'rd-studio-material-twin', 'rd-studio-images',
        'rd-studio-material-idem', 'rd-studio-research-idem'].forEach((id) => {
        const input = $(id);
        if (input) input.value = '';
      });
      const output = $('rd-studio-compile-out');
      if (output) { output.textContent = ''; output.hidden = true; }
      loadRecipes();
    });
    loadPresets()
      .then(() => loadRecipes())
      .catch((e) => showStatus(failureText(e), true));
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();