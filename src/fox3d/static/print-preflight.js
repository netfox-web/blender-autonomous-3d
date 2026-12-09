'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const dialog = $('pf-dialog');
  let snapshot = null;
  let busy = false;
  $('pf-open').addEventListener('click', () => {
    const width = Number($('pf-width').value), height = Number($('pf-height').value);
    if (!$('pf-asset').value.trim() || !Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0 || width > 5000 || height > 5000) {
      $('pf-result').textContent = '請填寫圖稿 ID 和有效表面尺寸'; return;
    }
    snapshot = {idempotencyKey: crypto.randomUUID(), assetId: $('pf-asset').value.trim(), widthMm: width, heightMm: height, fit: $('pf-fit').value};
    if ($('pf-sku').value.trim()) snapshot.sku = $('pf-sku').value.trim();
    $('pf-summary').textContent = `確認檢查 ${snapshot.assetId}，${width} × ${height} mm，${snapshot.fit}，SKU：${snapshot.sku || '無'}`;
    dialog.returnValue = '';
    dialog.showModal();
  });
  $('pf-cancel').addEventListener('click', () => { if (!busy) dialog.close(); });
  dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
  $('pf-confirm').addEventListener('click', async () => {
    if (busy || !snapshot) return;
    busy = true; $('pf-confirm').disabled = true; $('pf-cancel').disabled = true; $('pf-open').disabled = true;
    try {
      const response = await fetch('/api/print-workspace/preflight/checks', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Tenant-Id': 'sonaqueen-home'}, body: JSON.stringify(snapshot)});
      if (!response.ok) throw new Error('預檢失敗，請確認輸入後重試');
      const data = await response.json();
      const ready = data.printReady === true && data.ok === true && data.artworkPreflight?.ok === true && !(data.blockers || []).includes('BLOCKED_PLACEMENT');
      $('pf-result').textContent = `${ready ? '條件符合（仍需完整預檢）' : '不可送印'}；DPI：${data.dpi ?? '未知'}（${data.dpiLabel}）；阻斷碼：${(data.blockers || []).join('、') || '無'}；${data.printPreflight}；未經實體印刷驗證`;
      dialog.close();
    } catch (error) { $('pf-result').textContent = '網路或預檢錯誤，請重試'; }
    finally { busy = false; $('pf-confirm').disabled = false; $('pf-cancel').disabled = false; $('pf-open').disabled = false; }
  });
})();
