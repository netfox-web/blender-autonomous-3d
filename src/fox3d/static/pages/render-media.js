'use strict';
(() => {
  const $ = (id) => document.getElementById(id);

  const DEFAULT_TENANT = 'sonaqueen-home';
  const MEDIA_PLANS_URL = '/api/pages/render/media-plans';
  const BLOCKED_MSG = '已封鎖：僅模擬環境允許執行，未呼叫算圖或產出檔案';

  const KIND_LABELS = {
    SYNTHETIC_DATASET: '合成資料集',
    AR_STUB: 'AR 佔位',
    ASSEMBLY_PLAN: '組裝順序計畫',
  };

  const state = {
    selectedPlanId: null,
  };

  let activeTenant = DEFAULT_TENANT;
  let pendingConfirm = null; // { snapshot, fields, trigger, returnFocus, onYes }
  let postLock = false;
  let listGeneration = 0;
  let detailGeneration = 0;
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
    // kind: falsy = normal, true / 'error' = error, 'blocked' = blocked gate.
    const el = $('rd-media-status');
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

  function tokenBad(v) {
    if (v == null || typeof v === 'boolean' || typeof v === 'object') return false;
    const s = String(v).trim().toUpperCase();
    return s === 'BLOCKED' || s === 'FAILED' || s.startsWith('BLOCKED_') || s.startsWith('FAILED_');
  }

  function truthCategory(record) {
    if (!record || typeof record !== 'object') return 'BLOCKED';
    if (
      tokenBad(record.status) ||
      tokenBad(record.truthLabel) ||
      tokenBad(record.label) ||
      String(record.error || '').startsWith('BLOCKED_')
    ) {
      return 'BLOCKED';
    }
    const label = String(record.truthLabel || record.status || '').trim().toUpperCase();
    if (label === 'MOCK') return 'MOCK';
    if (label === 'STUB') return 'STUB';
    if (label === 'PLAN') return 'PLAN';
    return 'UNKNOWN';
  }

  function isBlockedResult(record) {
    return truthCategory(record) === 'BLOCKED';
  }

  function createTruthBadge(record) {
    const cat = truthCategory(record);
    const badge = document.createElement('span');
    badge.dataset.truth = cat;
    if (cat === 'BLOCKED') {
      badge.className = 'st-blocked';
      badge.textContent = 'BLOCKED';
      badge.title = String(record && (record.blockedReason || record.error) || BLOCKED_MSG);
    } else if (cat === 'MOCK') {
      badge.className = 'st-mock';
      badge.textContent = 'MOCK';
      badge.title = '模擬合成資料輸出，非正式渲染';
    } else if (cat === 'STUB') {
      badge.className = 'st-stub';
      badge.textContent = 'STUB';
      badge.title = 'AR 佔位輸出（USDZ 預留）';
    } else if (cat === 'PLAN') {
      badge.className = 'st-plan';
      badge.textContent = 'PLAN';
      badge.title = '組裝順序計畫（不產生影片）';
    } else {
      badge.className = 'st-partial';
      badge.textContent = String((record && (record.truthLabel || record.status)) || 'UNKNOWN');
    }
    return badge;
  }

  function truthSummaryText(record) {
    const cat = truthCategory(record);
    const res = record && typeof record.result === 'object' && record.result ? record.result : {};
    if (cat === 'BLOCKED') {
      const reason = record && (record.blockedReason || record.error) ? String(record.blockedReason || record.error) : 'BLOCKED';
      return `${BLOCKED_MSG}（${reason}）`;
    }
    if (cat === 'MOCK') {
      const aid = res.manifestAssetId || (res.manifest && res.manifest.manifestAssetId) || '';
      return `合成資料模擬輸出（非正式渲染）${aid ? ` · manifest：${aid}` : ''}`;
    }
    if (cat === 'STUB') {
      const reserved = record.usdzReserved === true || res.usdzReserved === true ? '是' : '否';
      const aid = res.glbAssetId || '';
      return `AR 佔位匯出 · USDZ 預留：${reserved}${aid ? ` · GLB：${aid}` : ''}`;
    }
    if (cat === 'PLAN') {
      const steps = Array.isArray(res.assembly) ? res.assembly.length : 0;
      return `組裝順序計畫（不產生影片）· 步驟數：${steps}`;
    }
    return String((record && record.status) || '');
  }

  function renderDetailMeta(record) {
    const meta = $('rd-media-detail-meta');
    if (!meta) return;
    meta.textContent = '';
    if (!record || typeof record !== 'object') {
      meta.hidden = true;
      return;
    }
    meta.appendChild(createTruthBadge(record));
    const span = document.createElement('span');
    span.textContent = truthSummaryText(record);
    meta.appendChild(span);
    meta.hidden = false;
  }

  function resetDetail() {
    state.selectedPlanId = null;
    const empty = $('rd-media-detail-empty');
    const detail = $('rd-media-detail');
    if (empty) empty.hidden = false;
    if (detail) {
      detail.hidden = true;
      detail.textContent = '';
    }
    renderDetailMeta(null);
  }

  function cellText(value) {
    const td = document.createElement('td');
    td.textContent = value == null ? '' : String(value);
    return td;
  }

  function lockFields(fields, on) {
    (fields || []).forEach((el) => {
      if (!el) return;
      if (on) {
        if (!el.hasAttribute('data-rd-media-lock')) {
          el.setAttribute('data-rd-media-lock', el.disabled ? '1' : '0');
        }
        el.disabled = true;
      } else if (el.hasAttribute('data-rd-media-lock')) {
        el.disabled = el.getAttribute('data-rd-media-lock') === '1';
        el.removeAttribute('data-rd-media-lock');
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

  function makeIdempotencyKey(tenant, twinId, kind) {
    const attemptKey = JSON.stringify([tenant, twinId, kind]);
    if (!autoKeys.has(attemptKey)) {
      const rand =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `mp-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
      autoKeys.set(attemptKey, rand);
    }
    return { key: autoKeys.get(attemptKey), attemptKey };
  }

  function closeConfirm() {
    const p = pendingConfirm;
    pendingConfirm = null;
    if (!p) return null;
    const dialog = $('rd-confirm-media');
    if (dialog && dialog.open) {
      dialog.close();
    }
    lockFields(p.fields, false);
    if (p.returnFocus && typeof p.returnFocus.focus === 'function') {
      try {
        p.returnFocus.focus();
      } catch (e) {
        /* focus target detached */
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
    const dialog = $('rd-confirm-media');
    if (!dialog) return;
    const fields = fieldsOf(fieldIds);
    $('rd-confirm-media-text').textContent = message;
    $('rd-confirm-media-snap').textContent = pretty(snapshot);
    pendingConfirm = {
      snapshot,
      fields,
      trigger,
      returnFocus: document.activeElement,
      onYes,
    };
    lockFields(fields, true);
    dialog.returnValue = '';
    dialog.showModal();
    const noBtn = $('rd-confirm-media-no');
    if (noBtn) noBtn.focus();
  }

  function wireConfirmDialog() {
    const dialog = $('rd-confirm-media');
    const yesBtn = $('rd-confirm-media-yes');
    const noBtn = $('rd-confirm-media-no');
    if (!dialog || !yesBtn || !noBtn) return;

    yesBtn.addEventListener('click', () => {
      const p = pendingConfirm;
      if (!p || postLock) return;
      const trigger = p.trigger;
      closeConfirm();
      withPostLock(trigger, yesBtn, () => p.onYes(p.snapshot));
    });

    noBtn.addEventListener('click', () => {
      if (pendingConfirm && !postLock) closeConfirm();
    });

    dialog.addEventListener('cancel', (ev) => {
      if (postLock) {
        ev.preventDefault();
        return;
      }
      if (pendingConfirm) {
        ev.preventDefault();
        closeConfirm();
      }
    });

    dialog.addEventListener('close', () => {
      if (pendingConfirm) {
        const p = pendingConfirm;
        pendingConfirm = null;
        lockFields(p.fields, false);
      }
    });
  }

  async function loadMediaPlans() {
    const loading = $('rd-media-loading');
    const empty = $('rd-media-empty');
    const errEl = $('rd-media-error');
    const table = $('rd-media-table');
    if (!loading || !empty || !errEl || !table) return;

    const gen = ++listGeneration;
    const tenant = activeTenant;
    loading.hidden = false;
    empty.hidden = true;
    errEl.hidden = true;
    errEl.textContent = '';
    table.hidden = true;

    try {
      const data = await api(MEDIA_PLANS_URL, { tenant });
      if (gen !== listGeneration || tenant !== activeTenant) return;
      const items = Array.isArray(data.items) ? data.items : [];
      loading.hidden = true;
      if (!items.length) {
        empty.hidden = false;
        return;
      }
      const tbody = $('rd-media-body');
      tbody.textContent = '';
      items.forEach((plan) => {
        const tr = document.createElement('tr');
        if (plan.planId) tr.dataset.plan = String(plan.planId);
        if (plan.planId === state.selectedPlanId) tr.classList.add('sel');

        const tdId = document.createElement('td');
        const code = document.createElement('code');
        code.textContent = String(plan.planId || '').slice(0, 8);
        tdId.appendChild(code);

        const tdTwin = document.createElement('td');
        const twinCode = document.createElement('code');
        twinCode.textContent = String(plan.twinId || '').slice(0, 8);
        tdTwin.appendChild(twinCode);
        if (plan.sku) {
          tdTwin.appendChild(document.createTextNode(` (${String(plan.sku)})`));
        }

        const tdKind = cellText(plan.kind || '');
        const tdTruth = document.createElement('td');
        tdTruth.appendChild(createTruthBadge(plan));

        const tdTime = cellText(plan.createdAt ? String(plan.createdAt).slice(0, 19) : '');

        tr.appendChild(tdId);
        tr.appendChild(tdTwin);
        tr.appendChild(tdKind);
        tr.appendChild(tdTruth);
        tr.appendChild(tdTime);
        tr.addEventListener('click', () => {
          if (tr.dataset.plan) selectMediaPlan(tr.dataset.plan, false);
        });
        tbody.appendChild(tr);
      });
      table.hidden = false;
      if (state.selectedPlanId) {
        selectMediaPlan(state.selectedPlanId, true);
      }
    } catch (e) {
      if (gen !== listGeneration || tenant !== activeTenant) return;
      loading.hidden = true;
      errEl.hidden = false;
      errEl.textContent = failureText(e);
    }
  }

  async function selectMediaPlan(planId, quiet) {
    state.selectedPlanId = planId;
    document.querySelectorAll('#rd-media-body tr').forEach((r) => {
      r.classList.toggle('sel', r.dataset.plan === planId);
    });
    const empty = $('rd-media-detail-empty');
    const detail = $('rd-media-detail');
    if (empty) empty.hidden = true;
    if (detail) {
      detail.hidden = false;
      detail.textContent = '載入中…';
    }
    renderDetailMeta(null);

    const gen = ++detailGeneration;
    const tenant = activeTenant;
    try {
      const plan = await api(`${MEDIA_PLANS_URL}/${encodeURIComponent(planId)}`, { tenant });
      if (gen !== detailGeneration || tenant !== activeTenant) return;
      renderDetailMeta(plan);
      if (detail) detail.textContent = pretty(plan);
      if (!quiet) {
        if (isBlockedResult(plan)) {
          showStatus(truthSummaryText(plan), 'blocked');
        } else {
          showStatus(`已載入媒體計畫明細（${truthCategory(plan)}）。`);
        }
      }
    } catch (e) {
      if (gen !== detailGeneration || tenant !== activeTenant) return;
      const msg = failureText(e);
      if (detail) detail.textContent = msg;
      if (!quiet) showStatus(msg, true);
    }
  }

  function showPostOutcome(out) {
    const cat = truthCategory(out);
    const shortId = String((out && out.planId) || '').slice(0, 8);
    if (cat === 'BLOCKED') {
      const reason = String((out && (out.blockedReason || out.error)) || 'BLOCKED');
      showStatus(`媒體計畫已封鎖（BLOCKED）：${BLOCKED_MSG}（${reason}）`, 'blocked');
      return;
    }
    if (cat === 'MOCK') {
      showStatus(`已建立合成資料媒體計畫（MOCK 模擬輸出，非正式渲染），編號 ${shortId}`);
      return;
    }
    if (cat === 'STUB') {
      const reserved = out.usdzReserved === true || (out.result && out.result.usdzReserved === true) ? 'true' : 'false';
      showStatus(`已建立 AR 佔位媒體計畫（STUB；usdzReserved=${reserved}），編號 ${shortId}`);
      return;
    }
    if (cat === 'PLAN') {
      showStatus(`已建立組裝順序媒體計畫（PLAN；不產生影片），編號 ${shortId}`);
      return;
    }
    showStatus(`媒體計畫回傳未知狀態：${String((out && out.status) || 'UNKNOWN')}`, true);
  }

  function wireMediaForm() {
    const refreshBtn = $('rd-media-refresh');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', () => loadMediaPlans());
    }

    const form = $('rd-form-media');
    if (!form) return;

    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      if (postLock || pendingConfirm) return;

      const twinId = ($('rd-media-twin').value || '').trim();
      const kind = $('rd-media-kind').value;
      const rawIdem = ($('rd-media-idem').value || '').trim();

      if (!twinId) {
        showStatus('請先輸入或點選分身編號（twinId）。', true);
        return;
      }

      let idempotencyKey = rawIdem;
      let autoAttemptKey = null;
      if (!idempotencyKey) {
        const generated = makeIdempotencyKey(activeTenant, twinId, kind);
        idempotencyKey = generated.key;
        autoAttemptKey = generated.attemptKey;
      }

      const snapshot = {
        tenant: activeTenant,
        twinId,
        kind,
        idempotencyKey,
      };
      const kindLabel = KIND_LABELS[kind] || kind;
      const trigger = ev.submitter || $('rd-media-submit');

      openConfirm(
        `確定要建立「${kindLabel}（${kind}）」媒體計畫？分身：${twinId}（租戶：${activeTenant}；不含生成影片）`,
        snapshot,
        ['rd-media-twin', 'rd-media-kind', 'rd-media-idem', 'rd-media-submit'],
        trigger,
        async (snap) => {
          const detail = $('rd-media-detail');
          const empty = $('rd-media-detail-empty');
          if (empty) empty.hidden = true;
          if (detail) {
            detail.hidden = false;
            detail.textContent = '送出中…';
          }
          renderDetailMeta(null);

          try {
            const out = await api(MEDIA_PLANS_URL, {
              method: 'POST',
              tenant: snap.tenant,
              body: JSON.stringify({
                twinId: snap.twinId,
                kind: snap.kind,
                idempotencyKey: snap.idempotencyKey,
              }),
            });
            if (autoAttemptKey) {
              autoKeys.delete(autoAttemptKey);
            }
            if (snap.tenant !== activeTenant) return;
            renderDetailMeta(out);
            if (detail) detail.textContent = pretty(out);
            showPostOutcome(out);
            if (out.planId) {
              state.selectedPlanId = out.planId;
            }
            await loadMediaPlans();
          } catch (e) {
            if (snap.tenant !== activeTenant) return;
            const msg = failureText(e);
            if (detail) detail.textContent = msg;
            showStatus(msg, true);
          }
        },
      );
    });
  }

  function wirePageEvents() {
    document.addEventListener('render-tenant-committed', (ev) => {
      const next = String((ev && ev.detail) || '').trim() || DEFAULT_TENANT;
      const changed = next !== activeTenant;
      activeTenant = next;
      if (changed) {
        listGeneration += 1;
        detailGeneration += 1;
        const tbody = $('rd-media-body');
        if (tbody) tbody.textContent = '';
        const table = $('rd-media-table');
        if (table) table.hidden = true;
        resetDetail();
        showStatus('');
      }
      loadMediaPlans();
    });

    document.addEventListener('render-twin-selected', (ev) => {
      if (postLock || pendingConfirm) return;
      const detail = ev && ev.detail;
      if (!detail || !detail.twinId) return;
      if (detail.tenant && detail.tenant !== activeTenant) return;
      const input = $('rd-media-twin');
      if (input) input.value = String(detail.twinId);
    });
  }

  function init() {
    if (!$('media-plans')) return;
    initTenant();
    wireConfirmDialog();
    wireMediaForm();
    wirePageEvents();
    loadMediaPlans();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
