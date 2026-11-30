(function () {
  'use strict';
  var root = document.createElement('section');
  root.className = 'kd-panel';
  root.id = 'kd-production';
  document.querySelector('main').appendChild(root);
  function node(tag, text, parent) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    parent.appendChild(n);
    return n;
  }
  node('h2', '生產規劃', root);
  node('p', '估算規劃；需求為 MOCK，市場未驗證，不控制機台。', root);
  var message = node('p', '', root);
  message.setAttribute('aria-live', 'polite');
  var batchForm = node('form', null, root);
  batchForm.className = 'kd-form';
  batchForm.addEventListener('submit', function (event) { event.preventDefault(); });
  function input(label, value, parent) {
    var l = node('label', label + ' ', parent || root);
    var i = node('input', null, l);
    i.value = value;
    i.style.maxWidth = '100%';
    return i;
  }
  var sku = input('候選 SKU ID（多個以逗號分隔）', '', batchForm);
  var qty = input('各 SKU 數量（逗號分隔）', '1', batchForm);
  var key = input('批次冪等鍵', '', batchForm);
  var batchId = input('批次 ID', '');
  var quantities = input('報價數量級距', '1,10,50');
  var count = input('最佳化品項數', '1');
  var output = node('div', null, root);
  output.style.minWidth = '0';
  function tenant() { return document.getElementById('kd-tenant-active').textContent.trim(); }
  document.getElementById('kd-refresh').addEventListener('click', function () {
    output.replaceChildren();
    message.textContent = '';
  });
  function show(title, data) {
    var section = node('section', null, output);
    node('h3', title, section);
    var rows = Array.isArray(data.items) ? data.items : (Array.isArray(data.candidates) ? data.candidates : []);
    if (rows.length) {
      var scroll = node('div', null, section);
      scroll.className = 'kd-scroll';
      var table = node('table', null, scroll);
      table.className = 'kd-table';
      var keys = Object.keys(rows[0]);
      var header = node('tr', null, node('thead', null, table));
      keys.forEach(function (k) { node('th', k, header); });
      var tbody = node('tbody', null, table);
      rows.forEach(function (row) {
        var tr = node('tr', null, tbody);
        keys.forEach(function (k) { node('td', typeof row[k] === 'object' ? JSON.stringify(row[k]) : String(row[k] == null ? '' : row[k]), tr); });
      });
    }
    var pre = node('pre', JSON.stringify(data, null, 2), section);
    pre.className = 'kd-out';
    pre.style.whiteSpace = 'pre-wrap';
    pre.style.overflowWrap = 'anywhere';
  }
  function action(label, method, path, payload, parent) {
    var button = node('button', label, parent || root);
    button.type = 'button';
    button.className = 'kd-btn';
    button.addEventListener('click', async function () {
      button.disabled = true;
      message.textContent = '處理中…';
      try {
        var body = payload ? payload() : null;
        var requestTenant = tenant();
        var response = await fetch(path(), {method: method, headers: {'X-Tenant-Id': requestTenant, 'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined});
        var data = await response.json();
        if (requestTenant !== tenant()) return;
        if (!response.ok || data.status === 'BLOCKED' || data.status === 'FAILED') {
          message.textContent = '未完成：' + (data.detail || data.status || response.status);
          return;
        }
        message.textContent = '已取得結果';
        show(label, data);
      } catch (e) { message.textContent = '網路或輸入錯誤：' + String(e); }
      finally { button.disabled = false; }
    });
  }
  action('建立批次', 'POST', function () { return '/api/kd/production-batches'; }, function () {
    var ids = sku.value.split(',').map(function (s) { return s.trim(); });
    var amounts = qty.value.split(',');
    if (ids.length !== amounts.length) throw new Error('SKU 和數量筆數不符');
    return {items: ids.map(function (id, i) { return {skuId: id, qty: Number(amounts[i])}; }), idempotencyKey: key.value};
  }, batchForm);
  action('批次列表與彙總 BOM／五金採購', 'GET', function () { return '/api/kd/production-batches'; });
  action('批次明細與彙總 BOM／五金採購', 'GET', function () { return '/api/kd/production-batches/' + encodeURIComponent(batchId.value.trim()); });
  action('數量級距表', 'GET', function () { return '/api/kd/candidates/' + encodeURIComponent(sku.value.trim()) + '/quantity-breaks?q=' + encodeURIComponent(quantities.value); });
  action('餘料反向研發', 'POST', function () { return '/api/kd/reverse-rd'; }, function () { return {}; });
  action('減廢前後比較', 'POST', function () { return '/api/kd/optimized-board'; }, function () { return {count: Number(count.value)}; });
}());
