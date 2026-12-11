// /admin/readiness — scoped readiness, release, physical OS, commerce.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };

  function tenant() {
    var v = ($('rd-tenant') && $('rd-tenant').value.trim()) || 'sonaqueen-home';
    return v;
  }

  function headers(pinned) {
    return { 'X-Tenant-Id': pinned || tenant(), Accept: 'application/json', 'Content-Type': 'application/json' };
  }

  function showNotice(msg, err) {
    var n = $('rd-notice');
    if (!n) return;
    n.hidden = !msg;
    n.textContent = msg || '';
    n.classList.toggle('err', !!err);
  }

  function fmtJson(obj) {
    try { return JSON.stringify(obj, null, 2); } catch (e) { return String(obj); }
  }

  function api(method, path, body, pinnedTenant) {
    var opts = { method: method, headers: headers(pinnedTenant) };
    if (body !== undefined) opts.body = JSON.stringify(body);
    var call = fetch(path, opts).then(function (r) {
      return r.text().then(function (t) {
        var data;
        try { data = t ? JSON.parse(t) : {}; } catch (e) { data = { raw: t }; }
        if (data === null) data = {};
        return { ok: r.ok, status: r.status, data: data };
      });
    });
    if (method === 'GET') return call;  // loaders handle their own errors
    return call.catch(function (e) {
      showNotice('連線失敗，請稍後再試：' + ((e && e.message) || e), true);
      return { ok: false, status: 0, data: { error: '連線失敗', detail: String((e && e.message) || e) } };
    });
  }

  function labelTag(lbl) {
    if (!lbl) return '';
    var u = String(lbl).toUpperCase();
    if (u === 'MOCK' || u === 'BLOCKED' || u === 'PARTIAL' || u === 'REAL' || u.indexOf('CONFIG') >= 0 || u === 'IMPORTED' || u === 'LIVE_PROVIDER') {
      return 'lbl-' + u.replace(/[^A-Z_]/g, '_').replace(/CONFIG.*/, 'CONFIG_ESTIMATE');
    }
    return 'lbl-' + u;
  }

  function boolCell(v) {
    var span = document.createElement('span');
    span.className = 'rd-tag ' + (v ? 'yes' : 'no');
    span.textContent = v ? '就緒' : '未就緒';
    return span;
  }

  function buildTable(rows) {
    var table = document.createElement('table');
    table.className = 'rd-table';
    var thead = document.createElement('thead');
    var trh = document.createElement('tr');
    ['項目', '狀態', '說明'].forEach(function (h) {
      var th = document.createElement('th');
      th.textContent = h;
      trh.appendChild(th);
    });
    thead.appendChild(trh);
    table.appendChild(thead);
    var tb = document.createElement('tbody');
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      var td0 = document.createElement('td');
      td0.appendChild(document.createElement('code')).textContent = row.key;
      var td1 = document.createElement('td');
      if (row.label) {
        var tag = document.createElement('span');
        tag.className = 'rd-tag ' + labelTag(row.label);
        tag.textContent = row.label;
        td1.appendChild(tag);
        if (typeof row.ready === 'boolean' || row.kind === 'bool') td1.appendChild(document.createTextNode(' '));
        if (typeof row.ready === 'boolean' || row.kind === 'bool') {
          var value = row.kind === 'bool' ? row.value : row.ready;
          var restricted = /^(MOCK|PARTIAL|BLOCKED|CONFIG)/i.test(String(row.label));
          var sub = boolCell(value);
          if (value && restricted) { sub.className = 'rd-tag no'; sub.textContent = 'ready=true（非實機／量產就緒）'; }
          td1.appendChild(sub);
        }
      } else if (row.kind === 'bool' || typeof row.ready === 'boolean') td1.appendChild(boolCell(row.kind === 'bool' ? row.value : row.ready));
      else td1.textContent = row.value == null ? '—' : String(row.value);
      var td2 = document.createElement('td');
      td2.textContent = row.note || '';
      tr.appendChild(td0);
      tr.appendChild(td1);
      tr.appendChild(td2);
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    return table;
  }

  function overviewRows(data) {
    var labels = data.labels || {};
    var skip = { labels: 1, globalProductionReady: 1, humanApprovalGate: 1, liveMachineControl: 1 };
    var rows = [];
    Object.keys(data).forEach(function (k) {
      if (skip[k]) return;
      var v = data[k];
      if (typeof v === 'boolean') {
        var note = labels[k] ? '標籤：' + labels[k] : '';
        if (labels[k] === 'MOCK' || labels[k] === 'BLOCKED' || labels[k] === 'PARTIAL') {
          note += (note ? '；' : '') + '此項非實機就緒';
        }
        rows.push({ key: k, kind: 'bool', value: v, label: labels[k], note: note });
      } else if (v && typeof v === 'object' && !Array.isArray(v) && ('label' in v || 'ready' in v)) {
        rows.push({
          key: k,
          label: v.label,
          ready: v.ready,
          note: v.note || (v.label === 'MOCK' ? '模擬資料' : v.label === 'BLOCKED' ? '已封鎖' : ''),
        });
      }
    });
    rows.sort(function (a, b) { return a.key.localeCompare(b.key); });
    return rows;
  }

  var overviewGen = 0, kpiGen = 0, physicalGen = 0, entityGen = 0, lifestyleGen = 0;
  var reloadEntitiesAfterConfirm = false;

  function loadOverview() {
    var st = $('rd-overview-status');
    var wrap = $('rd-overview-table');
    var det = $('rd-overview-detail');
    if (!st) return;
    var gen = ++overviewGen, pinned = tenant();
    st.textContent = '載入中…';
    if (wrap) { wrap.hidden = true; wrap.textContent = ''; }
    if (det) det.hidden = true;
    api('GET', '/api/readiness', undefined, pinned).then(function (r) {
      if (gen !== overviewGen) return;
      if (!r.ok) {
        st.textContent = '載入失敗（HTTP ' + r.status + '）';
        return;
      }
      var d = r.data;
      st.textContent = d.globalProductionReady
        ? '警告：globalProductionReady 為 true（請確認是否誤標）'
        : '全域量產就緒：' + (d.globalProductionReady === false ? '否' : '未知') + ' · 人工核准閘門：' + (d.humanApprovalGate === true ? '開啟' : d.humanApprovalGate === false ? '關閉' : '未知');
      if (wrap) {
        wrap.appendChild(buildTable(overviewRows(d)));
        wrap.hidden = false;
      }
      if (det) {
        det.textContent = 'liveMachineControl=' + d.liveMachineControl;
        det.hidden = false;
      }
    }).catch(function (e) { if (gen === overviewGen) st.textContent = '載入失敗：' + e; });
  }

  function loadKpi() {
    var st = $('rd-kpi-status');
    var wrap = $('rd-kpi-table');
    if (!st) return;
    var gen = ++kpiGen, pinned = tenant();
    st.textContent = '載入中…';
    if (wrap) { wrap.hidden = true; wrap.textContent = ''; }
    api('GET', '/api/kpi', undefined, pinned).then(function (r) {
      if (gen !== kpiGen) return;
      if (!r.ok) {
        st.textContent = '載入失敗（HTTP ' + r.status + '）';
        return;
      }
      var d = r.data;
      st.textContent = 'liveMachineControl=' + d.liveMachineControl + ' · 核准過期筆數=' + (d.approvalStale == null ? '—' : d.approvalStale);
      var rows = [
        { key: 'availableRemnants', value: d.availableRemnants },
        { key: 'remnantReuseCount', value: d.remnantReuseCount },
        { key: 'trueScrap', value: d.trueScrap },
      ];
      var lbl = d.labels || {};
      Object.keys(lbl).forEach(function (cat) {
        (lbl[cat] || []).forEach(function (name) {
          rows.push({
            key: name,
            label: cat,
            note: cat === 'REAL' ? '工程可驗項目' : cat === 'MOCK' ? '模擬，不可當真' : cat === 'BLOCKED' ? '封鎖中' : '',
          });
        });
      });
      if (wrap) {
        wrap.appendChild(buildTable(rows));
        wrap.hidden = false;
      }
    }).catch(function (e) { if (gen === kpiGen) st.textContent = '載入失敗：' + e; });
  }

  function loadPhysicalEntities() {
    var sel = $('rd-phys-entity-select');
    var inp = $('rd-phys-entity');
    var hint = $('rd-phys-entity-hint');
    if (!sel) return;
    var curTenant = tenant(), gen = ++entityGen;
    sel.textContent = '';
    if (hint) hint.textContent = '載入中…';
    Promise.all([
      api('GET', '/api/packaging/structures', undefined, curTenant).catch(function () { return { ok: false, data: {} }; }),
      api('GET', '/api/acrylic/products', undefined, curTenant).catch(function () { return { ok: false, data: {} }; }),
      api('GET', '/api/retail/fixtures', undefined, curTenant).catch(function () { return { ok: false, data: {} }; }),
      api('GET', '/api/kd/candidates', undefined, curTenant).catch(function () { return { ok: false, data: {} }; }),
    ]).then(function (res) {
      if (gen !== entityGen || tenant() !== curTenant) return;
      if (postBusy || activeConfirm) { reloadEntitiesAfterConfirm = true; return; }
      var failed = res.some(function (r) { return !r.ok; });
      var entries = [];
      var pkgItems = (res[0] && res[0].ok && res[0].data && res[0].data.items) || [];
      pkgItems.forEach(function (it) {
        var id = it && it.packageId;
        if (id) entries.push({ id: String(id), kind: 'packaging', label: '[包裝] ' + id + ' (' + (it.family || it.template || 'PKG') + ')' });
      });
      var acrItems = (res[1] && res[1].ok && res[1].data && res[1].data.items) || [];
      acrItems.forEach(function (it) {
        var id = it && it.productId;
        if (id) entries.push({ id: String(id), kind: 'acrylic', label: '[壓克力] ' + id + ' (' + (it.kind || 'ACRYLIC') + ')' });
      });
      var retItems = (res[2] && res[2].ok && res[2].data && res[2].data.items) || [];
      retItems.forEach(function (it) {
        var id = it && it.fixtureId;
        if (id) entries.push({ id: String(id), kind: 'retail', label: '[陳列架] ' + id + ' (' + (it.family || 'RETAIL') + ')' });
      });
      var kdItems = (res[3] && res[3].ok && res[3].data && res[3].data.items) || [];
      kdItems.forEach(function (it) {
        var spec = (it && it.spec) || {};
        var id = (it && it.productId) || spec.productId || (it && it.candidateId);
        var kind = spec.kind || (it && it.kind) || 'KD';
        if (id) entries.push({ id: String(id), kind: 'kd', label: '[KD] ' + id + ' (' + kind + ')' });
      });
      var prevVal = inp ? inp.value.trim() : '';
      sel.textContent = '';
      var placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = entries.length
        ? '— 請選擇已建立之商品／實體（共 ' + entries.length + ' 筆）—'
        : '— 此租戶尚無已建立商品（請先建立或手動輸入 ID）—';
      sel.appendChild(placeholder);
      var matched = false;
      entries.forEach(function (row) {
        var opt = document.createElement('option');
        opt.value = row.id;
        opt.setAttribute('data-kind', row.kind);
        opt.textContent = row.label;
        if (prevVal && row.id === prevVal) matched = true;
        sel.appendChild(opt);
      });
      if (matched) {
        sel.value = prevVal;
      } else if (inp && inp.getAttribute('data-from-select') === '1') {
        inp.value = '';
        inp.removeAttribute('data-from-select');
      }
      if (hint) {
        hint.textContent = failed ? '部分或全部實體載入失敗，請重新載入。' : entries.length
          ? '已載入此租戶 ' + entries.length + ' 筆商品，可由下拉選單選擇或直接輸入實體 ID。'
          : '目前租戶尚無已建立商品；請先至對應工作台建立包裝／壓克力／陳列架／KD 商品，或輸入有效實體 ID。';
      }
    });
  }

  function loadPhysical() {
    var st = $('rd-phys-status');
    var fam = $('rd-families-table');
    var ready = $('rd-phys-ready-table');
    loadPhysicalEntities();
    if (!st) return;
    var gen = ++physicalGen, pinned = tenant();
    st.textContent = '載入中…';
    if (fam) { fam.hidden = true; fam.textContent = ''; }
    if (ready) { ready.hidden = true; ready.textContent = ''; }
    Promise.all([
      api('GET', '/api/physical-os/families', undefined, pinned),
      api('GET', '/api/physical-os/readiness', undefined, pinned),
    ]).then(function (res) {
      if (gen !== physicalGen) return;
      var fr = res[0];
      var rr = res[1];
      if (!fr.ok || !rr.ok) {
        st.textContent = '載入失敗';
        return;
      }
      var items = fr.data.items || [];
      st.textContent = '產品家族 ' + items.length + ' 筆 · 全域量產就緒：' + (rr.data.globalProductionReady === true ? '是（請留意）' : rr.data.globalProductionReady === false ? '否' : '未知');
      if (fam) {
        var rows = items.map(function (it) {
          return {
            key: it && (it.name || it.id || it.family) || '—',
            kind: it && typeof it.ready === 'boolean' ? 'bool' : '',
            value: it && it.ready,
            label: it && (it.label || it.truthLabel),
            note: (it && it.summary) || (it && it.description) || '',
          };
        });
        if (!rows.length) rows.push({ key: '（無資料）', value: null, note: '' });
        fam.appendChild(buildTable(rows));
        fam.hidden = false;
      }
      if (ready) {
        ready.appendChild(buildTable(overviewRows(rr.data)));
        ready.hidden = false;
      }
    }).catch(function (e) { if (gen === physicalGen) st.textContent = '載入失敗：' + e; });
  }


  // Outcome helper shared with the render page: HTTP non-2xx, status/label/truthLabel
  // of BLOCKED or FAILED, a BLOCKED_ error, or any safety check veto=true is a failure.
  // /api/evidence/verify stays HTTP 200 and puts a failed bundle in ok:false plus errors[].
  function tokenBad(v) {
    if (v == null || typeof v === 'boolean' || typeof v === 'object') return false;
    var s = String(v).trim().toUpperCase();
    return s === 'BLOCKED' || s === 'FAILED' || s.indexOf('BLOCKED_') === 0 || s.indexOf('FAILED_') === 0;
  }

  function checksHaveVeto(out) {
    if (!out || typeof out !== 'object') return false;
    var lists = [];
    if (Array.isArray(out.checks)) lists.push(out.checks);
    if (out.safety && Array.isArray(out.safety.checks)) lists.push(out.safety.checks);
    for (var i = 0; i < lists.length; i++) {
      var list = lists[i];
      for (var j = 0; j < list.length; j++) {
        if (list[j] && list[j].veto === true) return true;
      }
    }
    return false;
  }

  function isBlockedResult(out) {
    if (!out || typeof out !== 'object') return false;
    if (typeof out.status === 'number') {
      if (out.status < 200 || out.status >= 300) return true;
      return isBlockedResult(out.data);
    }
    var job = out.job && typeof out.job === 'object' ? out.job : null;
    return (
      out.ok === false ||
      out.status === 'blocked' ||
      tokenBad(out.status) ||
      tokenBad(out.label) ||
      tokenBad(out.truthLabel) ||
      String(out.error || '').indexOf('BLOCKED_') === 0 ||
      out.veto === true ||
      checksHaveVeto(out) ||
      Boolean(job && (
        job.status === 'blocked' ||
        tokenBad(job.status) ||
        tokenBad(job.label) ||
        tokenBad(job.truthLabel) ||
        String(job.error || '').indexOf('BLOCKED_') === 0
      ))
    );
  }

  function validationReasons(out) {
    var reasons = [];
    var errs = out && out.errors;
    if (!Array.isArray(errs)) return reasons;
    for (var i = 0; i < errs.length; i++) {
      if (errs[i] == null) continue;
      var text = String(errs[i]).trim();
      if (text) reasons.push(text);
    }
    return reasons;
  }

  function blockedMessage(label, out) {
    if (out && out.ok === false) {
      var reasons = validationReasons(out);
      return label + '：驗證失敗' + (reasons.length ? '（' + reasons.join('、') + '）' : '');
    }
    var code = (out && (out.error || out.status || out.label || out.truthLabel)) || '';
    if (out && (out.veto === true || checksHaveVeto(out))) return label + '：已阻擋（安全檢查未通過）';
    var mark = String((out && (out.label || out.truthLabel || out.status)) || '');
    var up = mark.toUpperCase();
    if (up === 'FAILED' || up.indexOf('FAILED_') === 0) return label + '：失敗' + (code ? '（' + code + '）' : '');
    return label + '：已阻擋' + (code ? '（' + code + '）' : '');
  }

  // Snapshot is taken when the confirm box opens. Inputs (including tenant) stay
  // locked until confirm or cancel; the POST sends the snapshot, not a later read.
  // Only one confirm box may be open. A second box used to unlock the shared tenant
  // field on cancel while the first box still posted the tenant it snapshotted.
  var postBusy = false;
  var activeConfirm = null;

  function readFields(ids) {
    var raw = {};
    ids.forEach(function (id) {
      var el = $(id);
      if (!el) return;
      raw[id] = el.type === 'checkbox' ? !!el.checked : el.value;
    });
    return raw;
  }

  function lockIds(ids, on) {
    var els = [];
    ids.forEach(function (id) {
      var el = $(id);
      if (el && els.indexOf(el) < 0) els.push(el);
    });
    var tenantEl = $('rd-tenant');
    if (tenantEl && els.indexOf(tenantEl) < 0) els.push(tenantEl);
    els.forEach(function (el) {
      if (on) {
        if (!el.hasAttribute('data-rd-lock')) el.setAttribute('data-rd-lock', el.disabled ? '1' : '0');
        el.disabled = true;
      } else if (el.hasAttribute('data-rd-lock')) {
        el.disabled = el.getAttribute('data-rd-lock') === '1';
        el.removeAttribute('data-rd-lock');
      }
    });
  }

  function showOut(id, r, label) {
    var out = $(id);
    if (!out || !r) return;
    out.hidden = false;
    out.textContent = 'HTTP ' + r.status + '\n' + fmtJson(r.data);
    if (r.status === 0 || (r.data && r.data.error === '連線失敗')) {
      showNotice('連線失敗，請稍後再試：' + ((r.data && r.data.detail) || ''), true);
      return;
    }
    if (!r.ok || isBlockedResult(r) || isBlockedResult(r.data)) {
      if (!r.ok) showNotice('操作失敗（HTTP ' + r.status + '）', true);
      else showNotice(blockedMessage(label || '操作', r.data), true);
      return;
    }
    showNotice('操作完成（HTTP ' + r.status + '）', false);
  }

  function bindPost(cfg) {
    var run = $(cfg.run);
    var box = $(cfg.box);
    var ok = $(cfg.ok);
    var cancel = $(cfg.cancel);
    if (!run || !box || !ok || !cancel) return;
    var snapEl = cfg.snap ? $(cfg.snap) : null;
    var textEl = cfg.text ? $(cfg.text) : null;
    var held = null;

    run.addEventListener('click', function () {
      if (postBusy || held || activeConfirm) return;
      var raw = readFields(cfg.fields);
      raw.tenant = tenant();
      var body;
      try { body = cfg.build(raw); } catch (e) { return; }
      var summaryText = cfg.summary(body, raw);
      var snapText = JSON.stringify({ tenant: raw.tenant, body: body }, null, 2);
      held = { tenant: raw.tenant, body: body, raw: raw };
      activeConfirm = box;
      if (textEl) textEl.textContent = summaryText;
      if (snapEl) snapEl.textContent = snapText;
      lockIds(cfg.fields, true);
      box.hidden = false;
    });
    cancel.addEventListener('click', function () {
      if (postBusy || activeConfirm !== box) return;
      held = null;
      activeConfirm = null;
      box.hidden = true;
      lockIds(cfg.fields, false);
      if (reloadEntitiesAfterConfirm) { reloadEntitiesAfterConfirm = false; loadPhysicalEntities(); }
    });
    ok.addEventListener('click', function () {
      if (!held || postBusy || activeConfirm !== box) return;
      var shot = held;
      held = null;
      activeConfirm = null;
      box.hidden = true;
      postBusy = true;
      run.disabled = true;
      ok.disabled = true;
      var finish = function () {
        postBusy = false;
        lockIds(cfg.fields, false);
        if (reloadEntitiesAfterConfirm) { reloadEntitiesAfterConfirm = false; loadPhysicalEntities(); }
        run.disabled = false;
        ok.disabled = false;
      };
      var request;
      try {
        request = api('POST', cfg.path, shot.body, shot.tenant);
      } catch (e) {
        showNotice('操作失敗：' + ((e && e.message) || e), true);
        finish();
        return;
      }
      request.then(function (r) {
        showOut(cfg.out, r, cfg.label);
        if (cfg.after && r && r.ok && !isBlockedResult(r) && !isBlockedResult(r.data)) cfg.after();
      }).finally(finish);
    });
  }

  function parseJson(text, fieldName) {
    try {
      return JSON.parse(text || '{}');
    } catch (e) {
      showNotice(fieldName + ' JSON 格式錯誤', true);
      throw e;
    }
  }

  var historyOffset = 0;
  var historyLimit = 20;
  var historyGen = 0;
  var snapOffset = 0;
  var snapLimit = 20;
  var snapGen = 0;

  function qs(params) {
    var parts = [];
    Object.keys(params).forEach(function (key) {
      var value = params[key];
      if (value === undefined || value === null || value === '') return;
      parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(String(value)));
    });
    return parts.length ? ('?' + parts.join('&')) : '';
  }

  function releaseVerdict(item) {
    var decision = item && item.decision != null ? String(item.decision) : '';
    var state = item && item.state != null ? String(item.state) : '';
    var stale = !!(item && (item.stale === true || decision === 'STALE' || state === 'STALE'));
    var blocked = !!(item && (item.blocked === true || decision === 'BLOCKED' || state === 'BLOCKED'));
    if (stale) return { text: '已過期', cls: 'no', code: 'stale' };
    if (blocked) return { text: '已封鎖', cls: 'lbl-BLOCKED', code: 'blocked' };
    var approved = decision === 'APPROVED_FOR_EXPORT' || state === 'APPROVED_FOR_EXPORT';
    if (approved && item && item.released === false) return { text: '未放行', cls: 'no', code: 'open' };
    if (approved) return { text: '已放行', cls: 'yes', code: 'released' };
    return { text: state || decision || '未放行', cls: 'no', code: 'open' };
  }

  function cellText(tr, text) {
    var td = document.createElement('td');
    td.textContent = text == null || text === '' ? '—' : String(text);
    tr.appendChild(td);
  }

  function cellVerdict(tr, item) {
    var td = document.createElement('td');
    var verdict = releaseVerdict(item);
    var tag = document.createElement('span');
    tag.className = 'rd-tag rd-verdict ' + verdict.cls;
    tag.setAttribute('data-verdict', verdict.code);
    tag.textContent = verdict.text;
    td.appendChild(tag);
    tr.appendChild(td);
  }

  function fillTable(wrap, headers, records, fillRow) {
    if (!wrap) return;
    wrap.textContent = '';
    if (!records.length) {
      wrap.hidden = true;
      return;
    }
    var table = document.createElement('table');
    table.className = 'rd-table';
    var thead = document.createElement('thead');
    var hr = document.createElement('tr');
    headers.forEach(function (label) {
      var th = document.createElement('th');
      th.textContent = label;
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tb = document.createElement('tbody');
    records.forEach(function (rec) {
      var tr = document.createElement('tr');
      fillRow(tr, rec);
      tb.appendChild(tr);
    });
    table.appendChild(tb);
    wrap.appendChild(table);
    wrap.hidden = false;
  }

  function pageStatus(total, offset, count, emptyText) {
    if (!total) return emptyText;
    if (!count) return '共 ' + total + ' 筆，本頁沒有資料';
    return '共 ' + total + ' 筆，本頁 ' + (offset + 1) + '–' + (offset + count);
  }

  function setPager(prevId, nextId, offset, hasMore) {
    var prev = $(prevId);
    var next = $(nextId);
    if (prev) prev.disabled = offset <= 0;
    if (next) next.disabled = !hasMore;
  }

  function loadHistory() {
    var st = $('rd-history-status');
    var apSt = $('rd-approvals-status');
    if (!st && !apSt) return;
    var gen = ++historyGen;
    var pinned = tenant();
    var entityId = ($('rd-history-entity') && $('rd-history-entity').value.trim()) || '';
    fillTable($('rd-history-table'), [], [], function () {});
    fillTable($('rd-approvals-table'), [], [], function () {});
    if (st) st.textContent = '載入中…';
    if (apSt) apSt.textContent = '載入中…';
    setPager('rd-history-prev', 'rd-history-next', 0, false);
    var eventsPath = '/api/release/events' + qs({
      entityId: entityId, limit: historyLimit, offset: historyOffset,
    });
    Promise.all([
      api('GET', eventsPath, undefined, pinned),
      api('GET', '/api/release/approvals', undefined, pinned),
    ]).then(function (pair) {
      if (gen !== historyGen) return;
      var events = pair[0];
      var approvals = pair[1];
      if (!events || !events.ok) {
        if (st) st.textContent = '載入失敗（HTTP ' + ((events && events.status) || 0) + '）';
        fillTable($('rd-history-table'), [], [], function () {});
      } else {
        var rows = (events.data && events.data.items) || [];
        if (st) st.textContent = pageStatus(events.data.total || 0, events.data.offset || 0, rows.length, '此租戶尚無放行事件');
        fillTable($('rd-history-table'), ['實體 ID', '決策', '判定', '時間', '操作者'], rows, function (tr, rec) {
          cellText(tr, rec.entityId);
          cellText(tr, rec.decision || rec.state);
          cellVerdict(tr, rec);
          cellText(tr, rec.approvedAt);
          cellText(tr, rec.actor);
        });
        historyOffset = events.data.offset || 0;
        setPager('rd-history-prev', 'rd-history-next', historyOffset, !!events.data.hasMore);
      }
      if (!approvals || !approvals.ok) {
        if (apSt) apSt.textContent = '載入失敗（HTTP ' + ((approvals && approvals.status) || 0) + '）';
        fillTable($('rd-approvals-table'), [], [], function () {});
        return;
      }
      var approvalRows = (approvals.data && approvals.data.items) || [];
      if (apSt) apSt.textContent = approvalRows.length ? ('共 ' + approvalRows.length + ' 筆核准') : '此租戶尚無核准紀錄';
      fillTable($('rd-approvals-table'), ['實體 ID', '狀態', '判定', '時間', '操作者'], approvalRows, function (tr, rec) {
        cellText(tr, rec.entityId);
        cellText(tr, rec.state || rec.decision);
        cellVerdict(tr, rec);
        cellText(tr, rec.approvedAt);
        cellText(tr, rec.actor);
      });
    }).catch(function (e) {
      if (gen !== historyGen) return;
      fillTable($('rd-history-table'), [], [], function () {});
      fillTable($('rd-approvals-table'), [], [], function () {});
      if (st) st.textContent = '載入失敗：' + ((e && e.message) || e);
      if (apSt) apSt.textContent = '載入失敗：' + ((e && e.message) || e);
    });
  }

  function loadSnapshots() {
    var st = $('rd-snap-status');
    if (!st) return;
    var gen = ++snapGen;
    var pinned = tenant();
    var at = ($('rd-snap-at') && $('rd-snap-at').value.trim()) || '';
    fillTable($('rd-snap-table'), [], [], function () {});
    st.textContent = '載入中…';
    setPager('rd-snap-prev', 'rd-snap-next', 0, false);
    var path = '/api/commerce/snapshots' + qs({ at: at, limit: snapLimit, offset: snapOffset });
    api('GET', path, undefined, pinned).then(function (r) {
      if (gen !== snapGen) return;
      if (!r || !r.ok) {
        st.textContent = '載入失敗（HTTP ' + ((r && r.status) || 0) + '）';
        fillTable($('rd-snap-table'), [], [], function () {});
        return;
      }
      var rows = (r.data && r.data.items) || [];
      st.textContent = pageStatus(r.data.total || 0, r.data.offset || 0, rows.length, '此租戶目前沒有有效快照');
      fillTable($('rd-snap-table'), ['種類', '快照 ID', '來源', '生效', '到期', '匯入時間'], rows, function (tr, rec) {
        cellText(tr, rec.kind);
        cellText(tr, rec.snapshotId);
        cellText(tr, rec.source);
        cellText(tr, rec.effectiveAt);
        cellText(tr, rec.expiresAt);
        cellText(tr, rec.importedAt);
      });
      snapOffset = r.data.offset || 0;
      setPager('rd-snap-prev', 'rd-snap-next', snapOffset, !!r.data.hasMore);
    }).catch(function (e) {
      if (gen !== snapGen) return;
      fillTable($('rd-snap-table'), [], [], function () {});
      st.textContent = '載入失敗：' + ((e && e.message) || e);
    });
  }

  function focusHash() {
    var id = '';
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }
    if (!id) return;
    var el = document.getElementById(id);
    if (el) el.scrollIntoView({ block: 'start' });
  }

  function loadLifestyle() {
    var pinned = tenant(), gen = ++lifestyleGen;
    $('lf-list').textContent = '';
    $('lf-status').textContent = '載入中…';
    api('GET', '/api/readiness/lifestyle-fixtures/requests', undefined, pinned).then(function (r) {
      if (gen !== lifestyleGen || pinned !== tenant()) return;
      var list = $('lf-list'); list.textContent = '';
      if (!r.ok) { $('lf-status').textContent = '載入失敗'; return; }
      $('lf-status').textContent = (r.data.items || []).length ? '' : '此租戶尚無資料';
      (r.data.items || []).forEach(function (item) {
        var li = document.createElement('li');
        li.textContent = item.briefId + ' · ' + item.status + ' · QA: ' + item.qaStatus + ' · ' + item.truthLabel;
        list.appendChild(li);
      });
    }).catch(function () { if (gen === lifestyleGen && pinned === tenant()) $('lf-status').textContent = '載入失敗：網路錯誤'; });
  }

  function boot() {
    var submit = $('lf-submit');
    if (submit) submit.addEventListener('click', function () {
      if (submit.disabled) return;
      var pinned = tenant();
      var body = {renderPackId: $('lf-pack').value.trim(), briefId: $('lf-brief').value, idempotencyKey: $('lf-key').value.trim()};
      submit.disabled = true;
      $('lf-status').textContent = '處理中…';
      api('POST', '/api/readiness/lifestyle-fixtures/requests', body, pinned).then(function (r) {
        if (pinned !== tenant()) return;
        $('lf-status').textContent = r.ok ? (r.data.status + ' · QA: ' + r.data.qaStatus + ' · ' + r.data.truthLabel) : '操作失敗（HTTP ' + r.status + '）';
        if (r.ok && pinned === tenant()) loadLifestyle();
      }).catch(function () { $('lf-status').textContent = '操作失敗：網路錯誤'; }).finally(function () { submit.disabled = false; });
    });
    try {
      var t = localStorage.getItem('fox3d.tenant');
      if (t && $('rd-tenant')) $('rd-tenant').value = t;
    } catch (e) { /* storage blocked */ }
    if ($('rd-tenant')) {
      $('rd-tenant').addEventListener('change', function (e) {
        try { localStorage.setItem('fox3d.tenant', e.target.value.trim()); } catch (x) { /* */ }
        showNotice('', false);
        ['rd-evidence-out', 'rd-rel-out', 'rd-safe-out', 'rd-phys-out', 'rd-com-out'].forEach(function (id) {
          var out = $(id); if (out) { out.textContent = ''; out.hidden = true; }
        });
        var physInput = $('rd-phys-entity');
        if (physInput) { physInput.value = ''; physInput.removeAttribute('data-from-select'); }
        loadLifestyle();
        loadOverview();
        loadKpi();
        loadPhysical();
        historyOffset = 0;
        snapOffset = 0;
        loadHistory();
        loadSnapshots();
      });
    }
    loadLifestyle();
    var reloadBtn = $('rd-reload-overview');
    if (reloadBtn) reloadBtn.addEventListener('click', loadOverview);

    loadOverview();
    loadKpi();
    loadPhysical();
    loadHistory();
    loadSnapshots();

    var historyReload = $('rd-history-reload');
    if (historyReload) historyReload.addEventListener('click', function () {
      historyOffset = 0;
      loadHistory();
    });
    var historyPrev = $('rd-history-prev');
    if (historyPrev) historyPrev.addEventListener('click', function () {
      if (historyPrev.disabled) return;
      historyOffset = Math.max(0, historyOffset - historyLimit);
      loadHistory();
    });
    var historyNext = $('rd-history-next');
    if (historyNext) historyNext.addEventListener('click', function () {
      if (historyNext.disabled) return;
      historyOffset += historyLimit;
      loadHistory();
    });
    var historyEntity = $('rd-history-entity');
    if (historyEntity) historyEntity.addEventListener('change', function () {
      historyOffset = 0;
      loadHistory();
    });
    var snapReload = $('rd-snap-reload');
    if (snapReload) snapReload.addEventListener('click', function () {
      snapOffset = 0;
      loadSnapshots();
    });
    var snapPrev = $('rd-snap-prev');
    if (snapPrev) snapPrev.addEventListener('click', function () {
      if (snapPrev.disabled) return;
      snapOffset = Math.max(0, snapOffset - snapLimit);
      loadSnapshots();
    });
    var snapNext = $('rd-snap-next');
    if (snapNext) snapNext.addEventListener('click', function () {
      if (snapNext.disabled) return;
      snapOffset += snapLimit;
      loadSnapshots();
    });
    var snapAt = $('rd-snap-at');
    if (snapAt) snapAt.addEventListener('change', function () {
      snapOffset = 0;
      loadSnapshots();
    });

    bindPost({
      run: 'rd-evidence-run', box: 'rd-evidence-confirm', ok: 'rd-evidence-ok', cancel: 'rd-evidence-cancel',
      out: 'rd-evidence-out', snap: 'rd-evidence-snap', text: 'rd-evidence-text', label: '證據驗證',
      path: '/api/evidence/verify', fields: ['rd-evidence-json'],
      summary: function (body, raw) {
        return '確定送出證據驗證（租戶 ' + raw.tenant + '）？此操作僅查驗資料，不會改動後端狀態。';
      },
      build: function (raw) { return { bundle: parseJson(raw['rd-evidence-json'], '證據') }; },
    });

    bindPost({
      run: 'rd-rel-run', box: 'rd-rel-confirm', ok: 'rd-rel-ok', cancel: 'rd-rel-cancel',
      out: 'rd-rel-out', snap: 'rd-rel-snap', text: 'rd-rel-confirm-text', label: '放行推進',
      path: '/api/release/advance', fields: ['rd-rel-entity', 'rd-rel-target', 'rd-rel-evidence', 'rd-rel-entity-json'],
      summary: function (body, raw) {
        return '將「' + body.entityId + '」推進至 ' + body.target + '（租戶 ' + raw.tenant + '）？';
      },
      build: function (raw) {
        return {
          entityId: String(raw['rd-rel-entity'] || '').trim(),
          target: raw['rd-rel-target'],
          actor: 'readiness-page',
          entity: parseJson(raw['rd-rel-entity-json'], '實體'),
          evidenceOk: !!raw['rd-rel-evidence'],
        };
      },
      after: function () { historyOffset = 0; loadHistory(); },
    });

    bindPost({
      run: 'rd-safe-run', box: 'rd-safe-confirm', ok: 'rd-safe-ok', cancel: 'rd-safe-cancel',
      out: 'rd-safe-out', snap: 'rd-safe-snap', text: 'rd-safe-text', label: '安全評估',
      path: '/api/safety/evaluate', fields: ['rd-safe-kind', 'rd-safe-json'],
      summary: function (body, raw) {
        return '確定執行安全評估（類型 ' + body.kind + '，租戶 ' + raw.tenant + '）？結果僅供參考，不代表已通過認證。';
      },
      build: function (raw) { return { kind: raw['rd-safe-kind'], record: parseJson(raw['rd-safe-json'], '紀錄') }; },
    });

    var physSelect = $('rd-phys-entity-select');
    var physInput = $('rd-phys-entity');
    var physKind = $('rd-phys-kind');
    if (physSelect && physInput) {
      physSelect.addEventListener('change', function () {
        if (postBusy || activeConfirm) return;
        var val = physSelect.value;
        if (val) {
          physInput.value = val;
          physInput.setAttribute('data-from-select', '1');
          var selectedOpt = physSelect.options[physSelect.selectedIndex];
          var optKind = selectedOpt && selectedOpt.getAttribute('data-kind');
          if (optKind && physKind) physKind.value = optKind;
        }
      });
      physInput.addEventListener('input', function () {
        if (postBusy || activeConfirm) return;
        physInput.removeAttribute('data-from-select');
        var trimmed = physInput.value.trim();
        var hasMatch = false;
        for (var i = 0; i < physSelect.options.length; i++) {
          if (physSelect.options[i].value === trimmed) {
            hasMatch = true;
            break;
          }
        }
        physSelect.value = hasMatch ? trimmed : '';
      });
    }

    bindPost({
      run: 'rd-phys-approve-run', box: 'rd-phys-confirm', ok: 'rd-phys-approve-ok', cancel: 'rd-phys-approve-cancel',
      out: 'rd-phys-out', snap: 'rd-phys-snap', text: 'rd-phys-text', label: '核准申請',
      path: '/api/physical-os/approve', fields: ['rd-phys-entity-select', 'rd-phys-entity', 'rd-phys-kind'],
      summary: function (body, raw) {
        return '確定送出核准申請（' + body.entityId + ' / ' + body.kind + '，租戶 ' + raw.tenant + '）？狀態為 WAITING_APPROVAL，不會啟動現場機台。';
      },
      build: function (raw) {
        return {
          entityId: String(raw['rd-phys-entity'] || raw['rd-phys-entity-select'] || '').trim(),
          kind: String(raw['rd-phys-kind'] || '').trim() || 'product',
          actor: 'readiness-page',
        };
      },
    });

    bindPost({
      run: 'rd-com-run', box: 'rd-com-confirm', ok: 'rd-com-ok', cancel: 'rd-com-cancel',
      out: 'rd-com-out', snap: 'rd-com-snap', text: 'rd-com-confirm-text', label: '匯入',
      path: '/api/commerce/import', fields: ['rd-com-kind', 'rd-com-source', 'rd-com-rows'],
      summary: function (body, raw) {
        return '將 ' + body.rows.length + ' 列匯入至 ' + body.kind + '（來源 ' + body.source + '，租戶 ' + raw.tenant + '）？';
      },
      build: function (raw) {
        var rows = parseJson(raw['rd-com-rows'], '資料列');
        if (!Array.isArray(rows)) {
          showNotice('資料列必須是 JSON 陣列', true);
          throw new Error('rows');
        }
        return { kind: raw['rd-com-kind'], source: raw['rd-com-source'], rows: rows };
      },
      after: function () { snapOffset = 0; loadKpi(); loadSnapshots(); },
    });

    window.addEventListener('hashchange', focusHash);
    focusHash();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
