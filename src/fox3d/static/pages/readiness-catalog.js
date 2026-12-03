// Tenant catalog drafts: all submitted values are pinned at confirmation time.
(function () {
  'use strict';
  var commerce = document.getElementById('commerce');
  if (!commerce) return;
  var section = document.createElement('section');
  section.className = 'rd-section';
  section.id = 'rd-catalog';
  commerce.parentNode.insertBefore(section, commerce);
  function node(tag, text, parent) {
    var el = document.createElement(tag);
    if (text) el.textContent = text;
    (parent || section).appendChild(el);
    return el;
  }
  function input(label, placeholder) {
    var wrap = node('label', label); wrap.className = 'rd-field';
    var field = node('input', '', wrap); field.placeholder = placeholder; return field;
  }
  node('h2', '租戶商品目錄草稿');
  node('p', 'DRAFT / STUB / PARTIAL：不會控制機台或產生算圖。');
  var source = node('select'); source.setAttribute('aria-label', '來源');
  ['kd', 'retail', 'acrylic', 'packaging'].forEach(function (v) { var o = node('option', v, source); o.value = v; });
  var sourceId = input('來源 ID', '來源 ID');
  var create = node('button', '建立 SKU 草稿'); create.type = 'button';
  var name = input('發行名稱', '名稱');
  var skuIds = input('SKU ID（逗號分隔）', 'SKU ID');
  var key = input('冪等鍵', '唯一鍵');
  var release = node('button', '建立發行草稿'); release.type = 'button';
  var releaseId = input('發行 ID', '要取代的發行 ID');
  var successor = input('後繼發行 ID', '後繼發行 ID');
  var supersede = node('button', '取代發行'); supersede.type = 'button';
  var publicationId = input('出版包 SKU ID', 'SKU ID');
  var publication = node('button', '查看出版包草稿'); publication.type = 'button';
  var refresh = node('button', '重新查詢目錄'); refresh.type = 'button';
  var output = node('pre'); output.className = 'rd-out'; output.style.whiteSpace = 'pre-wrap'; output.style.overflowWrap = 'anywhere';
  var dialog = node('dialog'); dialog.style.maxWidth = '90vw';
  var snapshot = node('pre', '', dialog); snapshot.style.whiteSpace = 'pre-wrap'; snapshot.style.overflowWrap = 'anywhere';
  var dialogError = node('p', '', dialog); dialogError.setAttribute('role', 'alert');
  var confirm = node('button', '確認', dialog); confirm.type = 'button';
  var cancel = node('button', '取消', dialog); cancel.type = 'button';
  var pending = null;
  function tenant() { return document.getElementById('rd-tenant').value.trim(); }
  function request(path, method, body, tid) {
    return fetch('/api/readiness/catalog' + path, {method: method, headers: {'X-Tenant-Id': tid, 'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined})
      .then(function (r) { return r.json().then(function (data) { if (!r.ok) throw new Error(data.detail || '請求失敗'); return data; }); });
  }
  function showError(e) { output.textContent = '失敗：' + e.message; if (dialog.open) dialogError.textContent = output.textContent; }
  function ask(path, body) {
    dialogError.textContent = '';
    pending = {path: path, body: body, tenant: tenant()};
    snapshot.textContent = JSON.stringify(pending, null, 2);
    dialog.returnValue = '';
    dialog.showModal();
  }
  create.onclick = function () { ask('/skus', {source: source.value, sourceId: sourceId.value}); };
  release.onclick = function () { ask('/releases', {name: name.value, skuIds: skuIds.value.split(',').map(function (x) { return x.trim(); }), idempotencyKey: key.value}); };
  supersede.onclick = function () { ask('/releases/' + encodeURIComponent(releaseId.value) + '/supersede', {successor: successor.value}); };
  dialog.addEventListener('cancel', function (event) { if (confirm.disabled) event.preventDefault(); });
  cancel.onclick = function () { dialog.close(); };
  confirm.onclick = function () {
    var pinned = pending; confirm.disabled = true; cancel.disabled = true;
    request(pinned.path, 'POST', pinned.body, pinned.tenant).then(function (data) { output.textContent = JSON.stringify(data, null, 2); dialog.close(); }).catch(showError).finally(function () { confirm.disabled = false; cancel.disabled = false; });
  };
  publication.onclick = function () { publication.disabled = true; request('/skus/' + encodeURIComponent(publicationId.value) + '/publication', 'GET', null, tenant()).then(function (data) { output.textContent = JSON.stringify(data, null, 2); }).catch(showError).finally(function () { publication.disabled = false; }); };
  refresh.onclick = function () {
    var tid = tenant(); refresh.disabled = true;
    Promise.all([request('/skus', 'GET', null, tid), request('/releases', 'GET', null, tid)]).then(function (data) {
      output.textContent = JSON.stringify({skus: data[0].items, releases: data[1].items.map(function (r) { return {releaseId: r.releaseId, name: r.name, status: r.status === 'superseded' ? '已取代（stale）' : '草稿', supersededBy: r.supersededBy}; })}, null, 2);
    }).catch(showError).finally(function () { refresh.disabled = false; });
  };
}());
