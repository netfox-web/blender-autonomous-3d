// /admin/factory#keep-outs — dry-run doors, windows, columns, beams, outlets and keep-outs.
(function () {
  'use strict';

  var constraintInFlight = false;
  var pendingSnapshot = null;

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

  function readRaw(id) {
    var node = $(id);
    if (!node) return null;
    var text = String(node.value).trim();
    if (text === '') return null;
    var number = Number(text);
    if (Number.isFinite(number)) return number;
    return text;
  }

  function includeSize(value) {
    if (value == null || value === '') return false;
    if (typeof value === 'number' && value === 0) return false;
    return true;
  }

  function setLocked(locked) {
    var section = $('keep-outs');
    var dialog = $('ct-confirm');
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
    var prepare = $('ct-prepare-btn');
    var yes = $('ct-confirm-yes');
    if (prepare) prepare.disabled = busy;
    if (yes) yes.disabled = busy;
  }

  function apiPost(path, body) {
    return fetch(path, {
      method: 'POST',
      headers: {
        'X-Tenant-Id': tenant(),
        Accept: 'application/json',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(body)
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
    var node = $('ct-status');
    if (!node) return;
    if (!text) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'fc-alert';
      delete node.dataset.machine;
      delete node.dataset.placeable;
      return;
    }
    node.hidden = false;
    node.textContent = text;
    node.className = 'fc-alert ' + (kind === 'ok' ? 'ok' : kind === 'warn' ? 'warn' : 'err');
  }

  function snapshotForm() {
    return {
      width: readRaw('ct-width'),
      depth: readRaw('ct-depth'),
      height: readRaw('ct-height'),
      wallName: ($('ct-wall') && $('ct-wall').value) || 'N',
      doorW: readRaw('ct-door-w'),
      doorH: readRaw('ct-door-h'),
      doorX: readRaw('ct-door-x'),
      winW: readRaw('ct-win-w'),
      winH: readRaw('ct-win-h'),
      winSill: readRaw('ct-win-sill'),
      winX: readRaw('ct-win-x'),
      colW: readRaw('ct-col-w'),
      colD: readRaw('ct-col-d'),
      colX: readRaw('ct-col-x'),
      beamW: readRaw('ct-beam-w'),
      beamX: readRaw('ct-beam-x'),
      beamZ: readRaw('ct-beam-z'),
      outW: readRaw('ct-out-w'),
      outX: readRaw('ct-out-x'),
      outZ0: readRaw('ct-out-z0'),
      outZ1: readRaw('ct-out-z1'),
      koStart: readRaw('ct-ko-start'),
      koEnd: readRaw('ct-ko-end')
    };
  }

  function buildPayload(snap) {
    var wall = snap.wallName || 'N';
    var space = {
      width: snap.width,
      depth: snap.depth,
      height: snap.height
    };
    if (includeSize(snap.doorW)) {
      space.doors = [
        {
          kind: 'door',
          width: snap.doorW,
          height: snap.doorH,
          sill: 0,
          startMm: snap.doorX,
          wallId: wall,
          position: [snap.doorX || 0, 0]
        }
      ];
    }
    if (includeSize(snap.winW)) {
      space.windows = [
        {
          kind: 'window',
          width: snap.winW,
          height: snap.winH,
          sill: snap.winSill,
          startMm: snap.winX,
          wallId: wall,
          position: [snap.winX || 0, 0]
        }
      ];
    }
    if (includeSize(snap.colW)) {
      space.columns = [
        {
          width: snap.colW,
          depth: snap.colD,
          startMm: snap.colX,
          wallId: wall
        }
      ];
    }
    if (includeSize(snap.beamW)) {
      space.beams = [
        {
          width: snap.beamW,
          depth: 200,
          startMm: snap.beamX,
          z0: snap.beamZ,
          wallId: wall
        }
      ];
    }
    if (includeSize(snap.outW)) {
      space.outlets = [
        {
          width: snap.outW,
          startMm: snap.outX,
          z0: snap.outZ0,
          z1: snap.outZ1,
          wallId: wall
        }
      ];
    }
    if (snap.koStart != null && snap.koEnd != null) {
      space.keepOuts = [
        {
          kind: 'reserved',
          wallId: wall,
          startMm: snap.koStart,
          endMm: snap.koEnd,
          z0: 0,
          z1: snap.height
        }
      ];
    }
    return {
      wallName: wall,
      productTypes: ['STORAGE_CABINET'],
      persist: false,
      space: space
    };
  }

  function renderCandidates(data) {
    var wrap = $('ct-candidates-wrap');
    var tbody = $('ct-candidates-tbody');
    if (!wrap || !tbody) return;
    tbody.textContent = '';
    var items = (data && data.candidates) || [];
    if (!items.length) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    items.forEach(function (candidate, index) {
      var violations = candidate.violations || [];
      var rejected = Boolean(candidate.rejected) || violations.length > 0;
      var tr = el('tr');
      tr.dataset.placeable = rejected ? 'no' : 'yes';
      tr.appendChild(el('td', null, String(index + 1)));
      tr.appendChild(el('td', null, String((candidate.placements && candidate.placements.length) || 0)));
      var place = el('td');
      place.appendChild(el('span', { class: rejected ? 'fc-badge err' : 'fc-badge warn' }, rejected ? '禁區重疊' : '可排櫃'));
      tr.appendChild(place);
      var codes = violations
        .map(function (item) {
          return item && item.code ? item.code : '';
        })
        .filter(Boolean);
      if (!codes.length && candidate.reasons && candidate.reasons.length) {
        codes = candidate.reasons.slice();
      }
      tr.appendChild(el('td', null, codes.join(' · ') || '—'));
      tbody.appendChild(tr);
    });
  }

  function renderResult(res) {
    var data = (res && res.data) || {};
    var pre = $('ct-result');
    if (pre) {
      pre.hidden = false;
      pre.textContent = JSON.stringify(
        {
          status: res.status,
          legalLayoutCount: data.legalLayoutCount,
          persisted: data.persisted,
          liveMachineControl: data.liveMachineControl,
          approvalState: data.approvalState,
          previewLabel: data.previewLabel || '',
          candidates: (data.candidates || []).map(function (candidate) {
            return {
              rejected: candidate.rejected,
              violations: candidate.violations || [],
              reasons: candidate.reasons || []
            };
          })
        },
        null,
        2
      );
    }
    renderCandidates(data);
    var node = $('ct-status');
    var label = String(data.previewLabel || data.approvalState || '');
    if (label.toUpperCase().indexOf('BLOCKED') === 0 || data.liveMachineControl === true) {
      setStatus('封鎖狀態，禁止送機。', 'err');
      if (node) {
        node.dataset.machine = 'blocked';
        node.dataset.placeable = 'no';
      }
      return;
    }
    var legal = Number(data.legalLayoutCount) || 0;
    if (legal < 1) {
      setStatus('禁區重疊，沒有可放置櫃位。此結果不是成功排櫃，機台控制關閉。', 'warn');
      if (node) {
        node.dataset.machine = 'candidate';
        node.dataset.placeable = 'no';
      }
      return;
    }
    setStatus('乾跑完成：' + legal + ' 組可排櫃位。重疊候選已標為禁區重疊。機台控制關閉。', 'warn');
    if (node) {
      node.dataset.machine = 'candidate';
      node.dataset.placeable = 'mixed';
    }
  }

  function submitDryRun(snap) {
    if (constraintInFlight) return;
    constraintInFlight = true;
    setBusy(true);
    apiPost('/api/pages/factory/constraints', buildPayload(snap))
      .then(function (res) {
        if (!res.ok || res.status === 0) {
          $('ct-candidates-wrap').hidden = true;
          var pre = $('ct-result');
          if (pre) {
            pre.hidden = false;
            pre.textContent = JSON.stringify({ status: res.status, body: res.data }, null, 2);
          }
          setStatus(res.status === 0 ? '連線失敗，請稍後再試。' : '乾跑被拒（HTTP ' + res.status + '）', 'err');
          var node = $('ct-status');
          if (node) {
            node.dataset.machine = 'blocked';
            node.dataset.placeable = 'no';
          }
          return;
        }
        renderResult(res);
      })
      .finally(function () {
        constraintInFlight = false;
        setBusy(false);
      });
  }

  function openDialog(onResult) {
    var dialog = $('ct-confirm');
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
    var dialog = $('ct-confirm');
    $('ct-prepare-btn').addEventListener('click', function () {
      if (constraintInFlight) return;
      var snap = snapshotForm();
      pendingSnapshot = snap;
      $('ct-confirm-msg').textContent =
        '將以 ' +
        snap.width +
        '×' +
        snap.depth +
        '×' +
        snap.height +
        ' mm 乾跑牆面 ' +
        snap.wallName +
        '，門寬 ' +
        snap.doorW +
        '。不會寫入空間或報價。';
      setLocked(true);
      openDialog(function (accepted) {
        if (!accepted) {
          pendingSnapshot = null;
          return;
        }
        var frozen = pendingSnapshot || snap;
        pendingSnapshot = null;
        submitDryRun(frozen);
      });
    });

    $('ct-confirm-no').addEventListener('click', function () {
      if (!dialog) return;
      dialog.returnValue = 'cancel';
      dialog.close();
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!$('fc-constraints-form')) return;
    wireUi();
  });
})();
