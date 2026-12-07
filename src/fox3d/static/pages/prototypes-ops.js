(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  function value(id) { return el(id).value.trim(); }
  function json(id) {
    var result = JSON.parse(value(id));
    if (!result || Array.isArray(result) || typeof result !== 'object') throw new Error('JSON 必須為物件');
    return result;
  }
  var dialog = el('ops-confirm');
  var buttons = Array.from(document.querySelectorAll('[data-ops], #ops-list'));
  var snapshot = null;
  function status(message) { el('ops-status').textContent = message; }
  function lock(on) { buttons.forEach(function (b) { b.disabled = on; }); }
  function request(path, tenant, body) {
    return fetch(path, { method: body ? 'POST' : 'GET', headers: { 'X-Tenant-Id': tenant, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined })
      .then(function (response) { return response.text().then(function (text) {
        var data; try { data = JSON.parse(text); } catch (_) { data = {detail: text}; }
        if (!response.ok) throw new Error('HTTP ' + response.status + '：' + String(data.detail || text));
        return data;
      }); });
  }
  buttons.filter(function (b) { return b.dataset.ops; }).forEach(function (button) {
    button.addEventListener('click', function () {
      try {
        var kind = button.dataset.ops, unit = value('ops-unit'), candidate = value('ops-candidate');
        var body = {operatorId: value('proto-operator'), shiftId: value('proto-shift'), idempotencyKey: value('ops-key')};
        var path;
        if (kind === 'cost') { path = '/units/' + encodeURIComponent(unit) + '/actual-costs'; body.source = value('ops-source'); body.currency = value('ops-currency'); body.components = json('ops-components'); if (value('ops-remnant')) body.remnantReturnId = value('ops-remnant'); }
        if (kind === 'pack') { path = '/units/' + encodeURIComponent(unit) + '/packaging-checklists'; body.source = value('ops-source'); body.observed = json('ops-observed'); body.observations = json('ops-observations'); }
        if (kind === 'decision') { path = '/units/' + encodeURIComponent(unit) + '/decisions'; body.decision = value('ops-decision'); body.reason = value('ops-reason'); if (body.decision === 'CREATE_ECO') body.changes = json('ops-changes'); }
        if (kind === 'eco') { path = '/candidates/' + encodeURIComponent(candidate) + '/ecos'; body.reason = value('ops-reason'); body.classification = value('ops-classification'); body.changes = json('ops-changes'); }
        snapshot = {path: '/api/prototypes' + path, tenant: value('proto-tenant') || 'sonaqueen-home', body: body};
        el('ops-summary').textContent = JSON.stringify(snapshot, null, 2);
        status(''); lock(true); dialog.returnValue = ''; dialog.showModal();
      } catch (e) { status('輸入錯誤：' + e.message); }
    });
  });
  el('ops-cancel').addEventListener('click', function () { snapshot = null; dialog.close(); lock(false); });
  dialog.addEventListener('cancel', function (event) { if (el('ops-submit').disabled) { event.preventDefault(); return; } snapshot = null; lock(false); });
  el('ops-submit').addEventListener('click', function () {
    if (!snapshot) return;
    var snap = snapshot; snapshot = null; el('ops-submit').disabled = true; el('ops-cancel').disabled = true;
    request(snap.path, snap.tenant, snap.body).then(function (data) { el('ops-result').textContent = JSON.stringify(data, null, 2); status('已收到回應；請檢查結果狀態。'); }, function (err) { status('作業失敗：' + err.message); })
      .finally(function () { el('ops-submit').disabled = false; el('ops-cancel').disabled = false; dialog.close(); lock(false); });
  });
  el('ops-list').addEventListener('click', function () { lock(true); request('/api/prototypes/ecos', (value('proto-tenant') || 'sonaqueen-home')).then(function (data) { el('ops-result').textContent = JSON.stringify(data, null, 2); status('ECO 列表'); }, function (err) { status('載入失敗：' + err.message); }).finally(function () { lock(false); }); });
}());
