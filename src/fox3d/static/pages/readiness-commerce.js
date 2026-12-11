// Commerce six-view packs on /admin/readiness. Values are snapshotted when the dialog opens.
(function () {
  'use strict';
  var section = document.getElementById('commerce-packs');
  if (!section) return;

  var keyInput = document.getElementById('cp-key');
  var submit = document.getElementById('cp-submit');
  var dialog = document.getElementById('cp-dialog');
  var snapshot = document.getElementById('cp-snap');
  var dialogError = document.getElementById('cp-error');
  var confirm = document.getElementById('cp-confirm');
  var cancel = document.getElementById('cp-cancel');
  var status = document.getElementById('cp-status');
  var list = document.getElementById('cp-list');
  if (!keyInput || !submit || !dialog || !snapshot || !dialogError || !confirm || !cancel || !status || !list) return;
  if (typeof dialog.showModal !== 'function') return;

  var pending = null;
  var inflight = false;
  var flight = 0;
  var epoch = 0;

  function tenant() {
    var el = document.getElementById('rd-tenant');
    return el && el.value.trim() ? el.value.trim() : 'sonaqueen-home';
  }

  function displayState(item) {
    if (!item || typeof item !== 'object') return 'BLOCKED';
    var qa = String(item.qaStatus || '');
    var itemStatus = String(item.status || '');
    var label = String(item.truthLabel || '');
    if (qa === 'REJECT_COMMERCE_QA' || qa === 'BLOCKED' || itemStatus === 'BLOCKED' || label === 'BLOCKED' || item.approved === false) {
      return 'BLOCKED';
    }
    if (label === 'MOCK' || itemStatus === 'FIXTURE') return 'MOCK';
    return 'BLOCKED';
  }

  function viewLabel(item, view) {
    if (displayState(item) !== 'MOCK') return 'BLOCKED';
    return view && view.truthLabel === 'MOCK' ? 'MOCK' : 'BLOCKED';
  }

  function summarize(item) {
    var state = displayState(item);
    var views = item && Array.isArray(item.views) ? item.views : [];
    var parts = views.map(function (view) {
      var role = view && view.viewRole != null ? String(view.viewRole) : '';
      return role + ' ' + viewLabel(item, view);
    });
    return (parts.length ? parts.join('、') + ' · ' : '')
      + 'QA: ' + String((item && item.qaStatus) || '')
      + ' · ' + state
      + ' · commercialAssetProductionReady 未就緒'
      + ' · liveGenerativeCommerceReady 未就緒'
      + ' · globalProductionReady 未就緒';
  }

  function renderList(items) {
    list.textContent = '';
    if (!items.length) {
      var empty = document.createElement('li');
      empty.textContent = '目前沒有內容包';
      list.appendChild(empty);
      return;
    }
    items.forEach(function (item) {
      var li = document.createElement('li');
      li.textContent = summarize(item);
      list.appendChild(li);
    });
  }

  function lockForm() {
    document.getElementById('rd-tenant').disabled = true;
    keyInput.disabled = true;
    submit.disabled = true;
  }

  function unlockForm() {
    document.getElementById('rd-tenant').disabled = false;
    keyInput.disabled = false;
    submit.disabled = false;
  }

  function load() {
    var pinned = tenant();
    var token = ++epoch;
    list.textContent = '載入中…';
    return fetch('/api/readiness/commerce-packs/requests?limit=20&offset=0', {
      headers: { 'X-Tenant-Id': pinned, Accept: 'application/json' }
    }).then(function (response) {
      return response.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = {}; }
        if (!response.ok) throw new Error('load');
        return data;
      });
    }).then(function (data) {
      if (token !== epoch || pinned !== tenant()) return;
      renderList(Array.isArray(data.items) ? data.items : []);
    }).catch(function () {
      if (token !== epoch || pinned !== tenant()) return;
      list.textContent = '';
      var li = document.createElement('li');
      li.textContent = '載入失敗：網路錯誤';
      list.appendChild(li);
    });
  }

  function finishFlight() {
    inflight = false;
    confirm.disabled = false;
    cancel.disabled = false;
  }

  submit.addEventListener('click', function () {
    if (submit.disabled || inflight || dialog.open) return;
    pending = { idempotencyKey: keyInput.value.trim(), tenant: tenant() };
    snapshot.textContent = JSON.stringify(pending, null, 2);
    dialogError.textContent = '';
    lockForm();
    dialog.returnValue = '';
    dialog.showModal();
  });

  dialog.addEventListener('cancel', function (event) {
    if (inflight) event.preventDefault();
  });

  dialog.addEventListener('close', function () {
    if (!inflight) unlockForm();
  });

  cancel.addEventListener('click', function () {
    if (inflight || cancel.disabled) return;
    pending = null;
    dialog.close();
  });

  confirm.addEventListener('click', function () {
    var pinned = pending;
    if (!pinned || inflight || confirm.disabled) return;
    var ticket = ++flight;
    inflight = true;
    confirm.disabled = true;
    cancel.disabled = true;
    dialogError.textContent = '';
    status.textContent = '處理中…';
    fetch('/api/readiness/commerce-packs/requests', {
      method: 'POST',
      headers: {
        'X-Tenant-Id': pinned.tenant,
        Accept: 'application/json',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ idempotencyKey: pinned.idempotencyKey })
    }).then(function (response) {
      return response.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = {}; }
        if (!response.ok) {
          var detail = data && typeof data.detail === 'string' ? data.detail : '請求失敗';
          var err = new Error(detail);
          err.status = response.status;
          throw err;
        }
        return data;
      });
    }).then(function (data) {
      if (ticket !== flight) return;
      status.textContent = summarize(data);
      dialogError.textContent = '';
      pending = null;
      inflight = false;
      unlockForm();
      dialog.close();
      return load();
    }).catch(function (error) {
      if (ticket !== flight) return;
      var message = error && error.message ? error.message : '網路錯誤';
      if (!error || error.status === undefined) message = '網路錯誤';
      dialogError.textContent = '失敗：' + message;
      status.textContent = '操作失敗：' + message;
    }).finally(function () {
      if (ticket === flight) finishFlight();
    });
  });

  var tenantEl = document.getElementById('rd-tenant');
  if (tenantEl) {
    tenantEl.addEventListener('change', function () {
      epoch += 1;
      if (!dialog.open) {
        pending = null;
        unlockForm();
      }
      load();
    });
  }

  load();
}());
