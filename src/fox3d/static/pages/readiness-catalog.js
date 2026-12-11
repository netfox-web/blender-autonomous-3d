// Tenant catalog drafts — Traditional Chinese workbench; values pinned at confirm.
(function () {
  'use strict';
  var commerce = document.getElementById('commerce');
  if (!commerce) return;

  var section = document.createElement('section');
  section.className = 'rd-section';
  section.id = 'catalog';
  commerce.parentNode.insertBefore(section, commerce);

  function node(tag, text, parent) {
    var el = document.createElement(tag);
    if (text) el.textContent = text;
    (parent || section).appendChild(el);
    return el;
  }

  function field(label, placeholder, inputType) {
    var wrap = node('label', label, section);
    wrap.className = 'rd-field';
    var el = node(inputType || 'input', '', wrap);
    if (placeholder && el.placeholder !== undefined) el.placeholder = placeholder;
    return el;
  }

  node('h2', '租戶商品目錄草稿');
  node('p', '此區僅管理 DRAFT 草稿與查詢，不會啟動機台或宣稱正式上架。MOCK／BLOCKED／PARTIAL 會明確標示。').className = 'rd-muted';

  var skuHead = node('div', '', section);
  skuHead.className = 'rd-sec-head';
  node('h3', 'SKU 草稿列表', skuHead).style.margin = '0';
  var refresh = node('button', '重新查詢目錄', skuHead);
  refresh.type = 'button';
  refresh.className = 'rd-btn';

  var skuStatus = node('p', '尚未載入', section);
  skuStatus.className = 'rd-muted';
  var skuWrap = node('div', '', section);
  skuWrap.className = 'rd-table-wrap';
  skuWrap.hidden = true;
  var skuTable = node('table', '', skuWrap);
  skuTable.className = 'rd-table';
  skuTable.setAttribute('aria-label', 'SKU 草稿');

  var releaseStatus = node('p', '', section);
  releaseStatus.className = 'rd-muted';
  releaseStatus.hidden = true;
  var releaseWrap = node('div', '', section);
  releaseWrap.className = 'rd-table-wrap';
  releaseWrap.hidden = true;
  var releaseTable = node('table', '', releaseWrap);
  releaseTable.className = 'rd-table';
  releaseTable.setAttribute('aria-label', '發行草稿');

  node('h3', '新增 SKU 草稿', section).className = 'rd-sub';
  var source = node('select', '', section);
  source.className = 'rd-field';
  source.setAttribute('aria-label', '來源類型');
  ['kd', 'retail', 'acrylic', 'packaging', 'factory', 'portfolio'].forEach(function (v) {
    var o = node('option', v, source);
    o.value = v;
  });
  var sourceId = field('來源 ID（productId／runId／candidateId 等）', '來源 ID');
  var create = node('button', '建立 SKU 草稿', section);
  create.type = 'button';
  create.className = 'rd-btn rd-btn-accent';

  node('h3', '發行草稿', section).className = 'rd-sub';
  var name = field('發行名稱', '名稱');
  var skuIds = field('SKU ID（逗號分隔）', 'SKU ID');
  var key = field('冪等鍵', '唯一鍵');
  var release = node('button', '建立發行草稿', section);
  release.type = 'button';
  release.className = 'rd-btn rd-btn-accent';

  var releaseId = field('發行 ID', '要取代的發行 ID');
  var successor = field('後繼發行 ID', '後繼發行 ID');
  var supersede = node('button', '取代發行', section);
  supersede.type = 'button';
  supersede.className = 'rd-btn';

  node('h3', '出版包預覽', section).className = 'rd-sub';
  var publicationId = field('出版包 SKU ID', '出版包 SKU ID');
  var publication = node('button', '查看出版包草稿', section);
  publication.type = 'button';
  publication.className = 'rd-btn';

  var actionStatus = node('p', '', section);
  actionStatus.className = 'rd-muted';
  actionStatus.hidden = true;
  var publicationPanel = node('div', '', section);
  publicationPanel.id = 'rd-catalog-publication';
  publicationPanel.hidden = true;

  var dialog = node('dialog', '', section);
  dialog.style.maxWidth = '90vw';
  node('p', '請確認以下內容後再送出（欄位已快照，對話框開啟後修改表單不會影響此次請求）。', dialog).className = 'rd-muted';
  var snapshot = node('pre', '', dialog);
  snapshot.className = 'rd-snap';
  var dialogError = node('p', '', dialog);
  dialogError.setAttribute('role', 'alert');
  var confirm = node('button', '確認', dialog);
  confirm.type = 'button';
  confirm.className = 'rd-btn rd-btn-accent';
  var cancel = node('button', '取消', dialog);
  cancel.type = 'button';
  cancel.className = 'rd-btn';

  var pending = null;
  var catalogEpoch = 0;
  var listGen = 0, publicationGen = 0;

  function tenant() {
    return document.getElementById('rd-tenant').value.trim() || 'sonaqueen-home';
  }

  function clearCatalogView() {
    skuStatus.textContent = '尚未載入';
    skuWrap.hidden = true;
    releaseStatus.hidden = true;
    releaseStatus.textContent = '';
    releaseWrap.hidden = true;
    publicationPanel.hidden = true;
    while (publicationPanel.firstChild) publicationPanel.removeChild(publicationPanel.firstChild);
    clearActionStatus();
  }

  function assemblyStepRows(asm) {
    var raw = asm.steps || (asm.pack && asm.pack.steps) || [];
    if (raw && typeof raw === 'object' && !Array.isArray(raw) && Array.isArray(raw.steps)) {
      raw = raw.steps;
    }
    return Array.isArray(raw) ? raw : [];
  }

  function assemblyStepText(step) {
    if (typeof step === 'string') return step;
    if (!step || typeof step !== 'object' || Array.isArray(step)) return '步驟資料不完整';
    var parts = [];
    function scalar(value) {
      return typeof value === 'string' || typeof value === 'number' ? String(value) : '';
    }
    var number = scalar(step.step);
    var title = scalar(step.title) || scalar(step.name);
    if (number) parts.push('步驟 ' + number);
    if (title) parts.push(title);
    [['inputs', '零件'], ['connectors', '連接件'], ['tools', '工具']].forEach(function (field) {
      if (!Array.isArray(step[field[0]])) return;
      var values = step[field[0]].map(scalar).filter(function (value) { return value !== ''; });
      if (values.length) parts.push(field[1] + '：' + values.join('、'));
    });
    var warning = scalar(step.warning);
    if (warning) parts.push('警告：' + warning);
    return parts.length ? parts.join(' · ') : '步驟資料不完整';
  }

  function labelTag(lbl) {
    if (!lbl) return '';
    var u = String(lbl).toUpperCase();
    if (u === 'MOCK' || u === 'BLOCKED' || u.indexOf('BLOCKED') === 0 || u === 'PARTIAL' || u === 'REAL' || u === 'STUB' || u === 'DRAFT') {
      return 'lbl-' + u.replace(/[^A-Z_]/g, '_').replace(/^BLOCKED.*/, 'BLOCKED');
    }
    return 'lbl-' + u.replace(/[^A-Z_]/g, '_');
  }

  function appendTag(parent, text, lbl) {
    var span = document.createElement('span');
    span.className = 'rd-tag ' + labelTag(lbl || text);
    span.textContent = text;
    parent.appendChild(span);
    return span;
  }

  function request(path, method, body, tid) {
    return fetch('/api/readiness/catalog' + path, {
      method: method,
      headers: { 'X-Tenant-Id': tid, 'Content-Type': 'application/json', Accept: 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    }).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) throw new Error(data.detail || data.error || '請求失敗');
        return data;
      });
    });
  }

  function showError(e) {
    var msg = '失敗：' + (e && e.message ? e.message : String(e));
    actionStatus.hidden = false;
    actionStatus.textContent = msg;
    actionStatus.classList.add('err');
    if (dialog.open) dialogError.textContent = msg;
  }

  function clearActionStatus() {
    actionStatus.hidden = true;
    actionStatus.textContent = '';
    actionStatus.classList.remove('err');
  }

  function isSuccessLabel(lbl) {
    if (!lbl) return false;
    var u = String(lbl).toUpperCase();
    return u !== 'MOCK' && u !== 'STUB' && u !== 'PARTIAL' && u !== 'DRAFT' && u.indexOf('BLOCKED') !== 0;
  }

  function renderActionResult(data) {
    clearActionStatus();
    actionStatus.hidden = false;
    publicationPanel.hidden = true;
    var root = document.createDocumentFragment();
    var p = document.createElement('p');
    p.textContent = '操作結果：';
    root.appendChild(p);
    if (data.skuId) {
      appendTag(p, data.status || 'DRAFT', data.status || 'DRAFT');
      p.appendChild(document.createTextNode(' SKU ' + data.skuId + '（草稿，非上架成功）'));
    } else if (data.releaseId) {
      var st = data.status === 'superseded' ? '已取代' : '草稿';
      appendTag(p, st, data.status === 'superseded' ? 'BLOCKED' : 'DRAFT');
      p.appendChild(document.createTextNode(' 發行 ' + data.releaseId));
    } else if (data.stale !== undefined) {
      appendTag(p, '已取代（stale）', 'PARTIAL');
      p.appendChild(document.createTextNode(' 取代紀錄已寫入'));
    } else {
      p.appendChild(document.createTextNode(JSON.stringify(data)));
    }
    actionStatus.textContent = '';
    actionStatus.appendChild(root);
  }

  function fillTable(table, headers, rows) {
    while (table.firstChild) table.removeChild(table.firstChild);
    var thead = document.createElement('thead');
    var hr = document.createElement('tr');
    headers.forEach(function (h) {
      var th = document.createElement('th');
      th.textContent = h;
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tb = document.createElement('tbody');
    rows.forEach(function (cells) {
      var tr = document.createElement('tr');
      cells.forEach(function (cell) {
        var td = document.createElement('td');
        if (cell && cell.nodeType === 1) td.appendChild(cell);
        else td.textContent = cell == null ? '' : String(cell);
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    table.appendChild(tb);
  }

  function renderCatalogLists(skus, releases) {
    if (!skus.length) {
      skuStatus.textContent = '目前沒有 SKU 草稿。';
      skuWrap.hidden = true;
    } else {
      skuStatus.textContent = '共 ' + skus.length + ' 筆 SKU 草稿。';
      skuWrap.hidden = false;
      fillTable(
        skuTable,
        ['SKU ID', '來源', '工程雜湊', '狀態'],
        skus.map(function (s) {
          var st = document.createElement('span');
          appendTag(st, s.status || 'DRAFT', s.status || 'DRAFT');
          return [s.skuId, s.source + ' / ' + s.sourceId, s.engineeringHash || '—', st];
        })
      );
    }
    if (!releases.length) {
      releaseStatus.hidden = false;
      releaseStatus.textContent = '目前沒有發行草稿。';
      releaseWrap.hidden = true;
    } else {
      releaseStatus.hidden = false;
      releaseStatus.textContent = '共 ' + releases.length + ' 筆發行草稿。';
      releaseWrap.hidden = false;
      fillTable(
        releaseTable,
        ['發行 ID', '名稱', '狀態', '後繼'],
        releases.map(function (r) {
          var superseded = r.status === 'superseded';
          var st = document.createElement('span');
          appendTag(st, superseded ? '已取代（stale）' : '草稿', superseded ? 'PARTIAL' : 'DRAFT');
          return [r.releaseId, r.name || '—', st, r.supersededBy || '—'];
        })
      );
    }
  }

  function renderPublication(data) {
    publicationPanel.hidden = false;
    while (publicationPanel.firstChild) publicationPanel.removeChild(publicationPanel.firstChild);
    node('h3', '出版包預覽（草稿）', publicationPanel);
    var top = node('p', '', publicationPanel);
    appendTag(top, data.label || 'DRAFT', data.label || 'DRAFT');
    top.appendChild(document.createTextNode(
      data.liveMachineControl ? '（警告：liveMachineControl）' : ' · 機台控制關閉 · 非上架成功'
    ));
    if (data.label && !isSuccessLabel(data.label)) {
      var warn = node('p', '此出版包標籤為非正式就緒狀態，不可視為上架完成。', publicationPanel);
      warn.className = 'rd-muted';
    }
    var pub = data.publication || {};
    var eng = node('p', '', publicationPanel);
    eng.appendChild(document.createTextNode('工程雜湊：'));
    var code = document.createElement('code');
    code.textContent = pub.engineeringHash || '—';
    eng.appendChild(code);

    var w3 = data.web3d || {};
    var wRow = node('p', '', publicationPanel);
    wRow.appendChild(document.createTextNode('Web3D：'));
    appendTag(wRow, w3.label || 'STUB', w3.label || 'STUB');
    if (w3.manifestId) {
      wRow.appendChild(document.createTextNode(' · manifest '));
      var mid = document.createElement('code');
      mid.textContent = w3.manifestId;
      wRow.appendChild(mid);
    }

    var asm = data.assembly;
    if (asm) {
      var aRow = node('p', '', publicationPanel);
      aRow.appendChild(document.createTextNode('組裝摘要：'));
      appendTag(aRow, asm.label || 'PARTIAL', asm.label || 'PARTIAL');
      var steps = assemblyStepRows(asm);
      if (steps.length) {
        var ul = node('ul', '', publicationPanel);
        steps.slice(0, 8).forEach(function (step) {
          node('li', assemblyStepText(step), ul);
        });
      } else {
        node('p', '（尚無組裝步驟明細）', publicationPanel).className = 'rd-muted';
      }
    } else {
      node('p', '組裝摘要：尚無資料', publicationPanel).className = 'rd-muted';
    }

    var ar = data.ar || {};
    if (ar.label) {
      var arRow = node('p', '', publicationPanel);
      arRow.appendChild(document.createTextNode('AR 匯出邊界：'));
      appendTag(arRow, ar.label, ar.label);
    }
  }

  function ask(path, body) {
    dialogError.textContent = '';
    clearActionStatus();
    if (dialog.open || confirm.disabled) return;
    pending = { path: path, body: body, tenant: tenant() };
    [source, sourceId, name, skuIds, key, releaseId, successor, document.getElementById('rd-tenant')].forEach(function (el) { el.disabled = true; });
    snapshot.textContent = JSON.stringify(pending, null, 2);
    dialog.returnValue = '';
    dialog.showModal();
  }

  create.onclick = function () {
    ask('/skus', { source: source.value, sourceId: sourceId.value.trim() });
  };
  release.onclick = function () {
    ask('/releases', {
      name: name.value.trim(),
      skuIds: skuIds.value.split(',').map(function (x) { return x.trim(); }).filter(Boolean),
      idempotencyKey: key.value.trim(),
    });
  };
  supersede.onclick = function () {
    ask('/releases/' + encodeURIComponent(releaseId.value.trim()) + '/supersede', { successor: successor.value.trim() });
  };

  dialog.addEventListener('close', function () {
    if (!confirm.disabled) {
      pending = null;
      [source, sourceId, name, skuIds, key, releaseId, successor, document.getElementById('rd-tenant')].forEach(function (el) { el.disabled = false; });
    }
  });

  dialog.addEventListener('cancel', function (event) {
    if (confirm.disabled) event.preventDefault();
  });
  cancel.onclick = function () {
    if (!confirm.disabled) dialog.close();
  };
  confirm.onclick = function () {
    var pinned = pending;
    if (!pinned || confirm.disabled) return;
    confirm.disabled = true;
    cancel.disabled = true;
    request(pinned.path, 'POST', pinned.body, pinned.tenant)
      .then(function (data) {
        dialog.close();
        renderActionResult(data);
        return refreshCatalog();
      })
      .catch(showError)
      .finally(function () {
        confirm.disabled = false;
        cancel.disabled = false;
        if (!dialog.open) {
          pending = null;
          [source, sourceId, name, skuIds, key, releaseId, successor, document.getElementById('rd-tenant')].forEach(function (el) { el.disabled = false; });
        }
      });
  };

  function refreshCatalog() {
    var tid = tenant();
    var epoch = catalogEpoch, gen = ++listGen;
    skuWrap.hidden = true; releaseWrap.hidden = true;
    skuStatus.textContent = '載入中…'; releaseStatus.hidden = true;
    refresh.disabled = true;
    return Promise.all([request('/skus', 'GET', null, tid), request('/releases', 'GET', null, tid)])
      .then(function (parts) {
        if (gen !== listGen || epoch !== catalogEpoch || tid !== tenant()) return;
        renderCatalogLists(parts[0].items || [], parts[1].items || []);
      })
      .catch(function (e) { if (gen === listGen && epoch === catalogEpoch && tid === tenant()) { skuStatus.textContent = '載入失敗'; showError(e); } })
      .finally(function () {
        if (gen === listGen && epoch === catalogEpoch) refresh.disabled = false;
      });
  }

  publication.onclick = function () {
    var tid = tenant();
    var sid = publicationId.value.trim();
    if (!sid) {
      showError(new Error('請輸入 SKU ID'));
      return;
    }
    publication.disabled = true;
    clearActionStatus();
    var epoch = catalogEpoch, gen = ++publicationGen;
    publicationPanel.hidden = true;
    actionStatus.hidden = false; actionStatus.textContent = '載入中…';
    request('/skus/' + encodeURIComponent(sid) + '/publication', 'GET', null, tid)
      .then(function (data) {
        if (gen !== publicationGen || epoch !== catalogEpoch || tid !== tenant()) return;
        renderPublication(data);
        actionStatus.hidden = false;
        actionStatus.textContent = '已載入出版包草稿預覽。';
        actionStatus.classList.remove('err');
      })
      .catch(function (e) { if (gen === publicationGen && epoch === catalogEpoch && tid === tenant()) showError(e); })
      .finally(function () {
        if (gen === publicationGen && epoch === catalogEpoch) publication.disabled = false;
      });
  };

  refresh.onclick = function () {
    refreshCatalog();
  };

  var tenantEl = document.getElementById('rd-tenant');
  if (tenantEl) {
    tenantEl.addEventListener('change', function () {
      catalogEpoch += 1;
      clearCatalogView();
      refresh.disabled = false;
      publication.disabled = false;
    });
  }

  refreshCatalog();
}());