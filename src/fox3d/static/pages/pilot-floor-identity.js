// Manual identity is an operational record, not authentication or machine authorization.
(() => {
  const root = document.querySelector('#panel-operator');
  const tenant = document.querySelector('#pf-tenant');
  if (!root || !tenant) return;
  const el = (tag, text) => { const n = document.createElement(tag); if (text != null) n.textContent = text; return n; };
  const section = el('section');
  section.style.cssText = 'max-width:100%;min-width:0;overflow-wrap:anywhere';
  section.append(el('h2', '作業員與班次（MANUAL_IDENTITY）'));
  const status = el('p'); status.setAttribute('role', 'status'); section.append(status);
  const list = el('div'); section.append(list);
  const shifts = el('div'); section.append(shifts);
  const input = (label, placeholder) => {
    const wrap = el('label', label + ' '); const field = el('input');
    field.placeholder = placeholder; field.maxLength = 120; wrap.append(field); section.append(wrap); return field;
  };
  const name = input('姓名', '作業員姓名');
  const station = input('站點', '站點編號');
  const wo = input('工單', '工單編號');
  const steps = el('div');
  const dialog = el('dialog'); dialog.style.cssText = 'max-width:90vw;overflow-wrap:anywhere';
  const summary = el('p'); const yes = el('button', '確認'); const no = el('button', '取消');
  yes.type = no.type = 'button'; dialog.append(summary, yes, no); section.append(dialog);
  let committedTenant;
  const attempts = new Map();
  const request = async (path, options = {}, tid = committedTenant) => {
    const response = await fetch(path, { ...options, headers: {'X-Tenant-Id': tid, 'Content-Type': 'application/json'} });
    if (!response.ok) throw new Error(`請求失敗 (${response.status})`);
    return response.json();
  };
  const confirmAction = (button, description, path, body, onSuccess) => {
    const tid = committedTenant; const snapshot = JSON.stringify(body);
    const controls = [...section.querySelectorAll('input, button'), tenant];
    controls.forEach(c => { c.disabled = true; }); yes.disabled = no.disabled = false;
    summary.textContent = `${description}（租戶：${tid}）`;
    dialog.returnValue = '';
    const unlock = () => controls.forEach(c => { c.disabled = false; });
    let pending = false;
    no.onclick = () => dialog.close();
    dialog.oncancel = event => { if (pending) event.preventDefault(); };
    dialog.onclose = unlock;
    yes.onclick = async () => {
      pending = true; yes.disabled = no.disabled = true;
      try {
        const result = await request(path, {method: 'POST', body: snapshot}, tid);
        if (result.status === 'BLOCKED' || result.stale === true || result.valid === false) throw new Error('工單已過期或遭封鎖');
        if (body.idempotencyKey) {
          const {idempotencyKey, ...values} = body;
          attempts.delete(JSON.stringify([tid, path, ...Object.values(values)]));
        }
        dialog.close(); status.textContent = '已儲存'; await refresh();
        if (onSuccess) onSuccess(result, tid);
      } catch (err) { status.textContent = `操作失敗：${err.message}`; pending = false; yes.disabled = no.disabled = false; }
    };
    dialog.showModal();
  };
  const button = (label, fn) => { const b = el('button', label); b.type = 'button'; b.onclick = () => fn(b); return b; };
  const key = (path, ...values) => {
    const attempt = JSON.stringify([committedTenant, path, ...values]);
    if (!attempts.has(attempt)) attempts.set(attempt, crypto.randomUUID());
    return attempts.get(attempt);
  };
  section.append(button('註冊作業員', b => confirmAction(b, `註冊 ${name.value}`, '/api/pilot/operator/operators',
    {displayName: name.value, idempotencyKey: key('/api/pilot/operator/operators', name.value)})));
  section.append(button('查詢工單步驟', async b => {
    b.disabled = true; steps.textContent = ''; publication.replaceChildren();
    const current = generation; const tid = committedTenant;
    try {
      const data = await request(`/api/pilot/work-orders/${encodeURIComponent(wo.value)}/traveler`, {}, tid);
      if (current !== generation) return;
      steps.append(el('p', data.stale || !data.valid ? '工單資訊已過期或無效' : '工單步驟（不授權作業）'));
      for (const step of data.operations || []) steps.append(el('p', `${step.seq}. ${step.operation} — ${step.status}`));
    } catch (err) { if (current === generation) steps.textContent = `查詢失敗：${err.message}`; }
    finally { b.disabled = false; }
  }));
  const publication = el('div');
  section.append(button('發佈工單', b => {
    const id = wo.value;
    const path = `/api/pilot/work-orders/${encodeURIComponent(id)}/traveler/publish`;
    publication.replaceChildren();
    confirmAction(b, `發佈工單 ${id}`, path, {idempotencyKey: key(path)}, (data, tid) => {
      if (tid !== committedTenant) return;
      if (!data.assetId || !data.sha256 || data.downloadUrl !== '/api/assets/' + data.assetId) {
        status.textContent = '發佈失敗：回應格式錯誤'; return;
      }
      publication.append(el('p', `已發佈，SHA-256：${data.sha256}`));
      const download = el('a', '下載工單'); download.href = '#';
      download.onclick = async event => {
        event.preventDefault(); download.removeAttribute('href');
        try {
          const response = await fetch(data.downloadUrl, {headers: {'X-Tenant-Id': tid}});
          if (!response.ok) throw new Error(`請求失敗 (${response.status})`);
          const url = URL.createObjectURL(await response.blob());
          const link = el('a'); link.href = url; link.download = 'traveler.html'; link.click();
          setTimeout(() => URL.revokeObjectURL(url), 0);
        } catch (err) { status.textContent = `下載失敗：${err.message}`; }
        finally { download.href = '#'; }
      };
      publication.append(download);
    });
  }));
  section.append(steps, publication); root.append(section);
  let generation = 0;
  async function refresh() {
    const current = ++generation;
    const tid = committedTenant;
    steps.replaceChildren(); publication.replaceChildren();
    try {
      const [ops, sessions] = await Promise.all([request('/api/pilot/operator/operators', {}, tid), request('/api/pilot/operator/shifts', {}, tid)]);
      if (current !== generation) return;
      if (!Array.isArray(ops.items) || !Array.isArray(sessions.items)) throw new Error('清單格式錯誤');
      list.replaceChildren(); shifts.replaceChildren();
      for (const op of ops.items) {
        const row = el('p', `${op.displayName} (${op.operatorId}) — ${op.enabled ? '啟用' : '停用'} `);
        row.append(button(op.enabled ? '停用' : '啟用', b => confirmAction(b, `變更 ${op.displayName} 的啟用狀態`,
          `/api/pilot/operator/operators/${encodeURIComponent(op.operatorId)}/enabled`, {enabled: !op.enabled})));
        row.append(button('開班', b => confirmAction(b, `${op.displayName} 在 ${station.value} 開班`,
          '/api/pilot/operator/shifts', {operatorId: op.operatorId, stationId: station.value, idempotencyKey: key('/api/pilot/operator/shifts', op.operatorId, station.value)})));
        list.append(row);
      }
      for (const shift of sessions.items) {
        const row = el('p', `${shift.operatorId} / ${shift.stationId} — ${shift.status} `);
        if (shift.status === 'OPEN') row.append(button('收班', b => confirmAction(b, `收班 ${shift.shiftId}`,
          `/api/pilot/operator/shifts/${encodeURIComponent(shift.shiftId)}/close`, {operatorId: shift.operatorId})));
        shifts.append(row);
      }
    } catch (err) { if (current === generation) status.textContent = `載入失敗：${err.message}`; }
  }
  document.addEventListener('pilot-floor-tenant-committed', event => {
    if (committedTenant !== event.detail) { list.replaceChildren(); shifts.replaceChildren(); }
    committedTenant = event.detail;
    refresh();
  });
  const init = () => { committedTenant = tenant.value.trim() || 'sonaqueen-home'; refresh(); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
