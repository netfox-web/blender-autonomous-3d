// /admin/factory#layout-preview — dry-run wall layout preview (POST /api/pages/factory/layouts).
(function () {
  'use strict';

  var layoutInFlight = false;
  var pendingSnapshot = null;

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (attrs[k] != null) n.setAttribute(k, String(attrs[k]));
    });
    if (text != null) n.textContent = String(text);
    return n;
  }

  function tenant() {
    var input = $('fc-tenant');
    var v = input ? input.value.trim() : '';
    return v || 'sonaqueen-home';
  }

  function syncConfirmLock(box) {
    if (!box) return;
    var card = box.closest('.fc-card') || box.parentElement;
    if (!card) return;
    var fields = card.querySelectorAll('input, select, textarea, button');
    var open = !box.hidden;
    Array.prototype.forEach.call(fields, function (f) {
      if (box.contains(f)) return;
      if (open) {
        if (f.dataset.lyWasDisabled === undefined) {
          f.dataset.lyWasDisabled = f.disabled ? '1' : '';
        }
        f.disabled = true;
      } else if (f.dataset.lyWasDisabled !== undefined) {
        f.disabled = f.dataset.lyWasDisabled === '1';
        delete f.dataset.lyWasDisabled;
      }
    });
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
      function (r) {
        return r.text().then(function (txt) {
          var parsed = null;
          try {
            parsed = txt ? JSON.parse(txt) : {};
          } catch (e) {
            parsed = { raw: txt };
          }
          return { ok: r.ok, status: r.status, data: parsed };
        });
      },
      function () {
        return { ok: false, status: 0, data: { detail: '網路錯誤' } };
      }
    );
  }

  function apiGet(path) {
    return fetch(path, {
      headers: { 'X-Tenant-Id': tenant(), Accept: 'application/json' }
    }).then(
      function (r) {
        return r.text().then(function (txt) {
          var parsed = null;
          try {
            parsed = txt ? JSON.parse(txt) : {};
          } catch (e) {
            parsed = { raw: txt };
          }
          return { ok: r.ok, status: r.status, data: parsed };
        });
      },
      function () {
        return { ok: false, status: 0, data: { detail: '網路錯誤' } };
      }
    );
  }

  function setLayoutStatus(text, kind) {
    var node = $('ly-status');
    if (!node) return;
    if (!text) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'fc-alert';
      return;
    }
    node.hidden = false;
    node.textContent = text;
    node.className = 'fc-alert ' + (kind === 'ok' ? 'ok' : kind === 'warn' ? 'warn' : 'err');
  }

  function renderResultPanel(res) {
    var pre = $('ly-result');
    if (!pre) return;
    pre.hidden = false;
    pre.textContent = JSON.stringify({ status: res.status, body: res.data }, null, 2);
  }

  function isBlockedPreviewLabel(label) {
    var s = String(label || '').toUpperCase();
    return s.indexOf('BLOCKED') === 0;
  }

  function renderCandidates(data) {
    var wrap = $('ly-candidates-wrap');
    var tbody = $('ly-candidates-tbody');
    if (!wrap || !tbody) return;
    tbody.textContent = '';
    var items = (data && data.candidates) || [];
    if (!items.length) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    items.forEach(function (c, idx) {
      var tr = el('tr');
      tr.appendChild(el('td', null, String(idx + 1)));
      tr.appendChild(el('td', null, String((c.placements && c.placements.length) || 0)));
      var tdRej = el('td');
      tdRej.appendChild(el('span', { class: c.rejected ? 'fc-badge err' : 'fc-badge ok' }, c.rejected ? 'true' : 'false'));
      tr.appendChild(tdRej);
      var hash = c.layoutHash || '';
      tr.appendChild(el('td', null, hash.length > 12 ? hash.slice(0, 12) + '…' : hash));
      var reasons = (c.reasons || []).join(' · ');
      if (!reasons && c.violations && c.violations.length) {
        reasons = c.violations
          .map(function (v) {
            return v.code || '';
          })
          .join(' · ');
      }
      tr.appendChild(el('td', null, reasons || '—'));
      tbody.appendChild(tr);
    });
  }

  function collectCheckedTypes() {
    var out = [];
    var box = $('ly-types-checks');
    if (!box) return out;
    Array.prototype.forEach.call(box.querySelectorAll('input[type="checkbox"]:checked'), function (cb) {
      out.push(cb.value);
    });
    return out;
  }

  function snapshotForm() {
    return {
      spaceId: ($('ly-space-id') && $('ly-space-id').value.trim()) || '',
      width: Number($('ly-width') && $('ly-width').value) || 3600,
      depth: Number($('ly-depth') && $('ly-depth').value) || 3000,
      height: Number($('ly-height') && $('ly-height').value) || 2600,
      wallName: ($('ly-wall') && $('ly-wall').value) || 'N',
      persist: Boolean($('ly-persist') && $('ly-persist').checked),
      productTypes: collectCheckedTypes()
    };
  }

  function buildPayload(snap) {
    var body = {
      wallName: snap.wallName,
      productTypes: snap.productTypes,
      persist: snap.persist
    };
    if (snap.spaceId) {
      body.spaceId = snap.spaceId;
    } else {
      body.space = {
        width: snap.width,
        depth: snap.depth,
        height: snap.height
      };
    }
    return body;
  }

  function loadProductTypes() {
    var container = $('ly-types-checks');
    if (!container) return;
    apiGet('/api/factory/product-types').then(function (res) {
      container.textContent = '';
      if (!res.ok || !res.data || !res.data.items) {
        setLayoutStatus('無法載入商品類型清單', 'err');
        return;
      }
      res.data.items.forEach(function (code) {
        var label = el('label', { class: 'fc-check-item' });
        var cb = el('input', { type: 'checkbox', value: code });
        if (['STORAGE_CABINET', 'WARDROBE', 'BOOKCASE'].indexOf(code) >= 0) cb.checked = true;
        label.appendChild(cb);
        label.appendChild(el('span', null, code));
        container.appendChild(label);
      });
    });
  }

  function submitPreview(snap) {
    if (layoutInFlight) return;
    if (!snap.productTypes.length) {
      setLayoutStatus('請至少勾選一項商品類型。', 'err');
      return;
    }
    layoutInFlight = true;
    var btnYes = $('ly-confirm-yes');
    var btnPrep = $('ly-prepare-btn');
    if (btnYes) btnYes.disabled = true;
    if (btnPrep) btnPrep.disabled = true;

    apiPost('/api/pages/factory/layouts', buildPayload(snap))
      .then(function (res) {
        $('ly-confirm-box').hidden = true;
        syncConfirmLock($('ly-confirm-box'));
        renderResultPanel(res);
        if (!res.ok || res.status === 0) {
          setLayoutStatus(
            res.status === 0 ? '連線失敗，請稍後再試。' : '預覽失敗（HTTP ' + res.status + '）',
            'err'
          );
          $('ly-candidates-wrap').hidden = true;
          return;
        }
        var data = res.data || {};
        if (isBlockedPreviewLabel(data.previewLabel)) {
          setLayoutStatus('預覽受阻（' + data.previewLabel + '），請檢查環境設定。', 'err');
          renderCandidates(data);
          return;
        }
        renderCandidates(data);
        var legal = Number(data.legalLayoutCount) || 0;
        var photogrammetry = data.photogrammetryStatus || 'mock';
        if (legal < 1) {
          setLayoutStatus(
            '已回傳候選但無可排櫃方案（legalLayoutCount=0）。門窗柱重疊的候選已標記 rejected=true；此結果不算成功排櫃。',
            'warn'
          );
          return;
        }
        setLayoutStatus(
          '預覽完成：' +
            legal +
            ' 組可排櫃候選 · spaceHash ' +
            (data.spaceHash || '').slice(0, 10) +
            '… · photogrammetry=' +
            photogrammetry,
          'ok'
        );
      })
      .finally(function () {
        layoutInFlight = false;
        if (btnYes) btnYes.disabled = false;
        if (btnPrep) btnPrep.disabled = false;
      });
  }

  function wireUi() {
    var confirmBox = $('ly-confirm-box');
    if (confirmBox) {
      new MutationObserver(function () {
        syncConfirmLock(confirmBox);
      }).observe(confirmBox, { attributes: true, attributeFilter: ['hidden'] });
    }

    $('ly-prepare-btn').addEventListener('click', function () {
      if (layoutInFlight) return;
      var snap = snapshotForm();
      pendingSnapshot = snap;
      var msg =
        snap.spaceId
          ? '將以空間 ' + snap.spaceId + ' 唯讀預覽牆面 ' + snap.wallName + '。'
          : '將以尺寸 ' +
            snap.width +
            '×' +
            snap.depth +
            '×' +
            snap.height +
            ' mm 預覽牆面 ' +
            snap.wallName +
            (snap.persist ? '（並建立空間紀錄）' : '（不寫入空間紀錄）') +
            '。';
      $('ly-confirm-msg').textContent = msg + ' 櫃型：' + snap.productTypes.join(', ') + '。請確認：';
      confirmBox.hidden = false;
      syncConfirmLock(confirmBox);
    });

    $('ly-confirm-no').addEventListener('click', function () {
      confirmBox.hidden = true;
      syncConfirmLock(confirmBox);
      pendingSnapshot = null;
    });

    $('ly-confirm-yes').addEventListener('click', function () {
      var snap = pendingSnapshot || snapshotForm();
      pendingSnapshot = snap;
      submitPreview(snap);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!$('fc-layout-form')) return;
    loadProductTypes();
    wireUi();
  });
})();