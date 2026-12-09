// Tenant outcome import, engineering rank, and substitution hints.
(function () {
  'use strict';

  var LOCK_IDS = [
    'po-tenant',
    'po-outcome-key',
    'po-outcome-source',
    'po-outcome-format',
    'po-outcome-text',
    'po-outcome-version',
    'po-outcome-release',
    'po-outcome-recipe',
    'po-outcome-window',
    'po-eng-portfolio',
    'po-sub-thickness',
    'po-sub-material',
  ];
  var ACTION_BUTTONS = ['po-outcome-submit', 'po-eng-rank', 'po-sub-submit', 'po-outcomes-ok', 'po-outcomes-cancel'];

  var OUTCOME_PAGE = 50;
  var epoch = 0;
  var inflight = false;
  var pending = null;
  var listGeneration = 0;
  var listBusy = false;
  var outcomeOffset = 0;
  var outcomeLimit = OUTCOME_PAGE;
  var outcomeHasPrev = false;
  var outcomeHasNext = false;

  function $(id) { return document.getElementById(id); }

  function tenant() {
    var el = $('po-tenant');
    var value = el && el.value ? el.value.trim() : '';
    return value || 'sonaqueen-home';
  }

  function line(parent, text) {
    var p = document.createElement('p');
    p.textContent = text;
    parent.appendChild(p);
    return p;
  }

  function setStatus(id, text, ok) {
    var el = $(id);
    if (!el) return;
    el.textContent = text || '';
    el.className = text ? ('po-banner' + (ok ? ' ok' : '')) : 'po-muted';
  }

  function dialogError(text) {
    var el = $('po-outcomes-dialog-error');
    if (!el) return;
    if (!text) {
      el.hidden = true;
      el.textContent = '';
      return;
    }
    el.hidden = false;
    el.textContent = text;
  }

  function lockFields() {
    LOCK_IDS.forEach(function (id) {
      var el = $(id);
      if (!el || el.dataset.poLocked === '1') return;
      el.dataset.poLocked = '1';
      el.dataset.poWasDisabled = el.disabled ? '1' : '0';
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
        el.dataset.poWasReadOnly = el.readOnly ? '1' : '0';
        el.readOnly = true;
      } else {
        el.disabled = true;
      }
    });
  }

  function unlockFields() {
    LOCK_IDS.forEach(function (id) {
      var el = $(id);
      if (!el || el.dataset.poLocked !== '1') return;
      delete el.dataset.poLocked;
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
        el.readOnly = el.dataset.poWasReadOnly === '1';
      } else {
        el.disabled = el.dataset.poWasDisabled === '1';
      }
    });
  }

  function setActionsDisabled(on) {
    ACTION_BUTTONS.forEach(function (id) {
      var el = $(id);
      if (el) el.disabled = on;
    });
  }

  function clearPanels() {
    ['po-outcome-list', 'po-eng-result', 'po-sub-result'].forEach(function (id) {
      var el = $(id);
      if (el) el.textContent = '';
    });
    setStatus('po-outcome-status', '', false);
    setStatus('po-eng-status', '', false);
    setStatus('po-sub-status', '', false);
    outcomeOffset = 0;
    outcomeLimit = OUTCOME_PAGE;
    outcomeHasPrev = false;
    outcomeHasNext = false;
    hidePager();
  }

  function pageCount(value) {
    var number = Number(value);
    if (!isFinite(number) || number < 0) return 0;
    return Math.floor(number);
  }

  function hidePager() {
    var pager = $('po-outcome-pager');
    if (pager) pager.hidden = true;
    var label = $('po-outcome-page');
    if (label) label.textContent = '';
  }

  function disablePager() {
    var prev = $('po-outcome-prev');
    var next = $('po-outcome-next');
    if (prev) prev.disabled = true;
    if (next) next.disabled = true;
  }

  function restorePagerButtons() {
    var prev = $('po-outcome-prev');
    var next = $('po-outcome-next');
    if (prev) prev.disabled = !outcomeHasPrev;
    if (next) next.disabled = !outcomeHasNext;
  }

  function noteOutcomeLoaded() {
    var el = $('po-outcome-status');
    if (!el) return;
    var text = el.textContent || '';
    if (text === '無法載入匯入結果' || text === '網路錯誤，請再試一次') setStatus('po-outcome-status', '', false);
  }

  function renderPager(data) {
    var pager = $('po-outcome-pager');
    var label = $('po-outcome-page');
    var prev = $('po-outcome-prev');
    var next = $('po-outcome-next');
    if (!pager || !label || !prev || !next) return;
    var total = pageCount(data && data.total);
    var offset = pageCount(data && data.offset);
    var limit = pageCount(data && data.limit) || OUTCOME_PAGE;
    var count = data && Array.isArray(data.items) ? data.items.length : 0;
    outcomeOffset = offset;
    outcomeLimit = limit;
    if (total <= 0 || count <= 0) {
      outcomeHasPrev = false;
      outcomeHasNext = false;
      hidePager();
      prev.disabled = true;
      next.disabled = true;
      return;
    }
    pager.hidden = false;
    label.textContent = '第 ' + (offset + 1) + '–' + (offset + count) + ' 筆，共 ' + total + ' 筆';
    outcomeHasPrev = offset > 0;
    outcomeHasNext = offset + count < total;
    prev.disabled = !outcomeHasPrev;
    next.disabled = !outcomeHasNext;
  }

  function detailText(body) {
    if (!body || typeof body.detail !== 'string' || !body.detail) return '送出失敗';
    return body.detail;
  }

  function unverified(record) {
    return !!record && record.market === 'MARKET_UNVERIFIED' && record.demandReal !== true;
  }

  function renderOutcomes(data) {
    var list = $('po-outcome-list');
    if (!list) return;
    list.textContent = '';
    if (!data || !unverified(data)) {
      setStatus('po-outcome-status', '結果清單無法顯示：市場或需求標記不正確', false);
      return;
    }
    var items = data.items || [];
    if (!items.length) {
      line(list, '尚無匯入結果。市場狀態 MARKET_UNVERIFIED。需求為估計值。');
      return;
    }
    items.forEach(function (rec) {
      var box = document.createElement('article');
      if (!unverified(rec)) {
        line(box, '此筆不是可顯示的成功匯入');
      } else {
        line(box, '匯入 ' + (rec.importId || '') + ' 來源 ' + (rec.source || '') + ' 市場狀態 MARKET_UNVERIFIED。需求為估計值。');
      }
      (rec.rows || []).forEach(function (row) {
        var lineage = row && row.lineage ? row.lineage : {};
        line(box, (row.skuId || '') + ' productVersion ' + (lineage.productVersion == null ? '' : lineage.productVersion) + ' window ' + (lineage.outcomeWindow || ''));
      });
      list.appendChild(box);
    });
  }

  function renderRank(data) {
    var box = $('po-eng-result');
    if (!box) return false;
    box.textContent = '';
    if (!unverified(data)) {
      setStatus('po-eng-status', '排名無法顯示為成功：市場或需求標記不正確', false);
      return false;
    }
    line(box, '市場狀態 MARKET_UNVERIFIED');
    line(box, '需求為估計值');
    var rows = data.ranked || [];
    if (!rows.length) {
      if (data.marketUsed) {
        setStatus('po-eng-status', '排名無法顯示為成功：沒有候選卻帶有市場分', false);
        return false;
      }
      line(box, 'rankSource ENGINEERING_MATERIAL_ONLY');
      setStatus('po-eng-status', '工程排名已完成。市場狀態 MARKET_UNVERIFIED。需求為估計值。', true);
      return true;
    }
    rows.forEach(function (row) {
      line(box, 'rankSource ' + (row.rankSource || ''));
      line(box, 'MARKET_UNVERIFIED');
      line(box, (row.kind || '') + ' ' + (row.productId == null ? '' : row.productId));
    });
    setStatus('po-eng-status', '工程排名已完成。市場狀態 MARKET_UNVERIFIED。需求為估計值。', true);
    return true;
  }

  function renderSubs(data) {
    var box = $('po-sub-result');
    if (!box) return false;
    box.textContent = '';
    if (!data || data.autoSwapForbidden !== true || !unverified(data)) {
      setStatus('po-sub-status', '替代料回應無效，未禁止自動換料', false);
      return false;
    }
    var need = data.need || {};
    line(box, '不可自動換料');
    line(box, '替代料 ' + (need.material || ''));
    line(box, '市場狀態 MARKET_UNVERIFIED');
    (data.alternatives || []).forEach(function (alt) {
      if (!alt || alt.reapprovalRequired !== true) return;
      line(box, (alt.material || '') + ' ' + (alt.snapshotId || '') + (alt.compatible ? ' 厚度相容' : ' 厚度不相容'));
    });
    setStatus('po-sub-status', '已列出替代料。不可自動換料。市場狀態 MARKET_UNVERIFIED。需求為估計值。', true);
    return true;
  }

  function outcomeHeaders(tenantId) {
    return { 'X-Tenant-Id': tenantId, Accept: 'application/json' };
  }

  function outcomeUrl(offset) {
    return '/api/pages/portfolio/outcomes?offset=' + encodeURIComponent(String(offset)) + '&limit=' + OUTCOME_PAGE;
  }

  function readOutcomeResponse(response) {
    return response.text().then(function (text) {
      var body = null;
      try { body = text ? JSON.parse(text) : null; } catch (err) { body = null; }
      return { ok: response.ok, body: body };
    });
  }

  function loadOutcomes(tenantId, token, offset, preferLatest) {
    var generation = ++listGeneration;
    var start = preferLatest ? 0 : pageCount(offset);
    var pageShown = false;
    listBusy = true;
    disablePager();

    function stale() {
      return token !== epoch || generation !== listGeneration;
    }

    function failLoad(message) {
      if (stale()) return;
      setStatus('po-outcome-status', message, false);
    }

    function showOutcomePage(body) {
      renderOutcomes(body);
      if (!unverified(body)) {
        hidePager();
        return;
      }
      noteOutcomeLoaded();
      renderPager(body);
      pageShown = true;
    }

    function choosePage(result) {
      if (stale()) return null;
      if (!result.ok || !result.body) {
        failLoad('無法載入匯入結果');
        return null;
      }
      if (!unverified(result.body)) {
        showOutcomePage(result.body);
        return null;
      }
      var total = pageCount(result.body.total);
      var limit = pageCount(result.body.limit) || OUTCOME_PAGE;
      var count = Array.isArray(result.body.items) ? result.body.items.length : 0;
      var last = total > 0 ? Math.floor((total - 1) / limit) * limit : 0;
      var jumpLatest = !!preferLatest && last !== start;
      var pastEnd = !preferLatest && start > 0 && count === 0 && total > 0 && last !== start;
      if (!jumpLatest && !pastEnd) {
        showOutcomePage(result.body);
        return null;
      }
      return last;
    }

    return fetch(outcomeUrl(start), { headers: outcomeHeaders(tenantId) })
      .then(readOutcomeResponse)
      .then(function (result) {
        var last = choosePage(result);
        if (last == null) return null;
        return fetch(outcomeUrl(last), { headers: outcomeHeaders(tenantId) }).then(readOutcomeResponse);
      })
      .then(function (page) {
        if (!page) return;
        if (stale()) return;
        if (!page.ok || !page.body) {
          failLoad('無法載入匯入結果');
          return;
        }
        showOutcomePage(page.body);
      })
      .catch(function () {
        failLoad('網路錯誤，請再試一次');
      })
      .then(function () {
        if (generation !== listGeneration) return;
        listBusy = false;
        if (!pageShown) restorePagerButtons();
      });
  }

  function openDialog(title, snapshot) {
    var dlg = $('po-outcomes-dialog');
    if (!dlg || inflight || (dlg.open)) return;
    pending = snapshot;
    $('po-outcomes-dialog-title').textContent = title;
    $('po-outcomes-snap').textContent = snapshot.summary;
    dialogError('');
    lockFields();
    if (typeof dlg.showModal !== 'function') {
      unlockFields();
      pending = null;
      setStatus('po-outcome-status', '此瀏覽器無法開啟確認視窗', false);
      return;
    }
    dlg.returnValue = '';
    dlg.showModal();
  }

  function outcomeSnapshot() {
    var snapshot = {
      kind: 'outcome',
      tenant: tenant(),
      idempotencyKey: ($('po-outcome-key').value || '').trim(),
      source: $('po-outcome-source').value,
      format: $('po-outcome-format').value,
      text: $('po-outcome-text').value,
      productVersion: ($('po-outcome-version').value || '').trim(),
      releaseId: ($('po-outcome-release').value || '').trim(),
      recipeId: ($('po-outcome-recipe').value || '').trim(),
      window: ($('po-outcome-window').value || '').trim(),
    };
    snapshot.summary = [
      'tenant=' + snapshot.tenant,
      'idempotencyKey=' + snapshot.idempotencyKey,
      'source=' + snapshot.source,
      'format=' + snapshot.format,
      'window=' + snapshot.window,
      'productVersion=' + snapshot.productVersion,
      'releaseId=' + snapshot.releaseId,
      'recipeId=' + snapshot.recipeId,
      'bytes=' + snapshot.text.length,
    ].join('\n');
    return snapshot;
  }

  function rankSnapshot() {
    var portfolioId = ($('po-eng-portfolio').value || '').trim();
    return {
      kind: 'rank',
      tenant: tenant(),
      portfolioId: portfolioId,
      summary: 'tenant=' + tenant() + '\nportfolioId=' + (portfolioId || '全部候選'),
    };
  }

  function subSnapshot() {
    return {
      kind: 'sub',
      tenant: tenant(),
      thickness: ($('po-sub-thickness').value || '').trim(),
      material: ($('po-sub-material').value || '').trim(),
      summary: 'tenant=' + tenant() + '\nthickness=' + ($('po-sub-thickness').value || '').trim() + '\nmaterial=' + ($('po-sub-material').value || '').trim(),
    };
  }

  function postJson(path, body, tenantId) {
    return fetch(path, {
      method: 'POST',
      headers: {
        'X-Tenant-Id': tenantId,
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
    }).then(function (response) {
      return response.text().then(function (text) {
        var parsed = null;
        try { parsed = text ? JSON.parse(text) : null; } catch (err) { parsed = null; }
        return { ok: response.ok, status: response.status, body: parsed };
      });
    });
  }

  function finishFlight(token, tenantId, preferLatest) {
    if (token !== epoch) {
      inflight = false;
      setActionsDisabled(false);
      return;
    }
    inflight = false;
    setActionsDisabled(false);
    unlockFields();
    var dlg = $('po-outcomes-dialog');
    if (dlg && dlg.open) dlg.close('ok');
    pending = null;
    loadOutcomes(tenantId, epoch, preferLatest ? 0 : outcomeOffset, !!preferLatest);
  }

  function failFlight(message) {
    inflight = false;
    setActionsDisabled(false);
    dialogError(message);
  }

  function sendPending() {
    if (inflight || !pending) return;
    var snapshot = pending;
    var token = epoch;
    inflight = true;
    setActionsDisabled(true);
    dialogError('');
    var request;
    if (snapshot.kind === 'outcome') {
      request = postJson('/api/pages/portfolio/outcomes', {
        idempotencyKey: snapshot.idempotencyKey,
        source: snapshot.source,
        format: snapshot.format,
        text: snapshot.text,
        productVersion: snapshot.productVersion,
        releaseId: snapshot.releaseId,
        recipeId: snapshot.recipeId,
        window: snapshot.window,
      }, snapshot.tenant);
    } else if (snapshot.kind === 'rank') {
      request = postJson('/api/pages/portfolio/rankings', {
        portfolioId: snapshot.portfolioId,
      }, snapshot.tenant);
    } else {
      request = postJson('/api/pages/portfolio/substitutions', {
        thickness: snapshot.thickness,
        material: snapshot.material,
      }, snapshot.tenant);
    }
    request.then(function (result) {
      if (token !== epoch) return;
      if (!result.ok) {
        failFlight(detailText(result.body));
        return;
      }
      if (snapshot.kind === 'outcome') {
        if (!unverified(result.body)) {
          failFlight('匯入結果無法顯示為成功：市場或需求標記不正確');
          return;
        }
        setStatus('po-outcome-status', '已匯入。市場狀態 MARKET_UNVERIFIED。需求為估計值。', true);
        finishFlight(token, snapshot.tenant, true);
        return;
      }
      if (snapshot.kind === 'rank') {
        if (!renderRank(result.body)) {
          failFlight('排名無法顯示為成功：市場或需求標記不正確');
          return;
        }
        finishFlight(token, snapshot.tenant, false);
        return;
      }
      if (!renderSubs(result.body)) {
        failFlight('替代料回應無效，未禁止自動換料');
        return;
      }
      finishFlight(token, snapshot.tenant, false);
    }).catch(function () {
      if (token !== epoch) {
        inflight = false;
        setActionsDisabled(false);
        return;
      }
      failFlight('網路錯誤，請再試一次');
    });
  }

  function wire() {
    var form = $('po-outcome-form');
    var rankForm = $('po-eng-form');
    var subForm = $('po-sub-form');
    var dlg = $('po-outcomes-dialog');
    if (!form || !rankForm || !subForm || !dlg) return;

    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (inflight) return;
      openDialog('確認匯入結果', outcomeSnapshot());
    });
    rankForm.addEventListener('submit', function (event) {
      event.preventDefault();
      if (inflight) return;
      openDialog('確認工程排名', rankSnapshot());
    });
    subForm.addEventListener('submit', function (event) {
      event.preventDefault();
      if (inflight) return;
      openDialog('確認替代料查詢', subSnapshot());
    });
    $('po-outcomes-cancel').addEventListener('click', function () {
      if (inflight) return;
      pending = null;
      unlockFields();
      dlg.close('cancel');
    });
    $('po-outcomes-ok').addEventListener('click', function () {
      if (inflight) return;
      sendPending();
    });
    dlg.addEventListener('cancel', function (event) {
      if (inflight) event.preventDefault();
    });
    dlg.addEventListener('close', function () {
      if (inflight) return;
      unlockFields();
      pending = null;
    });
    var prevBtn = $('po-outcome-prev');
    var nextBtn = $('po-outcome-next');
    if (prevBtn) {
      prevBtn.addEventListener('click', function () {
        if (inflight || listBusy || !outcomeHasPrev) return;
        loadOutcomes(tenant(), epoch, Math.max(0, outcomeOffset - outcomeLimit), false);
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener('click', function () {
        if (inflight || listBusy || !outcomeHasNext) return;
        loadOutcomes(tenant(), epoch, outcomeOffset + outcomeLimit, false);
      });
    }
    var tenantInput = $('po-tenant');
    if (tenantInput) {
      tenantInput.addEventListener('input', function () {
        epoch += 1;
        inflight = false;
        pending = null;
        setActionsDisabled(false);
        unlockFields();
        dialogError('');
        clearPanels();
        if (dlg.open) dlg.close('cancel');
        loadOutcomes(tenant(), epoch, 0, true);
      });
    }
    loadOutcomes(tenant(), epoch, 0, true);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
