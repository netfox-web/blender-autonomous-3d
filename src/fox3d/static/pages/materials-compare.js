// Tenant-scoped conservation and custom nesting comparison.
(function () {
  'use strict';
  var panel = document.getElementById('panel-nesting');
  var sheets = document.getElementById('panel-sheets');
  if (!panel || !sheets) return;
  function element(tag, text) {
    var node = document.createElement(tag);
    if (text != null) node.textContent = text;
    return node;
  }
  function tenant() { return document.getElementById('mt-tenant').value.trim() || 'sonaqueen-home'; }
  function request(path, options, pinnedTenant) {
    options = options || {};
    options.headers = { 'X-Tenant-Id': pinnedTenant || tenant(), 'Content-Type': 'application/json' };
    return fetch(path, options).then(function (r) {
      if (!r.ok) throw new Error('請求失敗 (' + r.status + ')');
      return r.json();
    });
  }
  var summary = element('p', '守恆摘要載入中…');
  summary.setAttribute('role', 'status');
  sheets.insertBefore(summary, sheets.firstChild);
  var seq = 0;
  function refresh() {
    var current = ++seq;
    summary.textContent = '守恆摘要載入中…';
    request('/api/materials/conservation').then(function (data) {
      if (current === seq) summary.textContent = data.ok === true ? '守恆：正常（' + data.lots.length + ' 批）' : '不守恆：請檢查材料批次';
    }).catch(function () { if (current === seq) summary.textContent = '守恆摘要載入失敗，請重新載入'; });
  }
  document.getElementById('mt-refresh').addEventListener('click', refresh);
  document.getElementById('mt-tenant').addEventListener('input', function () {
    comparisonGeneration++;
    output.textContent = '';
    refresh();
  });
  refresh();
  var section = element('section');
  section.style.cssText = 'max-width:100%;min-width:0;overflow-wrap:anywhere';
  section.appendChild(element('h2', '自訂板件比較'));
  section.appendChild(element('p', '貼上 JSON 板件陣列，例如 [{"length":600,"width":400,"quantity":2}]。僅供排版比較，不控制機台。'));
  var input = element('textarea');
  input.setAttribute('aria-label', '板件 JSON');
  input.rows = 5; input.value = '[{"length":600,"width":400,"quantity":2}]';
  input.style.cssText = 'box-sizing:border-box;width:100%;max-width:100%';
  section.appendChild(input);
  var fields = {};
  [['length', '板長 mm', 2440], ['width', '板寬 mm', 1220], ['thickness', '厚度 mm', 18], ['kerf', '鋸縫 mm', 4], ['seed', '種子', 'comparison']].forEach(function (entry) {
    var label = element('label', entry[1] + ' '), field = element('input');
    field.type = entry[0] === 'seed' ? 'text' : 'number'; field.value = entry[2];
    field.style.cssText = 'max-width:100%;box-sizing:border-box';
    label.style.cssText = 'display:block;margin:.5em 0'; label.appendChild(field); section.appendChild(label); fields[entry[0]] = field;
  });
  var grain = element('select'); grain.setAttribute('aria-label', '板材紋理');
  [['none', '無紋理'], ['length', '長度方向'], ['width', '寬度方向']].forEach(function (v) { var o = element('option', v[1]); o.value = v[0]; grain.appendChild(o); });
  var grainLabel = element('label', '板材紋理 '); grainLabel.style.cssText = 'display:block;margin:.5em 0';
  grainLabel.appendChild(grain); section.appendChild(grainLabel);
  var objective = element('select'); objective.setAttribute('aria-label', '最佳化目標');
  [['multi', '綜合'], ['reusable_offcut', '可再利用餘料']].forEach(function (v) { var o = element('option', v[1]); o.value = v[0]; objective.appendChild(o); });
  section.appendChild(objective);
  var button = element('button', '比較'); button.type = 'button'; section.appendChild(button);
  var output = element('pre'); output.setAttribute('role', 'status'); output.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%'; section.appendChild(output);
  panel.appendChild(section);
  var attempt = null, comparisonGeneration = 0;
  button.addEventListener('click', function () {
    var body;
    try {
      body = { panels: JSON.parse(input.value), sheet: { length: Number(fields.length.value), width: Number(fields.width.value), thickness: Number(fields.thickness.value), grain: grain.value }, kerfMm: Number(fields.kerf.value), seed: fields.seed.value, objective: objective.value };
    } catch (e) { output.textContent = '板件 JSON 格式錯誤'; return; }
    var pinnedTenant = tenant(), generation = comparisonGeneration, fingerprint = JSON.stringify(body) + pinnedTenant;
    if (!attempt || attempt.fingerprint !== fingerprint) attempt = { fingerprint: fingerprint, key: 'compare-' + Date.now() + '-' + Math.random().toString(36).slice(2) };
    body.idempotencyKey = attempt.key;
    button.disabled = true; output.textContent = '比較中…';
    request('/api/nesting/comparisons', { method: 'POST', body: JSON.stringify(body) }, pinnedTenant).then(function (data) {
      if (generation !== comparisonGeneration || tenant() !== pinnedTenant) return;
      var b = data.baseline, v = data.v3;
      var verdict = v.scored.veto || v.fallbackToBaseline || v.sheetCount > b.sheetCount ? '不可判定 V3 較優' : (v.sheetCount < b.sheetCount ? 'V3 使用較少板材' : '板材數相同');
      output.textContent = verdict + '\n基準：' + JSON.stringify(b, null, 2) + '\nV3：' + JSON.stringify(v, null, 2) + '\n設定雜湊：' + data.configHash;
    }).catch(function (error) { if (generation === comparisonGeneration && tenant() === pinnedTenant) output.textContent = '比較失敗：' + error.message; }).finally(function () { button.disabled = false; });
  });
}());
