'use strict';
(() => {
  const $ = id => document.getElementById(id), familyId='fox3d.family.three_tier_door_cabinet';
  const DEFAULT_TENANT = 'sonaqueen-home';
  const TENANT_KEY = 'fox3d.tenant';
  let activeTenant = DEFAULT_TENANT;
  try {
    const saved = (window.localStorage && window.localStorage.getItem(TENANT_KEY) || '').trim();
    if (saved) activeTenant = saved;
  } catch { /* storage blocked */ }
  if ($('tenant')) $('tenant').value = activeTenant;

  function currentTenant() {
    const raw = ($('tenant') && $('tenant').value || '').trim();
    return raw || activeTenant || DEFAULT_TENANT;
  }

  // Build DOM nodes safely; API strings are only set via textContent / Option / DOM properties.
  function h(tag, props = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null) continue;
      if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k === 'attrs') {
        for (const [ak, av] of Object.entries(v)) el.setAttribute(ak, String(av));
      } else el[k] = v;
    }
    for (const kid of kids) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(typeof kid === 'string' ? document.createTextNode(kid) : kid);
    }
    return el;
  }

  let current = null, generation = null, serial = 0, statusSerial = 0, timer = null;
  let busy = false, exportBusy = false, confirmOpen = false, confirmInFlight = false, confirmSnapshot = null;
  let lockedState = null, lastRendered = null, disposeViewer = null, latestDnaPayload = null;

  const base = sku => '/api/recipe-library/golden/' + encodeURIComponent(sku);

  function setNotice(text, error = false) {
    const el = $('notice');
    if (!el) return;
    el.textContent = String(text ?? '');
    el.className = error ? 'error' : '';
  }

  function setProgress(text, tone = '') {
    const el = $('progress');
    if (!el) return;
    el.textContent = String(text ?? '');
    el.className = tone ? `progress-pill ${tone}` : 'progress-pill';
  }

  async function api(url, options = {}) {
    const reqTenant = options.tenant || currentTenant();
    const { tenant: _omit, ...fetchOpts } = options;
    let r;
    try {
      r = await fetch(url, {
        ...fetchOpts,
        headers: {
          'X-Tenant-Id': reqTenant,
          'Content-Type': 'application/json',
          ...(fetchOpts.headers || {}),
        },
      });
    } catch {
      throw new Error('網路連線失敗，請確認服務狀態後重試');
    }
    let data = null;
    try { data = await r.json(); } catch { data = null; }
    if (!r.ok) {
      const detail = data && (Array.isArray(data.detail)
        ? data.detail.map(x => (x && x.msg) || String(x)).join('；')
        : data.detail);
      const err = new Error(typeof detail === 'string' && detail ? detail : '操作失敗，請重新確認設定');
      err.status = r.status;
      throw err;
    }
    if (data === null) throw new Error('伺服器回應格式無效');
    return data;
  }

  function controls() {
    $('generate').disabled = Boolean(
      busy || confirmOpen || confirmInFlight || !current?.ready || !current?.blenderAvailable || !$('accept').checked
    );
    if ($('dna-download-btn')) $('dna-download-btn').disabled = !latestDnaPayload;
  }

  function setWorkspaceLocked(locked) {
    if (locked) {
      if (lockedState) return;
      lockedState = new Map();
      const nodes = document.querySelectorAll
        ? document.querySelectorAll('main input, main select, main button, header input, header button')
        : [];
      nodes.forEach(el => {
        lockedState.set(el, Boolean(el.disabled));
        el.disabled = true;
      });
    } else if (lockedState) {
      for (const [el, wasDisabled] of lockedState.entries()) {
        if (el.isConnected !== false) el.disabled = wasDisabled;
      }
      lockedState = null;
      controls();
    }
  }

  function download(sku, gid, fmt, inline = false, workspace = currentTenant()) {
    const params = new URLSearchParams({
      workspace: String(workspace),
      generation: String(gid),
    });
    if (inline) params.set('inline', 'true');
    return `${base(sku)}/download/${encodeURIComponent(fmt)}?${params}`;
  }

  function renderBlockedDna(reasonText) {
    latestDnaPayload = null;
    controls();
    if ($('dna-json')) $('dna-json').textContent = String(reasonText ?? '');
    if (!$('dna-summary')) return;
    const skuVal = $('sku').value || '—';
    const cards = [
      ['契約模式', 'BLOCKED（尚未產生契約）', true],
      ['Product DNA / Twin ID', '—', false],
      ['SKU / 母版編號', `${skuVal} / ${familyId}`, false],
      ['外框尺寸（mm）', '424 × 295 × 900', false],
      ['結構雜湊 EngineeringHash', current?.golden?.engineeringHash ? `${String(current.golden.engineeringHash).slice(0, 16)}…` : '—', false],
      ['圖稿／套件雜湊', 'BLOCKED（無授權原稿或未載入）', true],
      ['預覽就緒 vs 量產放行', '預覽: NO (BLOCKED) · 製造放行: NO (未放行)', true],
    ];
    $('dna-summary').replaceChildren(
      ...cards.map(([k, v, blocked]) =>
        h('div', { className: blocked ? 'dna-card blocked' : 'dna-card' },
          h('span', { textContent: k }),
          h('strong', { textContent: v })
        )
      )
    );
  }

  function renderDna(data, label) {
    latestDnaPayload = data;
    controls();
    if (!$('dna-json') || !$('dna-summary')) return;
    $('dna-json').textContent = JSON.stringify(data, null, 2);
    const manifest = data?.manifest || null;
    const twin = data?.twin || manifest?.twins?.[0] || data || {};
    const id = twin.identity || {};
    const geom = twin.geometry || {};
    const geomMm = twin.geometryMm || geom.outerDimensionsMm || null;
    const hashes = twin.hashes || {};
    const art = twin.artwork || {};
    const truthObj = manifest?.truth || twin.truth || twin.readiness || {};

    const dnaId = data?.exportId
      || twin.twinId
      || id.productDnaId
      || (manifest?.contentHash ? String(manifest.contentHash).slice(0, 16) : '')
      || (data?.manifestHash ? String(data.manifestHash).slice(0, 16) : '')
      || '—';
    const skuSummary = manifest?.twins?.length
      ? `${manifest.twins.map(t => t.sku).join('、')} / ${manifest.familyId || familyId}`
      : `${twin.sku || id.skuId || $('sku').value} / ${twin.familyId || id.masterProductId || familyId}`;
    const dimSummary = geomMm
      ? `${geomMm.widthMm ?? geomMm.width} × ${geomMm.depthMm ?? geomMm.depth} × ${geomMm.heightMm ?? geomMm.height}`
      : '424 × 295 × 900';
    const engHash = manifest?.engineeringHash || hashes.engineeringHash || geom.engineeringHash || '';
    const artHash = hashes.artworkHash || hashes.packageHash || art.packageHash || art.artworkHash || manifest?.bomHash || '';

    const isBlocked = truthObj.badge === 'BLOCKED' || data?.status === 'BLOCKED' || data?.state === 'cancelled';
    const isMock = Boolean(truthObj.renderUsedMock || truthObj.badge === 'MOCK');
    const previewReady = typeof truthObj.previewReady === 'boolean'
      ? truthObj.previewReady
      : (!isBlocked && Boolean(current?.ready ?? true));
    const productionReady = Boolean(
      truthObj.productionReady || truthObj.globalProductionReady || manifest?.globalProductionReady || data?.globalProductionReady
    );
    const badge = truthObj.badge || (isMock ? 'MOCK' : (isBlocked ? 'BLOCKED' : 'PREVIEW_FIXTURE'));

    const items = [
      ['契約模式', label || data?.schemaVersion || data?.contractVersion || 'ProductDnaV1', isBlocked],
      ['Product DNA ID', String(dnaId), false],
      ['SKU / 母版編號', skuSummary, false],
      ['外框尺寸（mm）', dimSummary, false],
      ['結構雜湊 EngineeringHash', engHash ? `${String(engHash).slice(0, 16)}…` : '—', false],
      ['圖稿雜湊 ArtworkHash', artHash ? `${String(artHash).slice(0, 16)}…` : '—', false],
      [
        '預覽就緒 vs 量產放行',
        `${badge} · 預覽: ${previewReady ? 'YES' : 'NO'} · 製造放行: ${productionReady ? 'YES' : 'NO (未放行)'}`,
        isBlocked || !previewReady,
      ],
    ];
    $('dna-summary').replaceChildren(
      ...items.map(([k, v, blocked]) =>
        h('div', { className: blocked ? 'dna-card blocked' : 'dna-card' },
          h('span', { textContent: String(k) }),
          h('strong', { textContent: String(v) })
        )
      )
    );
  }

  async function loadDna(reqToken = serial, reqTenant = currentTenant()) {
    const sku = $('sku').value, version = $('version').value;
    if (!sku || !version || !$('dna-summary')) return;
    if (version === 'HISTORICAL_PENDING' || (current && !current.ready && current.package?.truth === 'BLOCKED')) {
      renderBlockedDna('目前選擇為歷史原稿（BLOCKED），尚無授權原稿可產生 Product DNA 契約；請切換校驗圖版本檢視。');
      return;
    }
    try {
      const twin = await api(
        `/api/product-dna/v1/families/${encodeURIComponent(familyId)}/skus/${encodeURIComponent(sku)}/twin?version=${encodeURIComponent(version)}`,
        { tenant: reqTenant }
      );
      if (reqToken !== serial || currentTenant() !== reqTenant) return;
      renderDna(twin, `單一 SKU 數位雙生 (${sku})`);
    } catch (e) {
      if (reqToken !== serial) return;
      renderBlockedDna('無法讀取此版本的 Product DNA：' + e.message);
    }
  }

  function showStatus(s, sku, reqTenant = currentTenant()) {
    generation = s;
    const active = ['queued', 'running'].includes(s.state);
    busy = active;
    controls();
    $('cancel').hidden = !active;

    const isMock = Boolean(s.renderInfo?.usedMock || s.usedMock || s.state === 'MOCK' || s.truth === 'MOCK');
    const isBlocked = Boolean(s.state === 'BLOCKED' || s.status === 'BLOCKED');
    const isFailed = Boolean(s.state === 'failed' || isBlocked || (s.error && !active));
    const artworkTruth = s.manifest?.artworkTruth || 'FIXTURE';
    const labels = {
      idle: '尚未生成',
      queued: '等待生成',
      running: 'Blender 生成中',
      succeeded: s.renderInfo?.realBlender === true && !isMock
        ? `Blender 預覽完成 · 圖稿 ${artworkTruth} · 未製造放行`
        : `預覽完成 · 圖稿 ${artworkTruth} · 未製造放行`,
      cancelled: '已取消生成',
      failed: '生成失敗',
      BLOCKED: 'BLOCKED · 已阻擋生成',
      MOCK: 'MOCK · 模擬模式（非真實 Blender 算圖，不可製造放行）',
    };

    if (isMock) {
      setProgress(s.error ? `MOCK · ${s.error}` : labels.MOCK, 'warn');
    } else if (isBlocked) {
      setProgress(`BLOCKED · ${s.error || s.reason || '條件未滿足'}`, 'error');
    } else if (isFailed) {
      setProgress(s.error || labels[s.state] || '生成失敗', 'error');
    } else {
      const text = `${labels[s.state] || s.state || '未知狀態'}${active && s.progress !== undefined ? ' · ' + s.progress + '%' : ''}`;
      setProgress(text, s.state === 'cancelled' ? 'warn' : '');
    }

    if (s.state === 'cancelled' && $('notice').textContent.startsWith('已提出取消')) {
      setNotice('生成已取消。');
    }
    $('stale').hidden = !s.stale || !s.generated;

    const canRenderFiles = Boolean(s.generated && !isMock && !isBlocked && s.generationId);
    if (canRenderFiles && lastRendered !== s.generationId) {
      lastRendered = s.generationId;
      const manifestFiles = s.manifest?.files && typeof s.manifest.files === 'object' ? s.manifest.files : null;
      const fileMap = {
        png: 'beauty.png',
        front: 'front-closed.png',
        detail: 'door-detail.png',
        glb: 'model.glb',
        blend: 'model.blend',
        manifest: 'manifest.json',
        trim1: 'door_1-production-trim.png',
        trim2: 'door_2-production-trim.png',
        trim3: 'door_3-production-trim.png',
      };
      const hasFormat = fmt => fmt === 'manifest' || !manifestFiles || Object.prototype.hasOwnProperty.call(manifestFiles, fileMap[fmt]);

      const views = [
        ['png', 'HERO_45 · 立體視角'],
        ['front', 'FRONT_CLOSED · 正面'],
        ['detail', 'DOOR_DETAIL · 門片細節'],
      ].filter(([fmt]) => hasFormat(fmt));

      const viewsGrid = h('div', { className: 'golden-views' },
        ...views.map(([fmt, label]) =>
          h('figure', {},
            h('img', { src: download(sku, s.generationId, fmt, true, reqTenant), alt: label }),
            h('figcaption', { textContent: label })
          )
        )
      );

      const downloadsRow = h('div', { className: 'golden-downloads' },
        ...[
          ['png', 'PNG 圖片'],
          ['glb', 'GLB 模型'],
          ['blend', 'Blender 原檔'],
          ['manifest', '驗證紀錄 JSON'],
        ]
          .filter(([fmt]) => hasFormat(fmt))
          .map(([fmt, label]) => h('a', {
            href: download(sku, s.generationId, fmt, false, reqTenant),
            download: '',
            textContent: `下載 ${label} ↓`,
          }))
      );

      const trimParagraph = h('p', {}, '門片裁圖（校驗用，尚非正式印刷稿）： ');
      const trims = [1, 2, 3].filter(i => hasFormat('trim' + i));
      trims.forEach((i, idx) => {
        if (idx > 0) trimParagraph.append(' · ');
        trimParagraph.append(h('a', {
          href: download(sku, s.generationId, 'trim' + i, false, reqTenant),
          download: '',
          textContent: `門片 ${i} ↓`,
        }));
      });

      $('results').replaceChildren(viewsGrid, downloadsRow, ...(trims.length ? [trimParagraph] : []));

      $('lineage').replaceChildren(
        h('p', {
          textContent: `Blender ${s.renderInfo?.blenderVersion ?? '—'} · ${s.renderInfo?.device ?? '—'} · 圖稿 ${artworkTruth} · 未製造放行`,
        }),
        h('p', {
          className: 'hash',
          textContent: `EngineeringHash：${s.manifest?.engineeringHash ?? '—'}`,
        }),
        h('p', {
          className: 'hash',
          textContent: `ArtworkHash：${s.manifest?.package?.artworkHash ?? '—'}`,
        }),
        h('p', {
          textContent: '三門均已核對實際 UV、原圖 SHA-256 與獨立裁圖。印刷出血與五金避讓仍待驗證，不可直接製造放行。',
        })
      );
    } else if (!canRenderFiles) {
      lastRendered = null;
      $('results').replaceChildren(
        h('p', {
          className: 'muted',
          textContent: active
            ? '生成中，完成後顯示圖片與下載。'
            : (isMock ? '目前為 MOCK 模擬結果，不提供真實算圖檔案下載。' : '尚無通過驗證的成果。'),
        })
      );
      $('lineage').textContent = '尚無通過驗證的成果。';
    }
  }

  async function poll(token, sku, version, reqTenant = currentTenant()) {
    const request = ++statusSerial;
    try {
      const s = await api(base(sku) + '/status?version=' + encodeURIComponent(version), { tenant: reqTenant });
      if (token !== serial || request !== statusSerial) return;
      showStatus(s, sku, reqTenant);
    } catch (e) {
      if (token === serial && request === statusSerial) setNotice(e.message, true);
    }
    if (token === serial && request === statusSerial) {
      clearTimeout(timer);
      timer = setTimeout(() => poll(token, sku, version, reqTenant), 3000);
    }
  }

  function renderTruthRows(p) {
    const artworkTruth = String(p.package?.truth || (p.ready ? 'FIXTURE' : 'BLOCKED'));
    const artworkDetail = p.ready
      ? 'Artwork：校驗圖，非歷史原稿'
      : `Artwork：${p.package?.reason || '歷史原稿尚待提供'}`;
    const runtimeTag = p.blenderAvailable ? 'PREFLIGHT' : 'MOCK';
    const runtimeDetail = p.blenderAvailable
      ? '算圖環境：本機 Blender 可供預覽算圖（非製造放行）'
      : '算圖環境：真實 Blender 不可用（MOCK／離線環境，禁止算圖放行）';
    const rows = [
      ['CONFIG', '外尺寸 424 × 295 × 900 mm；來源 Issue #4'],
      [String(p.golden?.truth?.thickness || 'ESTIMATED'), '側／橫／門板 15 mm、背板 3 mm'],
      ['CONFIG', '門隙 2 mm、安全區 5 mm、出血 3 mm'],
      [artworkTruth, artworkDetail],
      [runtimeTag, runtimeDetail],
      ['BLOCKED', '五金、孔位、開合與製造放行尚未驗證（productionReady = false）'],
    ];
    $('truth').replaceChildren(
      ...rows.map(([tag, text]) => {
        const tone = tag === 'BLOCKED' ? ' blocked' : (tag === 'MOCK' || tag === 'ESTIMATED' || tag === 'FIXTURE' ? ' warn' : '');
        return h('div', { className: 'truth-row' + tone, dataset: { truth: tag } },
          h('strong', { textContent: tag }),
          h('span', { textContent: text })
        );
      })
    );
  }

  function renderBoardsTable(components) {
    const thead = h('thead', {},
      h('tr', {},
        h('th', { textContent: '板件' }),
        h('th', { textContent: '長 × 寬 × 厚（mm）' })
      )
    );
    const tbody = h('tbody', {},
      ...(components || []).map(c =>
        h('tr', {},
          h('td', { textContent: String(c.partName ?? '') }),
          h('td', { textContent: (c.sizeMm || []).map(v => String(v ?? '')).join(' × ') })
        )
      )
    );
    $('boards').replaceChildren(h('table', {}, thead, tbody));
  }

  async function select() {
    const token = ++serial;
    const sku = $('sku').value;
    const version = $('version').value;
    const reqTenant = currentTenant();
    clearTimeout(timer);
    statusSerial++;
    current = null;
    generation = null;
    busy = false;
    lastRendered = null;
    latestDnaPayload = null;
    $('cancel').hidden = true;
    $('accept').checked = false;
    controls();
    setNotice('讀取配方…');
    $('results').replaceChildren();
    $('lineage').textContent = '尚無本次驗證成果';
    $('stale').hidden = true;
    $('truth').replaceChildren();
    $('boards').replaceChildren();
    renderBlockedDna('正在載入此選擇的 Product DNA…');
    if (disposeViewer) { disposeViewer(); disposeViewer = null; }
    if (!sku || !version) return;
    try {
      const p = await api(base(sku) + '/plan?version=' + encodeURIComponent(version), { tenant: reqTenant });
      if (token !== serial || currentTenant() !== reqTenant) return;
      current = p;
      renderTruthRows(p);
      renderBoardsTable(p.golden?.spec?.components || []);
      if (disposeViewer) disposeViewer();
      try {
        disposeViewer = window.mountRecipeViewer ? window.mountRecipeViewer($('viewer'), p.golden?.spec) : null;
      } catch {
        disposeViewer = null;
      }
      if (!p.ready) {
        setNotice(p.package?.reason || '此版本尚無可用圖稿（BLOCKED）', true);
      } else if (!p.blenderAvailable) {
        setNotice('找不到真實 Blender（目前為 MOCK 或未安裝 Blender），已停用算圖生成。', true);
      } else {
        setNotice('');
      }
      controls();
      loadDna(token, reqTenant);
      await poll(token, sku, version, reqTenant);
    } catch (e) {
      if (token !== serial || currentTenant() !== reqTenant) return;
      renderBlockedDna('無法載入配方；Product DNA 已清空：' + e.message);
      setNotice(e.message, true);
    }
  }

  function openGenerateConfirmDialog() {
    if (!current || busy || confirmOpen || confirmInFlight) return;
    if (!current.ready || !current.blenderAvailable || !$('accept').checked) return;
    const dialog = $('golden-confirm-dialog');
    const sku = $('sku').value;
    const version = $('version').value;
    const versionLabel = $('version').selectedOptions?.[0]?.textContent || version;
    const snapTenant = currentTenant();
    confirmSnapshot = {
      token: serial,
      tenant: snapTenant,
      sku,
      version,
      versionLabel,
      planHash: current.planHash,
      assumptionsAccepted: Boolean($('accept').checked),
      artworkTruth: String(current.package?.truth || 'FIXTURE'),
    };
    confirmOpen = true;
    setWorkspaceLocked(true);
    if ($('golden-confirm-summary')) {
      $('golden-confirm-summary').textContent =
        `即將以租戶「${snapTenant}」對 SKU「${sku}」與版本「${versionLabel}」啟動 Blender 3D 預覽算圖。`;
    }
    if ($('golden-confirm-details')) {
      const details = [
        '側／橫／門板 15 mm、背板 3 mm 與門隙 2 mm 屬預覽假設，尚未經實物圖面簽核。',
        `圖稿真實度為 ${confirmSnapshot.artworkTruth}（校驗圖，非歷史商業原稿）。`,
        '開門視角（FRONT_OPEN）為 BLOCKED；本次成果僅供預覽對帳，嚴禁直接作為實機製造放行依據。',
      ];
      $('golden-confirm-details').replaceChildren(
        ...details.map(item => h('li', { textContent: item }))
      );
    }
    if (dialog && typeof dialog.showModal === 'function') {
      dialog.returnValue = '';
      dialog.showModal();
    } else {
      const ok = window.confirm($('golden-confirm-summary')?.textContent || '確認啟動 Blender 預覽算圖？');
      if (ok) executeConfirmedGenerate();
      else cancelGenerateConfirmDialog();
    }
  }

  function cancelGenerateConfirmDialog() {
    if (confirmInFlight) return;
    const dialog = $('golden-confirm-dialog');
    confirmSnapshot = null;
    confirmOpen = false;
    if (dialog && dialog.open && typeof dialog.close === 'function') {
      dialog.returnValue = 'cancel';
      dialog.close('cancel');
    }
    setWorkspaceLocked(false);
  }

  async function executeConfirmedGenerate() {
    if (!confirmSnapshot || confirmInFlight) return;
    const snap = confirmSnapshot;
    const dialog = $('golden-confirm-dialog');
    const okBtn = $('golden-confirm-ok');
    const cancelBtn = $('golden-confirm-cancel');
    confirmInFlight = true;
    ++statusSerial;
    clearTimeout(timer);
    busy = true;
    if (okBtn) okBtn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = true;
    setNotice('');
    try {
      await api(base(snap.sku) + '/generate', {
        method: 'POST',
        tenant: snap.tenant,
        body: JSON.stringify({
          version: snap.version,
          planHash: snap.planHash,
          assumptionsAccepted: snap.assumptionsAccepted,
        }),
      });
      confirmSnapshot = null;
      confirmOpen = false;
      if (dialog && dialog.open && typeof dialog.close === 'function') {
        dialog.returnValue = 'confirm';
        dialog.close('confirm');
      }
      if (snap.token === serial) {
        clearTimeout(timer);
        await poll(snap.token, snap.sku, snap.version, snap.tenant);
      }
    } catch (e) {
      confirmSnapshot = null;
      confirmOpen = false;
      if (dialog && dialog.open && typeof dialog.close === 'function') {
        dialog.returnValue = 'error';
        dialog.close('error');
      }
      if (snap.token === serial) {
        busy = false;
        setNotice(e.message, true);
        setProgress(`生成失敗 · ${e.message}`, 'error');
      }
    } finally {
      confirmInFlight = false;
      if (okBtn) okBtn.disabled = false;
      if (cancelBtn) cancelBtn.disabled = false;
      setWorkspaceLocked(false);
    }
  }

  if ($('golden-confirm-cancel')) {
    $('golden-confirm-cancel').addEventListener('click', cancelGenerateConfirmDialog);
  }
  if ($('golden-confirm-dialog')) {
    $('golden-confirm-dialog').addEventListener('close', () => {
      if (confirmInFlight) return;
      if ($('golden-confirm-dialog').returnValue !== 'confirm') {
        confirmSnapshot = null;
        confirmOpen = false;
        setWorkspaceLocked(false);
      }
    });
  }
  if ($('golden-confirm-form')) {
    $('golden-confirm-form').addEventListener('submit', e => {
      e.preventDefault();
      if (e.submitter && e.submitter.value && e.submitter.value !== 'confirm') {
        cancelGenerateConfirmDialog();
        return;
      }
      executeConfirmedGenerate();
    });
  }

  $('sku').addEventListener('change', select);
  $('version').addEventListener('change', select);
  $('accept').addEventListener('change', controls);
  $('generate').addEventListener('click', openGenerateConfirmDialog);

  $('cancel').addEventListener('click', async () => {
    if (!generation?.taskId) return;
    const token = serial, sku = $('sku').value, reqTenant = currentTenant();
    $('cancel').disabled = true;
    try {
      await api(base(sku) + '/cancel', {
        method: 'POST',
        tenant: reqTenant,
        body: JSON.stringify({ taskId: generation.taskId }),
      });
      if (token === serial) setNotice('已提出取消，等待 Blender 停止。');
    } catch (e) {
      if (token === serial) setNotice(e.message, true);
    } finally {
      $('cancel').disabled = false;
    }
  });

  if ($('dna-refresh')) $('dna-refresh').addEventListener('click', () => loadDna());

  if ($('dna-export-btn')) {
    $('dna-export-btn').addEventListener('click', async () => {
      if (exportBusy || confirmOpen) return;
      exportBusy = true;
      const reqTenant = currentTenant();
      const version = ['FIXTURE_MASTER_V1', 'FIXTURE_SINGLE_V1'].includes($('version').value)
        ? $('version').value
        : 'FIXTURE_MASTER_V1';
      $('dna-export-btn').disabled = true;
      try {
        const exported = await api('/api/product-dna/v1/exports', {
          method: 'POST',
          tenant: reqTenant,
          body: JSON.stringify({ version, seal: true }),
        });
        renderDna(exported, `已封存匯出包 (${String(exported.exportId ?? '').slice(0, 8)})`);
        setNotice(`已建立並封存 Product DNA 匯出包（編號：${exported.exportId}）。`);
      } catch (e) {
        setNotice(e.message, true);
      } finally {
        exportBusy = false;
        $('dna-export-btn').disabled = false;
      }
    });
  }

  if ($('dna-download-btn')) {
    $('dna-download-btn').addEventListener('click', () => {
      if (!latestDnaPayload) return;
      const blob = new Blob([JSON.stringify(latestDnaPayload, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `product-dna-${$('sku').value || 'export'}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  if ($('tenant')) {
    $('tenant').addEventListener('change', () => {
      if (busy || exportBusy || confirmOpen || confirmInFlight) {
        $('tenant').value = activeTenant;
        return;
      }
      const next = ($('tenant').value || '').trim() || DEFAULT_TENANT;
      activeTenant = next;
      $('tenant').value = next;
      try {
        if (window.localStorage) window.localStorage.setItem(TENANT_KEY, next);
      } catch { /* storage blocked */ }
      select();
    });
  }

  api('/api/recipe-library/golden')
    .then(c => {
      $('sku').replaceChildren(...(c.skus || []).map(s => new Option(String(s ?? ''), String(s ?? ''))));
      $('version').replaceChildren(...(c.versions || []).map(v => new Option(String(v.label ?? ''), String(v.id ?? ''))));
      select();
    })
    .catch(e => setNotice(e.message, true));
})();
