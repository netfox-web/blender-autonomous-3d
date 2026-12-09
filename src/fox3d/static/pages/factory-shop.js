// /admin/factory#shop-packet — read-only drilling / cutting / hardware / edge-banding packet.
(function () {
  'use strict';

  var shopInFlight = false;
  var pendingSnapshot = null;
  var runsReqSeq = 0;
  var packetSeq = 0;

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (attrs[key] != null) node.setAttribute(key, String(attrs[key]));
    });
    if (text != null) node.textContent = String(text);
    return node;
  }

  function tenant() {
    var input = $('fc-tenant');
    var value = input ? input.value.trim() : '';
    return value || 'sonaqueen-home';
  }

  function sectionNode() {
    return $('shop-packet');
  }

  function setLocked(locked) {
    var section = sectionNode();
    var dialog = $('sh-confirm');
    if (!section) return;
    var fields = section.querySelectorAll('input, select, textarea, button');
    Array.prototype.forEach.call(fields, function (field) {
      if (dialog && dialog.contains(field)) return;
      if (locked) {
        if (field.dataset.foxLock === undefined) {
          field.dataset.foxLock = field.disabled ? '1' : '0';
        }
        field.disabled = true;
      } else if (field.dataset.foxLock !== undefined) {
        field.disabled = field.dataset.foxLock === '1';
        delete field.dataset.foxLock;
      }
    });
  }

  function setBusy(busy) {
    var prepare = $('sh-prepare-btn');
    var yes = $('sh-confirm-yes');
    if (prepare) prepare.disabled = busy;
    if (yes) yes.disabled = busy;
  }

  function apiGet(path) {
    return fetch(path, {
      headers: { 'X-Tenant-Id': tenant(), Accept: 'application/json' }
    }).then(
      function (response) {
        return response.text().then(function (txt) {
          var parsed = {};
          try {
            parsed = txt ? JSON.parse(txt) : {};
          } catch (err) {
            parsed = { raw: txt };
          }
          return { ok: response.ok, status: response.status, data: parsed };
        });
      },
      function () {
        return { ok: false, status: 0, data: { detail: '網路錯誤' } };
      }
    );
  }

  function setStatus(text, kind) {
    var node = $('sh-status');
    if (!node) return;
    if (!text) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'fc-alert';
      delete node.dataset.machine;
      return;
    }
    node.hidden = false;
    node.textContent = text;
    node.className = 'fc-alert ' + (kind === 'ok' ? 'ok' : kind === 'warn' ? 'warn' : 'err');
  }

  function machineTone(data) {
    var issues = (data && data.compatibilityIssues) || [];
    var blockedIssue = issues.some(function (issue) {
      return String((issue && issue.severity) || '').toLowerCase() === 'error';
    });
    var label = String((data && (data.previewLabel || data.approvalState)) || '');
    if (
      data &&
      (data.blocked || data.liveMachineControl === true || blockedIssue || label.toUpperCase().indexOf('BLOCKED') === 0)
    ) {
      return 'blocked';
    }
    return 'candidate';
  }

  function renderSummary(data) {
    var box = $('sh-summary');
    if (!box) return;
    box.hidden = false;
    box.textContent = '';
    var rows = [
      ['孔數', data.holeCount],
      ['板數', data.boardCount],
      ['裁切列', data.panelCount],
      ['候選狀態', data.approvalState],
      ['機台控制', data.liveMachineControl === true ? 'true' : 'false'],
      ['封邊總長 mm', data.edgeBandingLengthMm]
    ];
    rows.forEach(function (row) {
      var item = el('div');
      item.appendChild(el('span', null, row[0]));
      item.appendChild(el('strong', null, row[1] == null ? '—' : String(row[1])));
      box.appendChild(item);
    });
  }

  function renderIssues(data) {
    var wrap = $('sh-issues-wrap');
    var tbody = $('sh-issues-tbody');
    if (!wrap || !tbody) return;
    tbody.textContent = '';
    var issues = (data && data.compatibilityIssues) || [];
    if (!issues.length) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    issues.forEach(function (issue) {
      var tr = el('tr');
      tr.appendChild(el('td', null, issue.cabinetId || ''));
      tr.appendChild(el('td', null, issue.code || ''));
      tr.appendChild(el('td', null, issue.severity || ''));
      tr.appendChild(el('td', null, issue.message || ''));
      tbody.appendChild(tr);
    });
  }

  function renderEdges(data) {
    var wrap = $('sh-edges-wrap');
    var tbody = $('sh-edges-tbody');
    var note = $('sh-holes-note');
    if (!wrap || !tbody) return;
    tbody.textContent = '';
    var pieces = (data && data.edgeBanding) || [];
    wrap.hidden = pieces.length === 0;
    pieces.forEach(function (piece) {
      var tr = el('tr');
      tr.appendChild(el('td', null, piece.partName || piece.partId || ''));
      tr.appendChild(el('td', null, piece.role || ''));
      tr.appendChild(el('td', null, piece.lengthMm == null ? '' : String(piece.lengthMm)));
      tr.appendChild(el('td', null, piece.quantity == null ? '' : String(piece.quantity)));
      tr.appendChild(el('td', null, piece.totalMm == null ? '' : String(piece.totalMm)));
      tbody.appendChild(tr);
    });
    if (!note) return;
    if (data && data.truncated) {
      note.hidden = false;
      note.textContent =
        '孔清單已截斷：顯示前 ' +
        String((data.holes || []).length) +
        ' 筆，總數 ' +
        String(data.holeTotal != null ? data.holeTotal : data.holeCount) +
        '。';
    } else if (data) {
      note.hidden = false;
      note.textContent = '孔清單共 ' + String(data.holeCount == null ? 0 : data.holeCount) + ' 筆，未截斷。';
    } else {
      note.hidden = true;
      note.textContent = '';
    }
  }

  function renderHoles(data) {
    var wrap = $('sh-holes-wrap');
    var tbody = $('sh-holes-tbody');
    if (!wrap || !tbody) return;
    tbody.textContent = '';
    var holes = data.holes || [];
    wrap.hidden = holes.length === 0;
    holes.forEach(function (hole) {
      var tr = el('tr');
      tr.appendChild(el('td', null, hole.cabinetId || hole.productId || ''));
      ['partId', 'face', 'x', 'y', 'diameter', 'depth', 'purpose'].forEach(function (key) {
        tr.appendChild(el('td', null, hole[key] == null ? '' : hole[key]));
      });
      tbody.appendChild(tr);
    });
  }

  function clearPacketView(clearRunId) {
    var summary = $('sh-summary');
    if (summary) {
      summary.hidden = true;
      summary.textContent = '';
    }
    ['sh-issues-wrap', 'sh-edges-wrap', 'sh-holes-wrap'].forEach(function (id) {
      var node = $(id);
      if (node) node.hidden = true;
    });
    ['sh-issues-tbody', 'sh-edges-tbody', 'sh-holes-tbody'].forEach(function (id) {
      var node = $(id);
      if (node) node.textContent = '';
    });
    var note = $('sh-holes-note');
    if (note) {
      note.hidden = true;
      note.textContent = '';
    }
    var pre = $('sh-result');
    if (pre) {
      pre.hidden = true;
      pre.textContent = '';
    }
    setStatus('');
    if (clearRunId) {
      var input = $('sh-run-id');
      if (input) input.value = '';
    }
  }

  function closeShopDialog() {
    pendingSnapshot = null;
    var dialog = $('sh-confirm');
    if (!dialog) return;
    if (dialog.open) {
      dialog.returnValue = 'cancel';
      dialog.close();
    } else {
      dialog.returnValue = '';
    }
    setLocked(false);
  }

  function abandonTenantView() {
    runsReqSeq += 1;
    packetSeq += 1;
    shopInFlight = false;
    setBusy(false);
    closeShopDialog();
    clearPacketView(true);
    var tbody = $('sh-runs-tbody');
    var wrap = $('sh-runs-wrap');
    var empty = $('sh-runs-empty');
    if (tbody) tbody.textContent = '';
    if (wrap) wrap.hidden = true;
    if (empty) {
      empty.hidden = false;
      empty.textContent = '清單載入中…';
    }
  }

  function renderPacket(res) {
    var pre = $('sh-result');
    var data = (res && res.data) || {};
    if (pre) {
      pre.hidden = false;
      pre.textContent = JSON.stringify(
        {
          status: res.status,
          holeCount: data.holeCount,
          holeTotal: data.holeTotal,
          truncated: data.truncated,
          boardCount: data.boardCount,
          panelCount: data.panelCount,
          approvalState: data.approvalState,
          liveMachineControl: data.liveMachineControl,
          blocked: data.blocked,
          machineReady: data.machineReady,
          quoteHash: data.quoteHash,
          compatibilityIssues: data.compatibilityIssues || [],
          edgeBandingLengthMm: data.edgeBandingLengthMm,
          previewLabel: data.previewLabel || ''
        },
        null,
        2
      );
    }
    renderSummary(data);
    renderIssues(data);
    renderEdges(data);
    renderHoles(data);
    var tone = machineTone(data);
    var node = $('sh-status');
    if (tone === 'blocked') {
      setStatus('相容性或封鎖狀態，禁止送機。機台控制關閉。', 'err');
      if (node) node.dataset.machine = 'blocked';
      return;
    }
    setStatus('施工包為製造候選，機台控制關閉，尚未送機。', 'warn');
    if (node) node.dataset.machine = 'candidate';
  }

  function renderRuns(runs) {
    var tbody = $('sh-runs-tbody');
    var wrap = $('sh-runs-wrap');
    var empty = $('sh-runs-empty');
    if (!tbody || !wrap || !empty) return;
    tbody.textContent = '';
    if (!runs || !runs.length) {
      wrap.hidden = true;
      empty.hidden = false;
      empty.textContent = '尚無排櫃紀錄。';
      return;
    }
    wrap.hidden = false;
    empty.hidden = true;
    runs.forEach(function (run) {
      var tr = el('tr');
      tr.appendChild(el('td', null, run.runId || ''));
      tr.appendChild(el('td', null, (run.space && run.space.wallName) || ''));
      var count = run.assembly && (run.assembly.cabinetCount || (run.assembly.cabinets || []).length);
      tr.appendChild(el('td', null, String(count || 0)));
      var td = el('td');
      var btn = el('button', { type: 'button', class: 'fc-btn secondary small' }, '帶入編號');
      btn.addEventListener('click', function () {
        var input = $('sh-run-id');
        if (input && !shopInFlight) input.value = run.runId || '';
      });
      td.appendChild(btn);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
  }

  function loadRuns() {
    var seq = ++runsReqSeq;
    var tenantAtReq = tenant();
    apiGet('/api/pages/factory/state').then(function (res) {
      if (seq !== runsReqSeq || tenantAtReq !== tenant()) return;
      if (!res.ok) {
        renderRuns([]);
        var empty = $('sh-runs-empty');
        if (empty) {
          empty.hidden = false;
          empty.textContent = res.status === 0 ? '連線失敗，請稍後再試。' : '排櫃清單載入失敗。';
        }
        return;
      }
      renderRuns((res.data && res.data.runs) || []);
    });
  }

  function snapshotForm() {
    var input = $('sh-run-id');
    return { runId: input ? input.value.trim() : '' };
  }

  function submitPacket(snap) {
    if (shopInFlight) return;
    if (!snap || !snap.runId) {
      setStatus('請輸入排櫃編號。', 'err');
      return;
    }
    shopInFlight = true;
    setBusy(true);
    var seq = ++packetSeq;
    var tenantAtReq = tenant();
    apiGet('/api/pages/factory/runs/' + encodeURIComponent(snap.runId) + '/shop-packet')
      .then(function (res) {
        if (seq !== packetSeq || tenantAtReq !== tenant()) return;
        if (!res.ok || res.status === 0) {
          clearPacketView(false);
          var pre = $('sh-result');
          if (pre) {
            pre.hidden = false;
            pre.textContent = JSON.stringify({ status: res.status, body: res.data }, null, 2);
          }
          setStatus(res.status === 0 ? '連線失敗，請稍後再試。' : '施工包讀取失敗（HTTP ' + res.status + '）', 'err');
          var node = $('sh-status');
          if (node) node.dataset.machine = 'blocked';
          return;
        }
        renderPacket(res);
      })
      .finally(function () {
        if (seq !== packetSeq) return;
        shopInFlight = false;
        setBusy(false);
      });
  }

  function openDialog(onResult) {
    var dialog = $('sh-confirm');
    if (!dialog || typeof dialog.showModal !== 'function') {
      onResult(false);
      return;
    }
    function onClose() {
      dialog.removeEventListener('close', onClose);
      setLocked(false);
      onResult(dialog.returnValue === 'ok');
    }
    dialog.addEventListener('close', onClose);
    dialog.returnValue = '';
    dialog.showModal();
  }

  function wireUi() {
    var dialog = $('sh-confirm');
    $('sh-prepare-btn').addEventListener('click', function () {
      if (shopInFlight) return;
      var snap = snapshotForm();
      if (!snap.runId) {
        setStatus('請輸入排櫃編號。', 'err');
        return;
      }
      pendingSnapshot = snap;
      $('sh-confirm-msg').textContent = '將唯讀重算排櫃 ' + snap.runId + ' 的施工包，不會寫回紀錄。';
      setLocked(true);
      openDialog(function (accepted) {
        if (!accepted) {
          pendingSnapshot = null;
          return;
        }
        var frozen = pendingSnapshot || snap;
        pendingSnapshot = null;
        submitPacket(frozen);
      });
    });

    $('sh-confirm-no').addEventListener('click', function () {
      if (!dialog) return;
      dialog.returnValue = 'cancel';
      dialog.close();
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!$('fc-shop-form')) return;
    var tenantInput = $('fc-tenant');
    if (tenantInput) {
      tenantInput.addEventListener('input', abandonTenantView);
      tenantInput.addEventListener('change', abandonTenantView);
    }
    document.addEventListener('factory-state-refreshed', function () {
      loadRuns();
    });
    loadRuns();
    wireUi();
  });
})();
