'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const tenant = 'sonaqueen-home';
  function node(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }
  function button(cls, text, key, value) {
    const el = node('button', cls, text);
    el.type = 'button';
    el.dataset[key] = value;
    return el;
  }
  // Server labels still carry emoji prefixes for older pages; the studio UI renders plain text.
  const stripEmoji = s => String(s ?? '').replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}\u{200D}]/gu, '').replace(/^\s+/, '').trim();

  let sceneToken = 0;
  let state = {
    overview: null,
    cabinet: null,
    currentScene: null,
    previewPlan: null,
    selectedTarget: { kind: 'cabinet', index: -1 },
    dragging: null,
    camOrbit: { yawOffset: 0, pitchOffset: 0, zoom: 1.0, dragging: false, lastX: 0, lastY: 0 },
    activeBatchId: null,
    singleBatchId: null,
    lastBatch: null,
    batches: [],
    historyItems: [],
    historyTotal: 0,
    historyOffset: 0,
    historyLimit: 15,
    historySkipped: 0,
    historyStateFilter: '',
    historyLoading: false,
    historyToken: 0,
    pollTimer: null,
    aiEngine: 'fleet_flux3',
    engines: [],
    engineStatus: null,
    aiSettings: null
  };

  async function api(url, options = {}) {
    const r = await fetch(url, {
      ...options,
      headers: { 'X-Tenant-Id': tenant, 'Content-Type': 'application/json', ...(options.headers || {}) }
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作失敗，請檢查輸入設定');
    return data;
  }

  function notify(msg, isError = false) {
    const el = $('studio-notice');
    if (!el) return;
    if (!msg) {
      el.hidden = true;
      return;
    }
    el.hidden = false;
    el.textContent = msg;
    el.classList.toggle('error', Boolean(isError));
    clearTimeout(notify.timer);
    if (!isError) notify.timer = setTimeout(() => { el.hidden = true; }, 9000);
  }

  function clone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function syncCabinetHeaderBadge() {
    if (!state.cabinet) return;
    const totalW = state.cabinet.columns.reduce((acc, c) => acc + Number(c.widthMm || 424), 0);
    const maxH = Math.max(...state.cabinet.columns.map(c => Number(c.heightMm || 900)));
    const d = Number(state.cabinet.depthMm || 295);
    $('cab-dim-badge').textContent = `${Math.round(totalW)} × ${Math.round(d)} × ${Math.round(maxH)} mm (${state.cabinet.columns.length} 欄)`;
  }

  function renderCabinetPresets() {
    const presets = state.overview?.cabinetPresets || [];
    $('cabinet-presets').replaceChildren(...presets.map(p =>
      button(`chip-btn ${state.cabinet?.id === p.id ? 'active' : ''}`, p.label, 'preset', p.id)));
    $('cabinet-presets').querySelectorAll('[data-preset]').forEach(btn => {
      btn.addEventListener('click', () => {
        const found = presets.find(x => x.id === btn.dataset.preset);
        if (!found) return;
        state.cabinet = clone(found);
        state.cabinet.name = found.label.split(' ')[0];
        state.cabinet.sku = 'SQ-' + found.id.replace('MOD_', '');
        syncCabinetInputsFromState();
        refreshPreviewPlan();
      });
    });
  }

  function renderThemes() {
    const themes = state.overview?.styleThemes || [];
    $('theme-cards').replaceChildren(...themes.map(t => {
      const el = button(`theme-card ${state.cabinet?.themeId === t.id ? 'active' : ''}`, null, 'theme', t.id);
      const swatches = node('span', 'swatches');
      [t.carcassHex, ...(t.doorPaletteHex || []).slice(0, 2)].forEach(color => {
        const swatch = node('span', 'swatch');
        if (/^#[0-9a-f]{3}([0-9a-f]{3})?$/i.test(String(color))) swatch.style.background = color;
        swatches.append(swatch);
      });
      el.append(swatches, node('span', '', t.label));
      return el;
    }));
    $('theme-cards').querySelectorAll('[data-theme]').forEach(btn => {
      btn.addEventListener('click', () => {
        state.cabinet.themeId = btn.dataset.theme;
        renderThemes();
        refreshPreviewPlan();
      });
    });
  }

  function renderColumnsEditor() {
    const cols = state.cabinet?.columns || [];
    const modeLabel = { DOOR: '🚪 門片', OPEN: '📂 開放格', DRAWER: '🗄️ 雙抽屜' };
    const nextMode = { DOOR: 'OPEN', OPEN: 'DRAWER', DRAWER: 'DOOR' };
    $('columns-editor').replaceChildren(...cols.map((col, cIdx) => {
      const rows = Math.max(1, Math.min(6, Number(col.rows) || 3));
      while (col.cells.length < rows) col.cells.push({ mode: 'DOOR' });
      col.cells = col.cells.slice(0, rows);
      const card = node('div', 'col-card');
      const head = node('div', 'col-card-head');
      head.append(node('span', '', `第 ${cIdx + 1} 欄櫃體`), node('span', '', `${Math.round(col.widthMm)}×${Math.round(col.heightMm)}`));
      const inputs = node('div', 'col-inputs');
      [['寬(mm)', 'colW', col.widthMm, 240, 900, 10], ['高(mm)', 'colH', col.heightMm, 300, 2100, 50], ['層數', 'colR', rows, 1, 6, 1]].forEach(([label, key, value, min, max, step]) => {
        const wrapper = node('label', '', label);
        const input = node('input');
        input.type = 'number'; input.min = min; input.max = max; input.step = step; input.value = value; input.dataset[key] = cIdx;
        wrapper.append(input); inputs.append(wrapper);
      });
      const stack = node('div', 'cell-stack');
      col.cells.forEach((cell, rIdx) => {
        const mode = Object.hasOwn(modeLabel, cell.mode) ? cell.mode : 'DOOR';
        const el = button(`cell-btn mode-${mode}`, `第 ${rIdx + 1} 層 · ${modeLabel[cell.mode] || cell.mode}`, 'col', cIdx);
        el.dataset.row = rIdx; stack.append(el);
      });
      card.append(head, inputs, stack); return card;
    }));

    $('columns-editor').querySelectorAll('[data-col-w]').forEach(inp => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.dataset.colW);
        state.cabinet.columns[idx].widthMm = Math.max(240, Math.min(900, Number(inp.value) || 424));
        renderColumnsEditor();
        refreshPreviewPlan();
      });
    });
    $('columns-editor').querySelectorAll('[data-col-h]').forEach(inp => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.dataset.colH);
        state.cabinet.columns[idx].heightMm = Math.max(300, Math.min(2100, Number(inp.value) || 900));
        renderColumnsEditor();
        refreshPreviewPlan();
      });
    });
    $('columns-editor').querySelectorAll('[data-col-r]').forEach(inp => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.dataset.colR);
        const r = Math.max(1, Math.min(6, Number(inp.value) || 3));
        state.cabinet.columns[idx].rows = r;
        renderColumnsEditor();
        refreshPreviewPlan();
      });
    });
    $('columns-editor').querySelectorAll('[data-row]').forEach(btn => {
      btn.addEventListener('click', () => {
        const cIdx = Number(btn.dataset.col);
        const rIdx = Number(btn.dataset.row);
        const cur = state.cabinet.columns[cIdx].cells[rIdx].mode || 'DOOR';
        state.cabinet.columns[cIdx].cells[rIdx].mode = nextMode[cur] || 'DOOR';
        renderColumnsEditor();
        refreshPreviewPlan();
      });
    });
    syncCabinetHeaderBadge();
  }

  function syncCabinetInputsFromState() {
    if (!state.cabinet) return;
    $('cab-name').value = state.cabinet.name || '收納王妃組合櫃';
    $('cab-sku').value = state.cabinet.sku || 'SQ-MOD-01';
    $('cab-depth').value = state.cabinet.depthMm || 295;
    $('cab-panel').value = state.cabinet.panelMm || 15;
    $('cab-door').value = state.cabinet.doorMm || 15;
    $('cab-gap').value = state.cabinet.gapMm || 2;
    renderCabinetPresets();
    renderThemes();
    renderColumnsEditor();
  }

  // Scene library cards: every scene gets a live 3D thumbnail (same renderer as the viewport, wide view, current
  // cabinet), a hover peek shows it large, a click selects it.
  const sceneThumbCache = new Map();
  function sceneThumb(scene, w, h) {
    const spec = state.previewPlan?.cabinetSpec;
    const key = `${scene.id}|${w}x${h}|${spec ? (spec.width + 'x' + spec.height + '|' + (state.cabinet?.themeId || '')) : 'nospec'}|${JSON.stringify(scene.props || []).length}|${scene.wallColorHex}|${scene.floorColorHex}`;
    if (sceneThumbCache.has(key)) return sceneThumbCache.get(key);
    const off = document.createElement('canvas');
    off.width = w;
    off.height = h;
    let url = '';
    if (spec) {
      state.thumbMode = true;
      try {
        // pulled back a little and slightly higher than the WIDE shot so the whole room set reads at thumbnail size
        renderLive3DScene(off, scene, spec, 'WIDE', { yawOffset: 0, pitchOffset: 0.12, zoom: 0.72 });
      } finally {
        state.thumbMode = false;
      }
      url = off.toDataURL('image/png');
    }
    if (url) sceneThumbCache.set(key, url);
    return url;
  }

  function renderSceneTabs() {
    const scenes = state.overview?.scenes || [];
    const box = $('scene-tabs');
    box.replaceChildren(...scenes.map(s => {
      const el = button(`scene-card ${state.currentScene?.id === s.id ? 'active' : ''}`, null, 'sceneId', s.id);
      el.title = s.name;
      const img = node('img');
      const thumb = sceneThumb(s, 240, 160);
      if (thumb) img.src = thumb;
      img.alt = s.name || '';
      const label = node('span', '', s.name);
      label.append(node('em', '', `${s.category || ''}${s.builtin ? '' : ' · 自訂'}`));
      el.append(img, label); return el;
    }));
    const peek = $('scene-peek');
    box.querySelectorAll('[data-scene-id]').forEach(btn => {
      const scene = scenes.find(x => x.id === btn.dataset.sceneId);
      btn.addEventListener('click', () => {
        if (!scene) return;
        ++sceneToken;
        ++batchToken;
        clearTimeout(state.pollTimer);
        state.currentScene = clone(scene);
        state.selectedTarget = { kind: 'cabinet', index: -1 };
        syncSceneInputsFromState();
        refreshPreviewPlan();
        if (peek) peek.hidden = true;
      });
      if (!peek || !scene) return;
      btn.addEventListener('mouseenter', () => {
        const big = sceneThumb(scene, 720, 480);
        if (!big) return;
        peek.querySelector('img').src = big;
        peek.querySelector('span').textContent = `${scene.name} · ${scene.category || ''}`;
        const r = btn.getBoundingClientRect();
        const pw = 432;
        let left = r.right + 12;
        if (left + pw > window.innerWidth - 8) left = Math.max(8, r.left - pw - 12);
        let top = r.top - 40;
        if (top + 330 > window.innerHeight - 8) top = Math.max(8, window.innerHeight - 338);
        peek.style.left = `${left}px`;
        peek.style.top = `${Math.max(8, top)}px`;
        peek.hidden = false;
      });
      btn.addEventListener('mouseleave', () => { peek.hidden = true; });
    });
  }

  function syncSceneInputsFromState() {
    const s = state.currentScene;
    if (!s) return;
    $('scene-name').value = s.name || '';
    $('scene-category').value = s.category || '客廳空間';
    $('scene-lighting').value = s.lightingPreset || 'WARM_SUNLIGHT';
    $('room-w').value = s.roomWidthM || 5.6;
    $('room-d').value = s.roomDepthM || 4.2;
    $('room-h').value = s.roomHeightM || 3.0;
    $('wall-color').value = s.wallColorHex || '#b8ab96';
    $('side-color').value = s.sideWallColorHex || '#a3a89c';
    $('floor-color').value = s.floorColorHex || '#78583a';
    $('delete-scene-btn').hidden = Boolean(s.builtin);
    renderSceneTabs();
    syncSelectedBar();
    renderPolyhavenGallery();
  }

  function renderPropPalette() {
    const props = state.overview?.propCatalog || [];
    $('prop-palette').replaceChildren(...props.map(p => button('chip-btn', `＋ ${stripEmoji(p.label)}`, 'addProp', p.type)));
    $('prop-palette').querySelectorAll('[data-add-prop]').forEach(btn => {
      btn.addEventListener('click', () => {
        const tpl = props.find(x => x.type === btn.dataset.addProp);
        if (!tpl || !state.currentScene) return;
        const newProp = {
          id: 'prop_' + Date.now().toString(36),
          type: tpl.type,
          label: stripEmoji(tpl.label),
          x: Number(((Math.random() - 0.5) * 1.6).toFixed(2)),
          y: tpl.type === 'WALL_ART' || tpl.type === 'WINDOW_FRAME' ? 1.52 : Number((0.2 + (Math.random() - 0.5) * 0.8).toFixed(2)),
          z: tpl.defaultZ || 0.0,
          widthM: tpl.widthM,
          depthM: tpl.depthM,
          heightM: tpl.heightM,
          rotationDeg: 0,
          colorHex: tpl.colorHex,
          accentColorHex: tpl.accentColorHex
        };
        state.currentScene.props = state.currentScene.props || [];
        state.currentScene.props.push(newProp);
        state.selectedTarget = { kind: 'prop', index: state.currentScene.props.length - 1 };
        syncSelectedBar();
        refreshPreviewPlan();
      });
    });
    renderPolyhavenGallery();
  }

  function renderPolyhavenGallery() {
    const box = $('polyhaven-gallery');
    if (!box) return;
    const models = state.overview?.polyhavenModels || [];
    const curProps = state.currentScene?.props || [];
    const curSofa = curProps.find(p => p.type === 'SOFA');
    const isProcSofa = curSofa && !curSofa.glbPath;

    const procCard = button(`ph-card ${isProcSofa ? 'active' : ''}`, null, 'phProc', 'SOFA');
    procCard.append(node('div', 'ph-icon', '🛋'), node('strong', '', '程序式皺褶布沙發'), node('span', '', '可自由改色＋立體滾邊'));
    const modelCards = models.map(m => {
      const active = curProps.some(p => p.glbPath && p.glbPath === m.glbPath);
      const el = button(`ph-card ${active ? 'active' : ''}`, null, 'phId', m.assetId);
      const img = node('img');
      img.src = `/api/ecommerce-scenes/polyhaven-thumb/${encodeURIComponent(m.assetId)}`;
      img.alt = m.shortLabel || m.assetId; img.loading = 'lazy';
      el.append(img, node('strong', '', m.shortLabel || m.assetId), node('span', '', 'Poly Haven 2K'));
      return el;
    });
    box.replaceChildren(procCard, ...modelCards);

    box.querySelectorAll('[data-ph-proc]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (!state.currentScene) return;
        state.currentScene.props = state.currentScene.props || [];
        const idx = state.currentScene.props.findIndex(p => p.type === 'SOFA');
        if (idx >= 0) {
          delete state.currentScene.props[idx].glbPath;
          state.currentScene.props[idx].label = '雙人沙發 (皺褶布藝)';
          state.selectedTarget = { kind: 'prop', index: idx };
        }
        syncSelectedBar();
        renderPolyhavenGallery();
        refreshPreviewPlan();
        notify('已切換為程序式皺褶布藝沙發（可自由改色）。');
      });
    });

    box.querySelectorAll('[data-ph-id]').forEach(btn => {
      btn.addEventListener('click', () => {
        const m = models.find(x => x.assetId === btn.dataset.phId);
        if (!m || !state.currentScene) return;
        state.currentScene.props = state.currentScene.props || [];
        let idx = state.currentScene.props.findIndex(p => p.type === m.propType);
        if (idx >= 0) {
          state.currentScene.props[idx].glbPath = m.glbPath;
          state.currentScene.props[idx].label = m.shortLabel || m.label;
          if (m.assetId === 'coffee_table_round_01') {
            state.currentScene.props[idx].widthM = 0.85;
            state.currentScene.props[idx].depthM = 0.85;
          }
        } else {
          state.currentScene.props.push({
            id: 'ph_' + m.assetId,
            type: m.propType,
            label: m.shortLabel || m.label,
            glbPath: m.glbPath,
            x: m.propType === 'SOFA' ? -1.45 : (m.propType === 'PLANT' ? 1.18 : -1.35),
            y: m.propType === 'SOFA' ? 1.05 : (m.propType === 'PLANT' ? 1.10 : -0.05),
            z: 0.0,
            widthM: m.propType === 'SOFA' ? 1.75 : (m.propType === 'PLANT' ? 0.45 : 0.95),
            depthM: m.propType === 'SOFA' ? 0.78 : (m.propType === 'PLANT' ? 0.45 : 0.60),
            heightM: m.propType === 'SOFA' ? 0.82 : (m.propType === 'PLANT' ? 0.95 : 0.43),
            rotationDeg: 0,
            colorHex: '#8a6b4e',
            accentColorHex: '#4a3520'
          });
          idx = state.currentScene.props.length - 1;
        }
        state.selectedTarget = { kind: 'prop', index: idx };
        syncSelectedBar();
        renderPolyhavenGallery();
        refreshPreviewPlan();
        notify(`已將「${m.shortLabel || m.label}」放進房間；按「算這張逼真圖」即可用 2K 掃描高模渲染。`);
      });
    });
  }

  function renderCameraPills() {
    const views = state.overview?.cameraViews || [];
    const curView = $('scene-view').value || 'THREE_QUARTER';
    $('camera-quick-pills').replaceChildren(...views.map(v => button(`chip-btn ${curView === v.id ? 'active' : ''}`, v.label, 'camView', v.id)));
    $('camera-quick-pills').querySelectorAll('[data-cam-view]').forEach(btn => {
      btn.addEventListener('click', () => {
        $('scene-view').value = btn.dataset.camView;
        state.camOrbit.yawOffset = 0;
        state.camOrbit.pitchOffset = 0;
        state.camOrbit.zoom = 1.0;
        renderCameraPills();
        refreshPreviewPlan();
      });
    });
  }

  function syncSelectedBar() {
    const s = state.currentScene;
    if (!s) return;
    if (state.selectedTarget.kind === 'cabinet' || state.selectedTarget.index < 0 || !s.props?.[state.selectedTarget.index]) {
      const pose = s.productPose || { x: 0, y: 1.1, z: 0, rotationDeg: 0 };
      $('sel-item-label').textContent = '已選中：組合櫃置放點（可在平面圖拖拉）';
      $('sel-rot').value = String(pose.rotationDeg || 0);
      if ($('sel-ph-wrap')) $('sel-ph-wrap').hidden = true;
      $('sel-color-wrap').hidden = true;
      $('sel-w-wrap').hidden = true;
      $('sel-d-wrap').hidden = true;
      $('sel-delete-btn').hidden = true;
      $('cab-pose-readout').textContent = `櫃位 X: ${Number(pose.x || 0).toFixed(2)}m, Y: ${Number(pose.y || 0).toFixed(2)}m, 角度: ${pose.rotationDeg || 0}°`;
    } else {
      const p = s.props[state.selectedTarget.index];
      $('sel-item-label').textContent = `已選中家具：${p.label || p.type}`;
      $('sel-rot').value = String(p.rotationDeg || 0);
      if ($('sel-ph-wrap') && $('sel-ph-model')) {
        $('sel-ph-wrap').hidden = false;
        $('sel-ph-model').value = p.glbPath || '';
      }
      $('sel-color-wrap').hidden = false;
      $('sel-color').value = p.colorHex || '#26534e';
      $('sel-w-wrap').hidden = false;
      $('sel-w').value = p.widthM || 1.0;
      $('sel-d-wrap').hidden = false;
      $('sel-d').value = p.depthM || 0.6;
      $('sel-delete-btn').hidden = false;
    }
  }

  // ==================== 2D FLOORPLAN INTERACTIVE CANVAS ====================
  // Canvases are laid out by CSS (width:100%). Drawing at the attribute size (520x400) and letting the browser
  // stretch it is what made the plan blurry and squashed: size the backing store to the CSS box x devicePixelRatio
  // and draw in CSS pixels. Offscreen canvases (no layout) keep their attribute size.
  function canvasCssSize(canvas) {
    const W = canvas.clientWidth || canvas.width;
    const H = canvas.clientHeight || canvas.height;
    return { W, H };
  }

  function prepareCanvas(canvas) {
    const { W, H } = canvasCssSize(canvas);
    const dpr = canvas.clientWidth ? Math.min(3, window.devicePixelRatio || 1) : 1;
    const bw = Math.max(1, Math.round(W * dpr));
    const bh = Math.max(1, Math.round(H * dpr));
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, W, H };
  }

  function drawLabel(ctx, textValue, x, y, { size = 11, bg = 'rgba(14, 18, 17, 0.72)', fg = '#ffffff', align = 'center' } = {}) {
    ctx.save();
    ctx.font = `bold ${size}px "Noto Sans TC", "Microsoft JhengHei", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const padX = 6;
    const w = ctx.measureText(textValue).width + padX * 2;
    const h = size + 8;
    let bx = x - w / 2;
    if (align === 'left') bx = x;
    const r = 5;
    ctx.fillStyle = bg;
    ctx.beginPath();
    ctx.moveTo(bx + r, y - h / 2);
    ctx.arcTo(bx + w, y - h / 2, bx + w, y + h / 2, r);
    ctx.arcTo(bx + w, y + h / 2, bx, y + h / 2, r);
    ctx.arcTo(bx, y + h / 2, bx, y - h / 2, r);
    ctx.arcTo(bx, y - h / 2, bx + w, y - h / 2, r);
    ctx.closePath();
    ctx.fill();
    ctx.fillStyle = fg;
    ctx.fillText(textValue, bx + w / 2, y + 0.5);
    ctx.restore();
  }

  function floorplanTransform(canvas) {
    const rw = Number(state.currentScene?.roomWidthM || 5.6);
    const rd = Number(state.currentScene?.roomDepthM || 4.2);
    const { W, H } = canvasCssSize(canvas);
    const pad = 40;
    const scale = Math.min((W - pad * 2) / rw, (H - pad * 2) / rd);
    const cx = W / 2;
    const cy = H / 2 + 12;
    return {
      rw, rd, scale, cx, cy,
      toScreen(x, y) {
        return [cx + x * scale, cy - y * scale];
      },
      toWorld(sx, sy) {
        return [
          Number(((sx - cx) / scale).toFixed(2)),
          Number(((cy - sy) / scale).toFixed(2))
        ];
      }
    };
  }

  function drawFloorplan() {
    const canvas = $('floorplan-canvas');
    if (!canvas || !state.currentScene) return;
    const { ctx, W, H } = prepareCanvas(canvas);
    const tf = floorplanTransform(canvas);
    ctx.clearRect(0, 0, W, H);

    // Room floor rectangle (y from -rd/2 to +1.65)
    const [x0, y0] = tf.toScreen(-tf.rw / 2, 1.65);
    const [x1, y1] = tf.toScreen(tf.rw / 2, 1.65 - tf.rd);
    ctx.fillStyle = state.currentScene.floorColorHex || '#78583a';
    ctx.globalAlpha = 0.35;
    ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    ctx.globalAlpha = 1.0;

    // Grid lines every 0.5m
    ctx.strokeStyle = 'rgba(255,255,255,0.10)';
    ctx.lineWidth = 1;
    for (let gx = -Math.floor(tf.rw); gx <= Math.floor(tf.rw); gx += 0.5) {
      const [sx] = tf.toScreen(gx, 0);
      if (sx >= x0 && sx <= x1) {
        ctx.beginPath(); ctx.moveTo(sx, y0); ctx.lineTo(sx, y1); ctx.stroke();
      }
    }
    for (let gy = -2.5; gy <= 1.65; gy += 0.5) {
      const [, sy] = tf.toScreen(0, gy);
      if (sy >= y0 && sy <= y1) {
        ctx.beginPath(); ctx.moveTo(x0, sy); ctx.lineTo(x1, sy); ctx.stroke();
      }
    }

    // Back wall & Side wall highlight
    ctx.strokeStyle = state.currentScene.wallColorHex || '#b8ab96';
    ctx.lineWidth = 6;
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y0); ctx.stroke();
    ctx.strokeStyle = state.currentScene.sideWallColorHex || '#a3a89c';
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x0, y1); ctx.stroke();

    drawLabel(ctx, '主背牆（鏡頭從下方往上看）', x0 + 6, y0 - 12, { size: 10, bg: 'rgba(255,255,255,0.14)', fg: 'rgba(255,255,255,0.85)', align: 'left' });

    // Draw props
    (state.currentScene.props || []).forEach((p, idx) => {
      const [px, py] = tf.toScreen(Number(p.x || 0), Number(p.y || 0));
      const rot = Number(p.rotationDeg || 0);
      const pw = Number(p.widthM || 0.8) * tf.scale;
      const pd = Number(p.depthM || 0.6) * tf.scale;
      const isSel = state.selectedTarget.kind === 'prop' && state.selectedTarget.index === idx;
      ctx.save();
      ctx.translate(px, py);
      ctx.rotate((-rot * Math.PI) / 180);
      ctx.fillStyle = p.colorHex || '#5a6b65';
      ctx.globalAlpha = p.type === 'RUG' ? 0.45 : 0.88;
      ctx.fillRect(-pw / 2, -pd / 2, pw, pd);
      ctx.globalAlpha = 1.0;
      ctx.lineWidth = isSel ? 2.5 : 1.2;
      ctx.strokeStyle = isSel ? '#ffd166' : 'rgba(255,255,255,0.6)';
      ctx.strokeRect(-pw / 2, -pd / 2, pw, pd);
      ctx.restore();
      const labelText = String(p.label || p.type);
      const short = labelText.length > 8 ? labelText.slice(0, 7) + '…' : labelText;
      drawLabel(ctx, short, px, py, { size: 11, bg: isSel ? 'rgba(255,209,102,0.95)' : 'rgba(14,18,17,0.72)', fg: isSel ? '#1d2320' : '#ffffff' });
    });

    // Draw Cabinet Target Slot
    const pose = state.currentScene.productPose || { x: 0, y: 1.1, z: 0, rotationDeg: 0 };
    const cabW = (state.previewPlan?.cabinetSpec?.width || 424) / 1000;
    const cabD = (state.previewPlan?.cabinetSpec?.depth || 295) / 1000;
    const [cx, cy] = tf.toScreen(Number(pose.x || 0), Number(pose.y || 0));
    const cw = Math.max(28, cabW * tf.scale);
    const cd = Math.max(20, cabD * tf.scale);
    const isCabSel = state.selectedTarget.kind === 'cabinet';

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate((-(Number(pose.rotationDeg || 0)) * Math.PI) / 180);
    ctx.fillStyle = '#e07a3c';
    ctx.fillRect(-cw / 2, -cd / 2, cw, cd);
    ctx.lineWidth = isCabSel ? 3 : 1.5;
    ctx.strokeStyle = isCabSel ? '#fff3b0' : '#ffffff';
    ctx.strokeRect(-cw / 2, -cd / 2, cw, cd);
    // Front direction arrow (+Y on screen is down = -Y in world)
    ctx.fillStyle = '#fff3b0';
    ctx.beginPath();
    ctx.moveTo(0, cd / 2 + 8);
    ctx.lineTo(-6, cd / 2);
    ctx.lineTo(6, cd / 2);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
    drawLabel(ctx, '組合櫃', cx, cy, { size: 12, bg: 'rgba(184,93,41,0.96)', fg: '#ffffff' });
  }

  function setupFloorplanEvents() {
    const canvas = $('floorplan-canvas');
    if (!canvas) return;

    function getMousePos(e) {
      const rect = canvas.getBoundingClientRect();
      return [e.clientX - rect.left, e.clientY - rect.top];
    }

    canvas.addEventListener('mousedown', e => {
      if (!state.currentScene) return;
      const [mx, my] = getMousePos(e);
      const tf = floorplanTransform(canvas);
      const pose = state.currentScene.productPose || { x: 0, y: 1.1, z: 0, rotationDeg: 0 };
      const [cx, cy] = tf.toScreen(Number(pose.x || 0), Number(pose.y || 0));
      if (Math.hypot(mx - cx, my - cy) <= 28) {
        state.selectedTarget = { kind: 'cabinet', index: -1 };
        state.dragging = { kind: 'cabinet' };
        syncSelectedBar();
        drawFloorplan();
        return;
      }
      const props = state.currentScene.props || [];
      for (let i = props.length - 1; i >= 0; i--) {
        const p = props[i];
        const [px, py] = tf.toScreen(Number(p.x || 0), Number(p.y || 0));
        const pw = Math.max(24, Number(p.widthM || 0.8) * tf.scale);
        const pd = Math.max(24, Number(p.depthM || 0.6) * tf.scale);
        if (Math.abs(mx - px) <= pw / 2 && Math.abs(my - py) <= pd / 2) {
          state.selectedTarget = { kind: 'prop', index: i };
          state.dragging = { kind: 'prop', index: i };
          syncSelectedBar();
          drawFloorplan();
          return;
        }
      }
    });

    window.addEventListener('mousemove', e => {
      if (!state.dragging || !state.currentScene) return;
      const [mx, my] = getMousePos(e);
      const tf = floorplanTransform(canvas);
      const [wx, wy] = tf.toWorld(mx, my);
      const clampedX = Math.max(-tf.rw / 2 + 0.25, Math.min(tf.rw / 2 - 0.25, wx));
      const clampedY = Math.max(1.65 - tf.rd + 0.25, Math.min(1.54, wy));
      if (state.dragging.kind === 'cabinet') {
        state.currentScene.productPose = state.currentScene.productPose || { x: 0, y: 1.1, z: 0, rotationDeg: 0 };
        state.currentScene.productPose.x = clampedX;
        state.currentScene.productPose.y = clampedY;
      } else if (state.dragging.kind === 'prop') {
        const p = state.currentScene.props[state.dragging.index];
        if (p) {
          p.x = clampedX;
          p.y = clampedY;
        }
      }
      syncSelectedBar();
      drawFloorplan();
      renderLive3DScene($('scene3d-canvas'), state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
    });

    window.addEventListener('mouseup', () => {
      if (state.dragging) {
        state.dragging = null;
        refreshPreviewPlan();
      }
    });
  }

  // ==================== 3D PERSPECTIVE ROOM & CABINET ENGINE ====================
  function hexToRgb01(hex) {
    const s = String(hex || '').replace('#', '');
    if (s.length !== 6) return [0.75, 0.7, 0.62];
    return [parseInt(s.slice(0, 2), 16) / 255, parseInt(s.slice(2, 4), 16) / 255, parseInt(s.slice(4, 6), 16) / 255];
  }

  function rgbCss(rgb, shade = 1.0, alpha = 1.0) {
    const r = Math.max(0, Math.min(255, Math.round((rgb[0] || 0) * 255 * shade)));
    const g = Math.max(0, Math.min(255, Math.round((rgb[1] || 0) * 255 * shade)));
    const b = Math.max(0, Math.min(255, Math.round((rgb[2] || 0) * 255 * shade)));
    return alpha < 1 ? `rgba(${r},${g},${b},${alpha})` : `rgb(${r},${g},${b})`;
  }

  function compileClientRoomBoxes(sceneCfg) {
    const rw = Number(sceneCfg.roomWidthM || 5.6);
    const rd = Number(sceneCfg.roomDepthM || 4.2);
    const rh = Number(sceneCfg.roomHeightM || 3.0);
    const floorRgb = hexToRgb01(sceneCfg.floorColorHex || '#78583a');
    const wallRgb = hexToRgb01(sceneCfg.wallColorHex || '#b8ab96');
    const sideRgb = hexToRgb01(sceneCfg.sideWallColorHex || '#a3a89c');

    const boxes = [
      { name: 'Floor', size: [rw + 1.0, rd + 1.2, 0.10], location: [0, 0.2, -0.05], color: floorRgb, rotDeg: 0 },
      { name: 'BackWall', size: [rw + 1.0, 0.10, rh], location: [0, 1.65, rh / 2], color: wallRgb, rotDeg: 0 },
      { name: 'Skirting', size: [rw + 1.0, 0.035, 0.09], location: [0, 1.58, 0.045], color: [0.88, 0.86, 0.82], rotDeg: 0 },
      { name: 'SideWall', size: [0.10, rd + 1.2, rh], location: [-rw / 2, 0.2, rh / 2], color: sideRgb, rotDeg: 0 }
    ];

    (sceneCfg.props || []).forEach(p => {
      const px = Number(p.x || 0), py = Number(p.y || 0), pz = Number(p.z || 0);
      let w = Number(p.widthM || 0.8), d = Number(p.depthM || 0.6), h = Number(p.heightM || 0.6);
      const rot = Number(p.rotationDeg || 0);
      const main = hexToRgb01(p.colorHex || '#26534e');
      const acc = hexToRgb01(p.accentColorHex || '#5a3821');
      if (p.type === 'SOFA') {
        boxes.push({ size: [w, d, h * 0.38], location: [px, py, pz + h * 0.25], color: main, rotDeg: rot });
        boxes.push({ size: [w, d * 0.24, h * 0.62], location: [px, py + d * 0.34, pz + h * 0.62], color: main, rotDeg: rot });
        boxes.push({ size: [w * 0.11, d * 0.9, h * 0.52], location: [px - w * 0.45, py, pz + h * 0.45], color: main, rotDeg: rot });
        boxes.push({ size: [w * 0.11, d * 0.9, h * 0.52], location: [px + w * 0.45, py, pz + h * 0.45], color: main, rotDeg: rot });
      } else if (p.type === 'COFFEE_TABLE' || p.type === 'DESK' || p.type === 'BENCH') {
        boxes.push({ size: [w, d, 0.05], location: [px, py, pz + h - 0.025], color: main, rotDeg: rot });
        boxes.push({ size: [0.06, d * 0.8, h - 0.05], location: [px - w * 0.4, py, pz + (h - 0.05) / 2], color: acc, rotDeg: rot });
        boxes.push({ size: [0.06, d * 0.8, h - 0.05], location: [px + w * 0.4, py, pz + (h - 0.05) / 2], color: acc, rotDeg: rot });
      } else if (p.type === 'RUG') {
        boxes.push({ size: [w, d, 0.015], location: [px, py, 0.008], color: main, rotDeg: rot });
      } else if (p.type === 'FLOOR_LAMP') {
        boxes.push({ size: [w * 0.7, d * 0.7, 0.04], location: [px, py, 0.02], color: acc, rotDeg: 0 });
        boxes.push({ size: [0.04, 0.04, h * 0.8], location: [px, py, h * 0.42], color: acc, rotDeg: 0 });
        boxes.push({ size: [w, d, h * 0.22], location: [px, py, h * 0.88], color: main, rotDeg: 0 });
      } else if (p.type === 'WALL_ART' || p.type === 'WINDOW_FRAME') {
        const z0 = pz > 0.1 ? pz : 1.42;
        boxes.push({ size: [w, 0.05, h], location: [px, py, z0], color: acc, rotDeg: rot });
        boxes.push({ size: [w * 0.86, 0.03, h * 0.86], location: [px, py - 0.02, z0], color: main, rotDeg: rot });
      } else if (p.type === 'PLANT') {
        boxes.push({ size: [w * 0.65, d * 0.65, h * 0.35], location: [px, py, h * 0.175], color: acc, rotDeg: 0 });
        boxes.push({ size: [w * 0.92, d * 0.92, h * 0.55], location: [px, py, h * 0.62], color: main, rotDeg: 0 });
      } else if (p.type === 'BED') {
        boxes.push({ size: [w, d, h * 0.26], location: [px, py, h * 0.13], color: acc, rotDeg: rot });
        boxes.push({ size: [w, 0.12, h], location: [px, py + d * 0.45, h * 0.5], color: acc, rotDeg: rot });
        boxes.push({ size: [w * 0.92, d * 0.88, h * 0.22], location: [px, py - 0.03, h * 0.35], color: main, rotDeg: rot });
      } else {
        boxes.push({ size: [w, d, h], location: [px, py, pz + h / 2], color: main, rotDeg: rot });
      }
    });
    return boxes;
  }

  function renderLive3DScene(canvas, sceneCfg, cabinetSpec, viewId = 'THREE_QUARTER', orbit = { yawOffset: 0, pitchOffset: 0, zoom: 1.0 }, themeOverride = null) {
    if (!canvas || !sceneCfg || !cabinetSpec) return;
    const { ctx, W, H } = prepareCanvas(canvas);

    // Sky/World background gradient
    const grad = ctx.createLinearGradient(0, 0, 0, H);
    if (sceneCfg.lightingPreset === 'COZY_EVENING') {
      grad.addColorStop(0, '#2a2630');
      grad.addColorStop(1, '#1a171e');
    } else {
      grad.addColorStop(0, '#3a464e');
      grad.addColorStop(1, '#20262a');
    }
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, W, H);

    const views = {
      THREE_QUARTER: { side: 0.58, distMult: 2.35, elev: 0.34, focal: 1.15 },
      LEFT: { side: -0.58, distMult: 2.35, elev: 0.34, focal: 1.15 },
      FRONT: { side: 0.0, distMult: 2.20, elev: 0.22, focal: 1.25 },
      WIDE: { side: 0.42, distMult: 3.05, elev: 0.42, focal: 0.95 },
      CLOSEUP: { side: 0.32, distMult: 1.55, elev: 0.20, focal: 1.38 }
    };
    const vcfg = views[viewId] || views.THREE_QUARTER;

    const pose = sceneCfg.productPose || { x: 0, y: 1.1, z: 0, rotationDeg: 0 };
    const px = Number(pose.x || 0), py = Number(pose.y || 1.1), pz = Number(pose.z || 0);
    const cabH = (cabinetSpec.height || 900) / 1000;
    const cabW = (cabinetSpec.width || 424) / 1000;
    const extent = Math.max(cabW, cabH, 0.9);
    // Mirror the Blender camera: frame the cabinet together with the furniture so wide shots do not crop the room set.
    const propXs = (sceneCfg.props || []).filter(p => !['WINDOW_FRAME', 'SHEER_CURTAIN'].includes(String(p.type || '').toUpperCase())).map(p => Number(p.x || 0));
    let dist = Math.max(extent * vcfg.distMult, 2.0);
    let midX = px * 0.65;
    if (propXs.length && ['WIDE', 'THREE_QUARTER', 'LEFT', 'FRONT'].includes(viewId)) {
      midX = (px + propXs.reduce((a, b) => a + b, 0) / propXs.length) * 0.5;
      const span = Math.abs(px - Math.min(...propXs)) + 1.0;
      if (viewId === 'WIDE') dist = Math.max(dist, span * 0.78);
      if (viewId === 'FRONT') {
        // 50 mm on a 36 mm sensor: field width is dist * 0.72, so cover span with span / 0.72.
        dist = Math.max(dist, span / 0.72);
        const halfView = dist * 0.4;
        const wHalf = cabW / 2 + 0.25;
        const lo = px + wHalf - halfView;
        const hi = px - wHalf + halfView;
        midX = lo <= hi ? Math.min(Math.max(midX, lo), hi) : px;
      }
    }
    dist = dist / Math.max(0.5, orbit.zoom || 1.0);

    const target = [midX, py * 0.55, pz + cabH * 0.48];
    // yaw 0 = camera in front of the room (-y) looking at the back wall, like the Blender camera; the old
    // atan2(side, -1) put the camera behind the back wall, which mirrored the whole preview left/right.
    const baseYaw = Math.atan2(vcfg.side, 1.0) + (orbit.yawOffset || 0);
    const basePitch = Math.atan(vcfg.elev) + (orbit.pitchOffset || 0);

    const camPos = [
      target[0] + dist * Math.sin(baseYaw) * Math.cos(basePitch),
      target[1] - dist * Math.cos(baseYaw) * Math.cos(basePitch),
      target[2] + dist * Math.sin(basePitch)
    ];

    // Camera basis vectors
    const fwd = [target[0] - camPos[0], target[1] - camPos[1], target[2] - camPos[2]];
    const fLen = Math.hypot(...fwd) || 1;
    fwd[0] /= fLen; fwd[1] /= fLen; fwd[2] /= fLen;
    const upRef = [0, 0, 1];
    let right = [
      fwd[1] * upRef[2] - fwd[2] * upRef[1],
      fwd[2] * upRef[0] - fwd[0] * upRef[2],
      fwd[0] * upRef[1] - fwd[1] * upRef[0]
    ];
    const rLen = Math.hypot(...right) || 1;
    right[0] /= rLen; right[1] /= rLen; right[2] /= rLen;
    const up = [
      right[1] * fwd[2] - right[2] * fwd[1],
      right[2] * fwd[0] - right[0] * fwd[2],
      right[0] * fwd[1] - right[1] * fwd[0]
    ];

    const scale = Math.min(W, H) * vcfg.focal;
    function project(pt) {
      const dx = pt[0] - camPos[0], dy = pt[1] - camPos[1], dz = pt[2] - camPos[2];
      const cz = dx * fwd[0] + dy * fwd[1] + dz * fwd[2];
      if (cz <= 0.12) return null;
      const cx = dx * right[0] + dy * right[1] + dz * right[2];
      const cy = dx * up[0] + dy * up[1] + dz * up[2];
      return [W / 2 + (cx / cz) * scale, H / 2 - (cy / cz) * scale, cz];
    }

    const allBoxes = compileClientRoomBoxes(sceneCfg);

    // Add cabinet components transformed by productPose
    const rotRad = ((Number(pose.rotationDeg || 0)) * Math.PI) / 180;
    const cosR = Math.cos(rotRad), sinR = Math.sin(rotRad);
    const themeCarcass = themeOverride ? hexToRgb01(themeOverride.carcassHex) : null;
    const themeDoors = themeOverride ? (themeOverride.doorPaletteHex || []).map(hexToRgb01) : null;

    (cabinetSpec.components || []).forEach((part, idx) => {
      const lx = part.location[0], ly = part.location[1], lz = part.location[2];
      const wx = px + (lx * cosR - ly * sinR);
      const wy = py + (lx * sinR + ly * cosR);
      const wz = pz + lz;
      let col = part.colorRgb || [0.78, 0.62, 0.40];
      if (themeOverride) {
        col = part.role === 'door' ? themeDoors[idx % themeDoors.length] : themeCarcass;
      }
      allBoxes.push({
        name: part.componentId,
        size: part.size,
        location: [wx, wy, wz],
        color: col,
        rotDeg: Number(pose.rotationDeg || 0),
        isProduct: true,
        role: part.role
      });
    });

    const faces = [];
    const faceIndices = [
      { idx: [0, 1, 2, 3], shade: 0.72 }, // -Z bottom
      { idx: [4, 5, 6, 7], shade: 1.06 }, // +Z top
      { idx: [0, 1, 5, 4], shade: 0.98 }, // -Y front
      { idx: [2, 3, 7, 6], shade: 0.78 }, // +Y back
      { idx: [1, 2, 6, 5], shade: 0.88 }, // +X right
      { idx: [3, 0, 4, 7], shade: 0.83 }  // -X left
    ];

    allBoxes.forEach(box => {
      const [sx, sy, sz] = box.size;
      const [bx, by, bz] = box.location;
      const rad = ((box.rotDeg || 0) * Math.PI) / 180;
      const c = Math.cos(rad), s = Math.sin(rad);
      const localCorners = [
        [-sx / 2, -sy / 2, -sz / 2], [sx / 2, -sy / 2, -sz / 2],
        [sx / 2, sy / 2, -sz / 2], [-sx / 2, sy / 2, -sz / 2],
        [-sx / 2, -sy / 2, sz / 2], [sx / 2, -sy / 2, sz / 2],
        [sx / 2, sy / 2, sz / 2], [-sx / 2, sy / 2, sz / 2]
      ];
      const worldCorners = localCorners.map(([x, y, z]) => [
        bx + x * c - y * s,
        by + x * s + y * c,
        bz + z
      ]);
      const projected = worldCorners.map(project);
      if (projected.some(p => p === null)) return;

      faceIndices.forEach((f, fIdx) => {
        const pts2d = f.idx.map(i => projected[i]);
        const pts3d = f.idx.map(i => worldCorners[i]);
        const center3d = [
          (pts3d[0][0] + pts3d[2][0]) / 2,
          (pts3d[0][1] + pts3d[2][1]) / 2,
          (pts3d[0][2] + pts3d[2][2]) / 2
        ];
        // True Euclidean distance from camera to face center + slight room priority
        let distToCam = Math.hypot(
          center3d[0] - camPos[0],
          center3d[1] - camPos[1],
          center3d[2] - camPos[2]
        );
        if (box.name === 'Floor' || box.name === 'BackWall' || box.name === 'SideWall') {
          distToCam += 15.0; // Always draw room shell behind interior items
        }
        faces.push({
          pts: pts2d,
          depth: distToCam,
          color: box.color,
          shade: f.shade,
          isProduct: Boolean(box.isProduct),
          isFrontDoor: Boolean(box.isProduct && box.role === 'door' && fIdx === 2)
        });
      });
    });

    faces.sort((a, b) => b.depth - a.depth);
    faces.forEach(f => {
      ctx.beginPath();
      ctx.moveTo(f.pts[0][0], f.pts[0][1]);
      for (let i = 1; i < f.pts.length; i++) ctx.lineTo(f.pts[i][0], f.pts[i][1]);
      ctx.closePath();
      ctx.fillStyle = rgbCss(f.color, f.shade);
      ctx.fill();
      ctx.lineWidth = f.isProduct ? 1.1 : 0.6;
      ctx.strokeStyle = f.isProduct ? 'rgba(30,22,15,0.45)' : 'rgba(0,0,0,0.18)';
      ctx.stroke();
    });

    // Watermark badge on 3D preview
    if (!state.thumbMode) drawLabel(ctx, `${sceneCfg.name} · ${themeOverride?.label || cabinetSpec.themeLabel || ''}`, 12, H - 18, { size: 11, bg: 'rgba(18, 28, 25, 0.78)', fg: '#e7f3ee', align: 'left' });
  }

  function setup3DViewportEvents() {
    const canvas = $('scene3d-canvas');
    if (!canvas) return;
    let resizeTimer = null;
    window.addEventListener('resize', () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        drawFloorplan();
        renderLive3DScene(canvas, state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
      }, 120);
    });
    canvas.addEventListener('mousedown', e => {
      state.camOrbit.dragging = true;
      state.camOrbit.lastX = e.clientX;
      state.camOrbit.lastY = e.clientY;
    });
    window.addEventListener('mousemove', e => {
      if (!state.camOrbit.dragging) return;
      const dx = e.clientX - state.camOrbit.lastX;
      const dy = e.clientY - state.camOrbit.lastY;
      state.camOrbit.lastX = e.clientX;
      state.camOrbit.lastY = e.clientY;
      state.camOrbit.yawOffset = Math.max(-1.1, Math.min(1.1, state.camOrbit.yawOffset + dx * 0.007));
      state.camOrbit.pitchOffset = Math.max(-0.35, Math.min(0.55, state.camOrbit.pitchOffset + dy * 0.005));
      renderLive3DScene(canvas, state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
    });
    window.addEventListener('mouseup', () => {
      state.camOrbit.dragging = false;
    });
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      const delta = e.deltaY > 0 ? -0.08 : 0.08;
      state.camOrbit.zoom = Math.max(0.65, Math.min(1.85, state.camOrbit.zoom + delta));
      renderLive3DScene(canvas, state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
    }, { passive: false });
  }

  let previewToken = 0;
  async function refreshPreviewPlan() {
    const token = ++previewToken;
    if (!state.cabinet || !state.currentScene) return;
    try {
      const res = await api('/api/ecommerce-scenes/preview-plan', {
        method: 'POST',
        body: JSON.stringify({
          cabinet: state.cabinet,
          scene: state.currentScene,
          view: $('scene-view').value || 'THREE_QUARTER'
        })
      });
      if (token !== previewToken) return;
      state.previewPlan = res;
      drawFloorplan();
      renderLive3DScene($('scene3d-canvas'), state.currentScene, res.cabinetSpec, $('scene-view').value || 'THREE_QUARTER', state.camOrbit);
      const specKey = `${res.cabinetSpec?.width}x${res.cabinetSpec?.height}|${state.cabinet?.themeId || ''}`;
      if (state.sceneCardsKey !== specKey) {
        state.sceneCardsKey = specKey;
        renderSceneTabs();
      }
    } catch (e) {
      if (token === previewToken) notify(e.message, true);
    }
  }

  // ==================== STEP 3: MATRIX SELECTORS & RENDERING ====================
  function renderMatrixChecklists() {
    const scenes = state.overview?.scenes || [];
    const themes = state.overview?.styleThemes || [];
    const views = state.overview?.cameraViews || [];

    [[scenes, 'matrix-scenes-list', 'mat-scene', 3, 'name'], [themes, 'matrix-themes-list', 'mat-theme', 2, 'label'], [views, 'matrix-views-list', 'mat-view', 1, 'label']].forEach(([items, id, name, checked, label]) => {
      $(id).replaceChildren(...items.map((item, idx) => {
        const wrapper = node('label', 'check-item');
        const input = node('input'); input.type = 'checkbox'; input.name = name; input.value = item.id; input.checked = idx < checked;
        wrapper.append(input, node('span', '', item[label])); return wrapper;
      }));
    });

    document.querySelectorAll('input[name="mat-scene"], input[name="mat-theme"], input[name="mat-view"]').forEach(cb => {
      cb.addEventListener('change', updateMatrixFormula);
    });
    updateMatrixFormula();
  }

  function getSelectedMatrix() {
    const sceneIds = [...document.querySelectorAll('input[name="mat-scene"]:checked')].map(el => el.value);
    const themeIds = [...document.querySelectorAll('input[name="mat-theme"]:checked')].map(el => el.value);
    const views = [...document.querySelectorAll('input[name="mat-view"]:checked')].map(el => el.value);
    return { sceneIds, themeIds, views, total: sceneIds.length * themeIds.length * views.length };
  }

  function updateMatrixFormula() {
    const { sceneIds, themeIds, views, total } = getSelectedMatrix();
    const n = Number($('ai-variants')?.value || 2);
    const ai = state.aiEngine === 'fleet_flux3';
    $('matrix-formula').textContent = `預計產出：${sceneIds.length} 場景 × ${themeIds.length} 配色 × ${views.length} 視角 ＝ ${total} 組${ai ? `，每組 ${n} 張地端 AI 實景（共 ${total * n} 張）` : ''}`;
    $('matrix-count-pill').textContent = `矩陣：${total} 組${ai ? ` · AI ${total * n} 張` : ''}`;
  }

  function generateInstant3DMatrixGallery() {
    const { sceneIds, themeIds, views, total } = getSelectedMatrix();
    if (!total) {
      notify('請至少勾選 1 個場景、1 種配色與 1 個視角', true);
      return;
    }
    if (!state.previewPlan?.cabinetSpec) return;

    const scenesById = Object.fromEntries((state.overview?.scenes || []).map(s => [s.id, s]));
    if (state.currentScene?.id) scenesById[state.currentScene.id] = state.currentScene;
    const themesById = Object.fromEntries((state.overview?.styleThemes || []).map(t => [t.id, t]));
    const viewsById = Object.fromEntries((state.overview?.cameraViews || []).map(v => [v.id, v]));

    const offCanvas = document.createElement('canvas');
    offCanvas.width = 720;
    offCanvas.height = 720;

    const cards = [];
    let count = 0;
    sceneIds.forEach(sid => {
      const scfg = scenesById[sid] || state.currentScene;
      themeIds.forEach(tid => {
        const tcfg = themesById[tid];
        views.forEach(vid => {
          count++;
          const vcfg = viewsById[vid];
          renderLive3DScene(offCanvas, scfg, state.previewPlan.cabinetSpec, vid, { yawOffset: 0, pitchOffset: 0, zoom: 1.0 }, tcfg);
          const dataUrl = offCanvas.toDataURL('image/png');
          const fileName = `${state.cabinet.sku || 'cabinet'}_${sid}_${tid}_${vid}.png`;
          const card = node('article', 'gallery-card');
          const img = node('img'); img.src = dataUrl; img.alt = scfg.name;
          const body = node('div', 'gallery-card-body');
          const links = node('div', 'gallery-links');
          const link = node('a', '', '⬇ 下載高畫質 PNG'); link.href = dataUrl; link.download = fileName;
          links.append(link);
          body.append(node('strong', '', `#${count} · ${scfg.name}`), node('span', '', `配色：${tcfg?.label || tid}`), node('span', '', `視角：${vcfg?.label || vid}`), links);
          card.append(img, body); cards.push(card);
        });
      });
    });

    $('instant-gallery-wrap').hidden = false;
    $('instant-gallery-meta').textContent = `已完成 ${count} 張 720×720 電商情境圖`;
    $('instant-gallery').replaceChildren(...cards);
    notify(`已即時生成 ${count} 張 3D 草圖，可預覽或下載 PNG。`);
  }

  function collectAiOptions() {
    const useFinal = $('ai-use-final-prompt')?.checked && $('ai-final-prompt').value.trim();
    return {
      aiEngine: state.aiEngine || 'fleet_flux3',
      aiStyleId: $('ai-style-select').value || 'AI_NORDIC_SUNLIT_LOFT',
      aiPrompt: $('ai-prompt-input').value.trim(),
      aiVariants: Number($('ai-variants').value || 2),
      aiVariation: $('ai-variation').value || 'faithful',
      aiUpsample: $('ai-upsample').checked,
      aiSeed: Number($('ai-seed').value || 0) || 0,
      aiFinalPrompt: useFinal ? $('ai-final-prompt').value.trim() : '',
      blenderEngine: $('blender-engine') ? $('blender-engine').value : 'auto',
      samples: Number($('matrix-samples').value || 32)
    };
  }

  let batchSubmitting = false;
  async function submitBatch(body, { single = false } = {}) {
    if (batchSubmitting) throw new Error("批次送出中，請稍候");
    batchSubmitting = true;
    const sceneAtSubmit = sceneToken;
    const batchAtSubmit = batchToken;
    try {
      const key = crypto.randomUUID ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
      const payload = JSON.stringify({ ...body, idempotencyKey: key });
      let batch;
      try {
        batch = await api('/api/ecommerce-scenes/batches', { method: 'POST', body: payload });
      } catch (e) {
        if (!(e instanceof TypeError)) throw e;
        batch = await api('/api/ecommerce-scenes/batches', { method: 'POST', body: payload });
      }
      if (sceneAtSubmit !== sceneToken || batchAtSubmit !== batchToken) {
        state.batches = upsertBatch(state.batches, batch);
        renderBatchPicker();
        return batch;
      }
      ++batchToken;
      state.activeBatchId = batch.batchId;
      state.singleBatchId = single ? batch.batchId : null;
      state.batches = upsertBatch(state.batches, batch);
      const effState = batchStatusInfo(batch).state;
      if (!state.historyStateFilter || state.historyStateFilter === effState) {
        if (!state.historyItems.some(b => b.batchId === batch.batchId)) {
          state.historyItems = [batch, ...state.historyItems].sort(compareBatchOrder);
          state.historyOffset += 1;
          state.historyTotal += 1;
        } else {
          state.historyItems = state.historyItems.map(b => (b.batchId === batch.batchId ? batch : b));
        }
      }
      rememberBatch(batch.batchId);
      renderBatchPicker();
      renderBatchHistory();
      renderBlenderBatch(batch);
      pollBlenderBatch(batch.batchId);
      return batch;
    } finally {
      batchSubmitting = false;
    }
  }

  async function startRealBlenderBatch() {
    if ($('blender-matrix-btn').disabled) return;
    const { sceneIds, themeIds, views, total } = getSelectedMatrix();
    if (!total) {
      notify('請至少勾選 1 個場景、1 種配色與 1 個視角', true);
      return;
    }
    const opts = collectAiOptions();
    try {
      $('blender-matrix-btn').disabled = true;
      await submitBatch({ cabinet: state.cabinet, currentScene: state.currentScene, sceneIds, themeIds, views, ...opts });
      notify(`已送出 ${total} 組算圖${opts.aiEngine === 'fleet_flux3' ? `，每組 ${opts.aiVariants} 張地端 AI 實景變化` : ''}；進度在下方成果區。`);
    } catch (e) {
      notify(e.message, true);
    } finally {
      $('blender-matrix-btn').disabled = false;
    }
  }

  async function startSinglePhotorealRender() {
    const button = $('render-single-photoreal-btn');
    if (button.disabled || !state.cabinet || !state.currentScene) return;
    button.disabled = true;
    const opts = collectAiOptions();
    try {
      $('single-photoreal-box').hidden = false;
      $('single-photoreal-status').textContent = '送出中…';
      $('single-photoreal-status').className = 'badge warn';
      $('single-photoreal-content').innerHTML = '<div class="photoreal-loading">Blender Cycles 光追算圖中（約 10～20 秒），之後交給 GPU 艦隊重拍實景…</div>';
      await submitBatch({
        cabinet: state.cabinet,
        currentScene: state.currentScene,
        sceneIds: [state.currentScene.id],
        themeIds: [state.cabinet.themeId || 'THEME_NORDIC_OAK'],
        views: [$('scene-view').value || 'THREE_QUARTER'],
        ...opts,
        samples: 36
      }, { single: true });
    } catch (e) {
      $('single-photoreal-status').textContent = '送出失敗';
      $('single-photoreal-status').className = 'badge bad';
      notify(e.message, true);
    } finally {
      button.disabled = false;
    }
  }

  async function rerunItemVariants(batchId, itemId) {
    const batch = state.lastBatch && state.lastBatch.batchId === batchId ? state.lastBatch : null;
    const item = batch && (batch.items || []).find(x => x.itemId === itemId);
    if (!item) return;
    const scene = (state.overview?.scenes || []).find(s => s.id === item.sceneId) || (state.currentScene?.id === item.sceneId ? state.currentScene : null);
    const opts = collectAiOptions();
    try {
      await submitBatch({
        cabinet: state.cabinet,
        currentScene: scene || state.currentScene,
        sceneIds: [item.sceneId],
        themeIds: [item.themeId],
        views: [item.view],
        ...opts,
        aiSeed: 0
      });
      notify(`已為「${item.sceneName}」再送出 ${opts.aiVariants} 張新的 AI 實景變化。`);
    } catch (e) {
      notify(e.message, true);
    }
  }

  function itemDownloadBase(batchId, itemId) {
    return `/api/ecommerce-scenes/batches/${encodeURIComponent(batchId)}/items/${encodeURIComponent(itemId)}/download`;
  }

  // The fleet console's raw progress note ("等待 GPU 資源:需 20.5GB,目前可用 11.3GB…") just means the card is busy
  // with the previous image; say that instead of alarming people with VRAM arithmetic.
  function friendlyFleetNote(note) {
    const s = String(note || '');
    if (/等待 GPU 資源/.test(s)) {
      const hot = /87°C|降溫/.test(s) ? '，另一張卡過熱暫停派工' : '';
      return `排隊中：GPU 正在處理前面的圖，每張約 25～40 秒${hot}`;
    }
    return s;
  }

  function fleetBlenderStageText(item) {
    const note = item.progressNote ? `（${friendlyFleetNote(item.progressNote)}）` : '';
    const status = String(item.fleetStatus || '').toLowerCase();
    if (status === 'queued' || status === 'pending' || status === 'waiting') return `GPU 艦隊排隊中…${note}`;
    return `GPU 艦隊 Blender 光追中…${note}`;
  }

  function describeStage(batch, item) {
    if (item.state === 'cancelled') return { cls: 'is-failed', text: '已取消' };
    if (item.state === 'interrupted') return { cls: 'is-failed', text: '已中斷' };
    if (item.state === 'failed') return { cls: 'is-failed', text: `失敗：${item.error || '未知錯誤'}` };
    if (item.state === 'queued') {
      if (item.fleetTaskId) {
        const note = item.progressNote ? `（${friendlyFleetNote(item.progressNote)}）` : '';
        return { cls: 'is-queued', text: `已送 GPU 艦隊，排隊等待光追${note}` };
      }
      return { cls: 'is-queued', text: '排隊等待 Blender（上一組算完就輪到）' };
    }
    if (item.stage === 'ai') {
      const vs = item.aiVariants || [];
      const done = vs.filter(v => v.state === 'succeeded').length;
      const active = vs.find(v => v.state === 'running') || vs.find(v => v.state === 'queued');
      const note = active && active.progressNote ? `（${friendlyFleetNote(active.progressNote)}）` : '';
      return { cls: 'is-running', text: `地端 AI 實景生成中 ${done}/${vs.length || batch.aiVariantsPerItem || ''}${note}` };
    }
    if (item.state === 'running') {
      if (item.blenderEngine === 'fleet') return { cls: 'is-running', text: fleetBlenderStageText(item) };
      return { cls: 'is-running', text: `本機 Blender Cycles 光追算圖中…${item.blenderNote ? `（${item.blenderNote}）` : ''}` };
    }
    if (item.state !== 'succeeded') {
      if (batch.state === 'cancelled') return { cls: 'is-failed', text: '已取消' };
      if (batch.state === 'interrupted') return { cls: 'is-failed', text: '已中斷' };
      return { cls: 'is-failed', text: `失敗：${item.error || '未完成'}` };
    }
    if (['failed', 'blocked', 'mock'].includes(String(item.aiState || '').toLowerCase())) return { cls: 'is-failed', text: `AI 實景失敗：${item.aiError || item.aiState}（光追圖仍可用）` };
    if (item.aiState === 'partial') return { cls: 'is-failed', text: '部分 AI 變化失敗' };
    if ((item.aiVariants || []).some(v => ['failed', 'blocked', 'mock'].includes(String(v.state || '').toLowerCase()))) return { cls: 'is-failed', text: '部分 AI 變化失敗' };
    const where = item.blenderEngine === 'fleet' ? '艦隊' : (item.blenderEngine === 'local' ? '本機' : '');
    const meta = item.renderTimeSec ? ` · ${where}Blender ${item.renderTimeSec}s ${item.device || ''}` : (where ? ` · ${where}光追` : '');
    return { cls: 'is-done', text: `完成${meta}` };
  }

  function itemSources(batch, item) {
    const base = itemDownloadBase(batch.batchId, item.itemId);
    const qs = `?workspace=${encodeURIComponent(tenant)}`;
    const sources = [];
    const rendered = item.state === 'succeeded' || item.stage === 'ai';
    (item.aiVariants || []).forEach((v, i) => sources.push({
      key: `v${i + 1}`, label: `AI 實景 ${i + 1}${v.drift ? ' ⚠' : ''}`, state: v.state, drift: Boolean(v.drift),
      note: v.error || (v.drift ? `疑似重影（構圖分數 ${v.driftScore}），建議再生成` : friendlyFleetNote(v.progressNote || '')),
      src: `${base}/ai_local_png${qs}&variant=${i + 1}&inline=true`, dl: `${base}/ai_local_png${qs}&variant=${i + 1}`, seed: v.seed, caption: v.caption
    }));
    if (rendered) {
      sources.push({ key: 'png', label: '3D 光追', state: 'succeeded', src: `${base}/png${qs}&inline=true`, dl: `${base}/png${qs}` });
      if (item.hasAiComposite) sources.push({ key: 'ai_png', label: '內建合成', state: 'succeeded', src: `${base}/ai_png${qs}&inline=true`, dl: `${base}/ai_png${qs}` });
      if (item.hasCutout) sources.push({ key: 'cutout_png', label: '去背', state: 'succeeded', src: `${base}/cutout_png${qs}&inline=true`, dl: `${base}/cutout_png${qs}` });
    }
    return { sources, base, qs, rendered };
  }

  function renderBatchCard(batch, item) {
    const { sources, base, qs, rendered } = itemSources(batch, item);
    const stage = describeStage(batch, item);
    const ready = sources.filter(source => source.state === 'succeeded');
    const primary = ready.find(source => !source.drift) || ready[0];
    const article = document.createElement('article');
    article.className = 'gallery-card';
    article.dataset.itemId = item.itemId;
    const hero = document.createElement(primary ? 'img' : 'div');
    hero.className = primary ? 'card-hero' : 'card-hero photoreal-loading';
    if (primary) {
      hero.id = `bimg-${batch.batchId}-${item.itemId}`;
      hero.src = primary.src;
      hero.alt = item.sceneName;
    } else hero.textContent = stage.text;
    article.append(hero);
    const tabs = document.createElement('div');
    tabs.className = 'card-tabs';
    sources.forEach(source => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'thumb-tab';
      if (['queued', 'running', 'succeeded', 'failed'].includes(source.state)) button.classList.add(`is-${source.state}`);
      if (source.drift) button.classList.add('is-drift');
      if (source === primary) button.classList.add('primary');
      button.dataset.target = hero.id;
      button.dataset.src = source.state === 'succeeded' ? source.src : '';
      button.title = source.note || '';
      button.disabled = source.state !== 'succeeded';
      button.textContent = source.label + (source.state === 'failed' ? ' ✕' : '');
      tabs.append(button);
    });
    article.append(tabs);
    const content = document.createElement('div');
    content.className = 'gallery-card-body';
    const addText = (tag, text, cls) => {
      const el = document.createElement(tag);
      if (cls) el.className = cls;
      el.textContent = text;
      content.append(el);
      return el;
    };
    addText('strong', `#${item.index} · ${item.sceneName}`);
    addText('span', `配色：${item.themeLabel} · 視角：${item.viewLabel}`);
    addText('span', stage.text, `card-stage ${stage.cls}`);
    const caption = (item.aiVariants || []).find(v => v.caption);
    if (caption) addText('div', `AI 描述：${caption.caption}`, 'card-caption').title = caption.caption;
    if (rendered) {
      const links = document.createElement('div');
      links.className = 'gallery-links';
      const addLink = (url, label) => {
        const link = document.createElement('a');
        link.href = url;
        link.textContent = label;
        links.append(link);
      };
      ready.forEach(source => addLink(source.dl, `${source.label} ↓`));
      if (item.hasGlb) addLink(`${base}/glb${qs}`, 'GLB ↓');
      content.append(links);
    }
    if (item.state === 'succeeded' && item.aiEngine === 'fleet_flux3') {
      const actions = document.createElement('div');
      actions.className = 'card-actions';
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn-xs rerun-variants-btn';
      button.dataset.batch = batch.batchId;
      button.dataset.item = item.itemId;
      button.textContent = `再生成 ${$('ai-variants').value} 張新變化`;
      actions.append(button);
      content.append(actions);
    }
    article.append(content);
    return article;
  }

  function renderSingleShowcase(batch, item) {
    const { sources, rendered } = itemSources(batch, item);
    const stage = describeStage(batch, item);
    $('single-photoreal-status').textContent = stage.text;
    $('single-photoreal-status').className = `badge ${stage.cls === 'is-done' ? 'ok' : (stage.cls === 'is-failed' ? 'bad' : 'warn')}`;
    const content = $('single-photoreal-content');
    content.replaceChildren();
    if (!rendered) {
      const loading = document.createElement('div');
      loading.className = 'photoreal-loading';
      loading.textContent = stage.text;
      content.append(loading);
      return;
    }
    const order = { v: 0, png: 1, ai_png: 2, cutout_png: 3 };
    sources.slice().sort((a, b) => (order[a.key.startsWith('v') ? 'v' : a.key] ?? 9) - (order[b.key.startsWith('v') ? 'v' : b.key] ?? 9)).forEach(source => {
      const block = document.createElement('div');
      block.className = 'photoreal-meta';
      const title = document.createElement('h4');
      title.textContent = source.label;
      if (source.seed != null) {
        const seed = document.createElement('span');
        seed.className = 'muted';
        seed.textContent = ` seed ${source.seed}`;
        title.append(seed);
      }
      block.append(title);
      if (source.state !== 'succeeded') {
        const loading = document.createElement('div');
        loading.className = 'photoreal-loading';
        loading.textContent = ['failed', 'blocked', 'mock'].includes(String(source.state || '').toLowerCase()) ? `失敗：${source.note || source.state}` : (source.note || 'GPU 艦隊處理中…');
        block.append(loading);
      } else {
        const img = document.createElement('img');
        img.className = 'photoreal-hero-img';
        img.src = source.src;
        img.alt = source.label;
        const links = document.createElement('div');
        links.className = 'gallery-links';
        const link = document.createElement('a');
        link.className = source.key.startsWith('v') ? 'btn-sm primary' : 'btn-sm';
        link.href = source.dl;
        link.textContent = '下載 PNG';
        links.append(link);
        block.append(img, links);
        if (source.caption) {
          const caption = document.createElement('div');
          caption.className = 'card-caption';
          caption.title = source.caption;
          caption.textContent = `AI 描述：${source.caption}`;
          block.append(caption);
        }
      }
      content.append(block);
    });
  }

  const BATCH_KEY = 'fox3d.scene-studio.batch';
  function rememberBatch(batchId) {
    try { localStorage.setItem(BATCH_KEY, batchId || ''); } catch (e) { /* private mode */ }
  }
  function rememberedBatch() {
    try { return localStorage.getItem(BATCH_KEY) || ''; } catch (e) { return ''; }
  }

  function compareBatchOrder(a, b) {
    const ca = String(a?.createdAt || '');
    const cb = String(b?.createdAt || '');
    if (ca !== cb) return cb.localeCompare(ca);
    return String(b?.batchId || '').localeCompare(String(a?.batchId || ''));
  }

  function upsertBatch(list, batch) {
    if (!batch || !batch.batchId) return list || [];
    return [batch, ...(list || []).filter(b => b.batchId !== batch.batchId)].sort(compareBatchOrder);
  }

  function batchStatusInfo(b) {
    const st = String(b?.state || '');
    const total = Number(b?.total) || 0;
    const succeeded = Number(b?.succeeded) || 0;
    const failed = Number(b?.failed) || 0;
    if (st === 'running') {
      return { state: 'running', label: '執行中', badgeCls: 'badge warn' };
    }
    if (st === 'cancelled') {
      return { state: 'cancelled', label: '已取消', badgeCls: 'badge bad' };
    }
    if (st === 'interrupted') {
      return { state: 'interrupted', label: '已中斷', badgeCls: 'badge bad' };
    }
    const aiFailed = (b?.items || []).some(item =>
      ['failed', 'blocked', 'mock', 'partial'].includes(String(item.aiState || '').toLowerCase()) ||
      (item.aiVariants || []).some(v => ['failed', 'blocked', 'mock'].includes(String(v.state || '').toLowerCase())));
    if (st === 'failed' || failed > 0 || aiFailed || st !== 'completed') {
      return { state: 'failed', label: '失敗', badgeCls: 'badge bad' };
    }
    return { state: 'completed', label: '已完成', badgeCls: 'badge ok', summaryLabel: `完成 ${succeeded}/${total}` };
  }

  function batchLabel(b) {
    const when = b.createdAt ? new Date(b.createdAt) : null;
    const ts = when && !isNaN(when) ? `${String(when.getMonth() + 1).padStart(2, '0')}/${String(when.getDate()).padStart(2, '0')} ${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}` : '';
    const info = batchStatusInfo(b);
    const st = info.summaryLabel || info.label;
    const ai = b.aiVariantsPerItem ? ` · AI×${b.aiVariantsPerItem}` : '';
    return `${ts} · ${b.total ?? 0} 組${ai} · ${st} · ${b.cabinetName || ''}`;
  }

  function renderBatchPicker() {
    const sel = $('batch-picker');
    if (!sel) return;
    const list = state.batches || [];
    sel.replaceChildren();
    if (!list.length) sel.add(new Option('尚無批次', ''));
    list.forEach(b => sel.add(new Option(batchLabel(b), b.batchId)));
    if (state.activeBatchId && list.some(b => b.batchId === state.activeBatchId)) sel.value = state.activeBatchId;
  }

  let deleteSnapshot = null;
  let deleteInFlight = false;

  function setDeleteControlsLocked(locked) {
    if ($('batch-delete')) $('batch-delete').disabled = locked;
    const list = $('batch-history-list');
    if (list) {
      list.inert = locked;
      list.querySelectorAll('.history-delete-btn').forEach(btn => {
        btn.disabled = locked || btn.dataset.running === 'true';
      });
    }
  }

  function openDeleteBatchDialog(batch, triggerBtn = null) {
    const dialog = $('batch-delete-dialog');
    if (deleteInFlight || deleteSnapshot || !dialog || dialog.open || (triggerBtn && triggerBtn.disabled)) return;
    if (!batch || !batch.batchId || batch.state === 'running') return;
    dialog.returnValue = '';
    deleteSnapshot = {
      batchId: String(batch.batchId),
      label: batchLabel(batch),
      triggerBtn
    };
    const summary = $('batch-delete-summary');
    if (summary) {
      summary.textContent = `確定要刪除批次「${deleteSnapshot.batchId}」（${deleteSnapshot.label}）嗎？刪除後無法還原。`;
    }
    setDeleteControlsLocked(true);
    dialog.showModal();
  }

  async function executeDeleteBatch() {
    if (deleteInFlight || !deleteSnapshot) return;
    const snap = deleteSnapshot;
    const dialog = $('batch-delete-dialog');
    const confirmBtn = $('batch-delete-confirm');
    const cancelBtn = $('batch-delete-cancel');
    deleteInFlight = true;
    if (confirmBtn) confirmBtn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = true;
    setDeleteControlsLocked(true);
    try {
      await api(`/api/ecommerce-scenes/batches/${encodeURIComponent(snap.batchId)}`, { method: 'DELETE' });
      deleteSnapshot = null;
      if (dialog && dialog.open) {
        dialog.returnValue = 'confirm';
        dialog.close('confirm');
      }
      state.batches = (state.batches || []).filter(b => b.batchId !== snap.batchId);
      if (state.historyItems.some(b => b.batchId === snap.batchId)) {
        state.historyItems = state.historyItems.filter(b => b.batchId !== snap.batchId);
        state.historyOffset = Math.max(0, state.historyOffset - 1);
        state.historyTotal = Math.max(0, state.historyTotal - 1);
      }
      if (state.activeBatchId === snap.batchId) {
        clearTimeout(state.pollTimer);
        ++batchToken;
        state.activeBatchId = null;
        state.lastBatch = null;
        rememberBatch('');
        $('blender-gallery').replaceChildren();
        $('blender-batch-status').textContent = '批次已刪除';
        $('blender-batch-status').className = 'badge';
        $('batch-delete').hidden = true;
        $('download-zip-link').hidden = true;
        if ($('batch-rerun')) $('batch-rerun').hidden = true;
      }
      renderBatchPicker();
      renderBatchHistory();
      notify('已刪除批次。');
    } catch (e) {
      notify(e.message, true);
    } finally {
      deleteInFlight = false;
      if (confirmBtn) confirmBtn.disabled = false;
      if (cancelBtn) cancelBtn.disabled = false;
      if (!dialog || !dialog.open) {
        deleteSnapshot = null;
      }
      setDeleteControlsLocked(Boolean(dialog && dialog.open));
    }
  }

  function renderBatchHistory() {
    const listEl = $('batch-history-list');
    const summaryEl = $('batch-history-summary');
    const moreBtn = $('batch-history-more');
    if (!listEl) return;
    const items = state.historyItems || [];
    const total = Math.max(Number(state.historyTotal) || 0, items.length);
    const skipped = Number(state.historySkipped) || 0;
    if (summaryEl) {
      summaryEl.textContent = `共 ${total} 批（已載入 ${items.length} 批${skipped ? ` · 略過壞檔 ${skipped} 筆` : ''}）`;
    }
    listEl.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'batch-history-empty muted';
      empty.textContent = state.historyLoading ? '載入歷史批次中…' : '尚無符合條件的批次紀錄';
      listEl.append(empty);
    } else {
      items.forEach(b => {
        const info = batchStatusInfo(b);
        const row = document.createElement('div');
        row.className = `batch-history-row${state.activeBatchId === b.batchId ? ' active' : ''}`;
        row.dataset.batchId = String(b.batchId || '');
        row.dataset.state = info.state;

        const main = document.createElement('div');
        main.className = 'batch-history-info';

        const statusBadge = document.createElement('span');
        statusBadge.className = `${info.badgeCls} batch-history-status`;
        statusBadge.textContent = info.label;
        main.append(statusBadge);

        const title = document.createElement('strong');
        title.className = 'batch-history-title';
        title.textContent = String(b.cabinetName || b.cabinetSku || b.batchId || '');
        main.append(title);

        const meta = document.createElement('span');
        meta.className = 'batch-history-meta muted';
        const when = b.createdAt ? new Date(b.createdAt) : null;
        const ts = when && !isNaN(when)
          ? `${String(when.getFullYear())}-${String(when.getMonth() + 1).padStart(2, '0')}-${String(when.getDate()).padStart(2, '0')} ${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}`
          : String(b.createdAt || '');
        const totalCount = Number(b.total) || 0;
        const succCount = Number(b.succeeded) || 0;
        const failCount = Number(b.failed) || 0;
        const countText = totalCount ? ` · 成功 ${succCount}/${totalCount}${failCount ? ` · 失敗 ${failCount}` : ''}` : '';
        meta.textContent = `${b.batchId || ''}${ts ? ` · ${ts}` : ''}${countText}`;
        main.append(meta);

        const actions = document.createElement('div');
        actions.className = 'btn-group batch-history-actions';

        const openBtn = document.createElement('button');
        openBtn.type = 'button';
        openBtn.className = 'btn-xs history-open-btn';
        openBtn.dataset.batchId = String(b.batchId || '');
        openBtn.textContent = '開啟';
        openBtn.addEventListener('click', () => showBatch(b.batchId));
        actions.append(openBtn);

        const canZip = b.state !== 'running' && (Number(b.succeeded) > 0 || (b.succeeded === undefined && info.state === 'completed'));
        if (canZip) {
          const zipLink = document.createElement('a');
          zipLink.className = 'btn-xs history-zip-link';
          zipLink.dataset.batchId = String(b.batchId || '');
          zipLink.href = `/api/ecommerce-scenes/batches/${encodeURIComponent(b.batchId)}/zip?workspace=${encodeURIComponent(tenant)}`;
          zipLink.textContent = '下載 .zip';
          actions.append(zipLink);
        }

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'btn-xs danger history-delete-btn';
        delBtn.dataset.batchId = String(b.batchId || '');
        delBtn.dataset.running = String(b.state === 'running');
        delBtn.disabled = b.state === 'running' || deleteInFlight || Boolean(deleteSnapshot);
        delBtn.textContent = '刪除';
        delBtn.addEventListener('click', () => openDeleteBatchDialog(b, delBtn));
        actions.append(delBtn);

        row.append(main, actions);
        listEl.append(row);
      });
    }
    if (moreBtn) {
      const hasMore = items.length < total && state.historyOffset < total;
      moreBtn.hidden = !hasMore && !state.historyLoading;
      moreBtn.disabled = state.historyLoading;
      moreBtn.textContent = state.historyLoading ? '載入中…' : `載入更多（${items.length}/${total}）`;
    }
  }

  async function loadBatchHistory({ append = false, silent = false } = {}) {
    if (append && state.historyLoading) return;
    const moreBtn = $('batch-history-more');
    const refreshBtn = $('batch-history-refresh');
    state.historyLoading = true;
    if (moreBtn) moreBtn.disabled = true;
    if (refreshBtn) refreshBtn.disabled = true;
    const filterState = $('batch-history-state') ? $('batch-history-state').value : state.historyStateFilter;
    state.historyStateFilter = filterState;
    const offset = append ? state.historyOffset : 0;
    const limit = state.historyLimit || 15;
    const token = ++state.historyToken;
    try {
      const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
      if (filterState) params.set('state', filterState);
      const res = await api(`/api/ecommerce-scenes/batches?${params.toString()}`);
      if (token !== state.historyToken) return;
      const incoming = Array.isArray(res.items) ? res.items : [];
      if (append) {
        const seen = new Set(state.historyItems.map(b => b.batchId));
        for (const b of incoming) {
          if (b && b.batchId && !seen.has(b.batchId)) {
            seen.add(b.batchId);
            state.historyItems.push(b);
          }
        }
        state.historyOffset = offset + incoming.length;
      } else {
        state.historyItems = [...incoming];
        state.historyOffset = incoming.length;
      }
      state.historyTotal = Number.isFinite(Number(res.total)) ? Number(res.total) : state.historyItems.length;
      state.historySkipped = Number(res.skipped) || 0;
      if (!filterState && incoming.length) {
        const merged = new Map();
        for (const b of [...state.historyItems, ...(state.batches || [])]) {
          if (b && b.batchId && !merged.has(b.batchId)) merged.set(b.batchId, b);
        }
        state.batches = [...merged.values()].sort(compareBatchOrder);
        renderBatchPicker();
      }
    } catch (e) {
      if (!silent && token === state.historyToken) notify(e.message, true);
    } finally {
      if (token === state.historyToken) {
        state.historyLoading = false;
        if (moreBtn) moreBtn.disabled = false;
        if (refreshBtn) refreshBtn.disabled = false;
        renderBatchHistory();
      }
    }
  }

  async function refreshBatchList(selectId) {
    try {
      const ov = await api('/api/ecommerce-scenes/overview');
      state.overview = ov;
      state.batches = ov.batches || [];
      renderBatchPicker();
      await loadBatchHistory({ append: false, silent: true });
      if (selectId) await showBatch(selectId);
    } catch (e) {
      notify(e.message, true);
    }
  }

  let batchToken = 0;
  async function showBatch(batchId) {
    if (!batchId) return;
    clearTimeout(state.pollTimer);
    const token = ++batchToken;
    state.activeBatchId = batchId;
    state.singleBatchId = null;
    rememberBatch(batchId);
    try {
      const batch = await api(`/api/ecommerce-scenes/batches/${encodeURIComponent(batchId)}`);
      if (token !== batchToken || state.activeBatchId !== batchId) return;
      state.batches = upsertBatch(state.batches, batch);
      if (state.historyItems.some(b => b.batchId === batchId)) {
        state.historyItems = state.historyItems.map(b => (b.batchId === batchId ? batch : b));
      }
      renderBatchPicker();
      renderBatchHistory();
      renderBlenderBatch(batch);
      if (batch.state === 'running') pollBlenderBatch(batch.batchId);
    } catch (e) {
      if (token === batchToken && state.activeBatchId === batchId) notify(e.message, true);
    }
  }

  function renderBlenderBatch(batch) {
    if (!batch) return;
    state.lastBatch = batch;
    const picker = $('batch-picker');
    if (picker && picker.value !== batch.batchId && (state.batches || []).some(b => b.batchId === batch.batchId)) picker.value = batch.batchId;
    const info = batchStatusInfo(batch);
    const running = info.state === 'running';
    const aiNote = batch.aiVariantsPerItem ? ` · ${batch.aiEngineLabel || '地端 AI'} ×${batch.aiVariantsPerItem}` : '';
    const statusEl = $('blender-batch-status');
    const aiWaiting = running && (batch.items || []).filter(it => it.stage === 'ai').length;
    statusEl.textContent = `${info.label} ${batch.completed ?? 0}/${batch.total ?? 0} · 成功 ${batch.succeeded ?? 0}${batch.failed ? ` · 失敗 ${batch.failed}` : ''}${aiNote}${aiWaiting ? ` · ${aiWaiting} 組等 GPU` : ''}`;
    statusEl.className = info.badgeCls;
    $('batch-cancel').hidden = !running || Boolean(batch.cancelRequested);
    $('batch-delete').hidden = running;
    const rerunBtn = $('batch-rerun');
    if (rerunBtn) rerunBtn.hidden = !(batch.request && batch.state !== 'running');
    const zipLink = $('download-zip-link');
    if (batch.succeeded > 0) {
      zipLink.hidden = false;
      zipLink.href = `/api/ecommerce-scenes/batches/${encodeURIComponent(batch.batchId)}/zip?workspace=${encodeURIComponent(tenant)}`;
    } else {
      zipLink.hidden = true;
    }
    $('blender-gallery').replaceChildren(...(batch.items || []).map(item => renderBatchCard(batch, item)));

    const first = (batch.items || [])[0];
    if (first && state.singleBatchId === batch.batchId && $('single-photoreal-box') && !$('single-photoreal-box').hidden) {
      renderSingleShowcase(batch, first);
    }
  }

  async function pollBlenderBatch(batchId) {
    const token = batchToken;
    clearTimeout(state.pollTimer);
    try {
      const batch = await api(`/api/ecommerce-scenes/batches/${encodeURIComponent(batchId)}`);
      if (token !== batchToken || state.activeBatchId !== batchId) return;
      state.batches = (state.batches || []).map(b => (b.batchId === batch.batchId ? batch : b));
      if (batch.state !== 'running') {
        renderBatchPicker();
        // A state transition can change filtered membership, totals and pagination.
        // Reload from the server, invalidating any older in-flight history request.
        loadBatchHistory({ append: false });
      }
      renderBlenderBatch(batch);
      if (batch.state === 'running') {
        state.pollTimer = setTimeout(() => pollBlenderBatch(batchId), 2500);
      } else {
        const aiCount = (batch.items || []).reduce((n, it) => n + (it.aiVariants || []).filter(v => v.state === 'succeeded').length, 0);
        const success = batch.state === 'completed' && !batch.failed && !(batch.items || []).some(it => ['failed', 'blocked', 'mock', 'partial'].includes(String(it.aiState || '').toLowerCase()) || (it.aiVariants || []).some(v => ['failed', 'blocked', 'mock'].includes(String(v.state || '').toLowerCase())));
        notify(success ? `批次完成：${batch.succeeded}/${batch.total} 組光追圖${aiCount ? `、${aiCount} 張地端 AI 實景` : ''}。` : (batch.state === 'cancelled' ? '批次已取消。' : '批次失敗或已中斷。'), !success);
        refreshEngineStatus();
      }
    } catch (e) {
      if (token === batchToken && state.activeBatchId === batchId) notify(e.message, true);
    }
  }

  // ==================== WIRE UI EVENTS ====================
  function bindEvents() {
    ['cab-name', 'cab-sku', 'cab-depth', 'cab-panel', 'cab-door', 'cab-gap'].forEach(id => {
      $(id).addEventListener('change', () => {
        state.cabinet.name = $('cab-name').value;
        state.cabinet.sku = $('cab-sku').value;
        state.cabinet.depthMm = Number($('cab-depth').value || 295);
        state.cabinet.panelMm = Number($('cab-panel').value || 15);
        state.cabinet.doorMm = Number($('cab-door').value || 15);
        state.cabinet.gapMm = Number($('cab-gap').value || 2);
        syncCabinetHeaderBadge();
        refreshPreviewPlan();
      });
    });

    $('add-col-btn').addEventListener('click', () => {
      if (state.cabinet.columns.length >= 5) {
        notify('單組並排上限為 5 欄櫃體', true);
        return;
      }
      state.cabinet.columns.push({
        widthMm: 424,
        heightMm: 900,
        rows: 3,
        cells: [{ mode: 'DOOR' }, { mode: 'OPEN' }, { mode: 'DOOR' }]
      });
      renderColumnsEditor();
      refreshPreviewPlan();
    });

    $('remove-col-btn').addEventListener('click', () => {
      if (state.cabinet.columns.length <= 1) return;
      state.cabinet.columns.pop();
      renderColumnsEditor();
      refreshPreviewPlan();
    });

    ['scene-name', 'scene-category', 'scene-lighting', 'scene-view', 'room-w', 'room-d', 'room-h', 'wall-color', 'side-color', 'floor-color'].forEach(id => {
      $(id).addEventListener('change', () => {
        if (!state.currentScene) return;
        state.currentScene.name = $('scene-name').value;
        state.currentScene.category = $('scene-category').value;
        state.currentScene.lightingPreset = $('scene-lighting').value;
        state.currentScene.roomWidthM = Number($('room-w').value || 5.6);
        state.currentScene.roomDepthM = Number($('room-d').value || 4.2);
        state.currentScene.roomHeightM = Number($('room-h').value || 3.0);
        state.currentScene.wallColorHex = $('wall-color').value;
        state.currentScene.sideWallColorHex = $('side-color').value;
        state.currentScene.floorColorHex = $('floor-color').value;
        renderCameraPills();
        refreshPreviewPlan();
      });
    });

    $('sel-rot').addEventListener('change', () => {
      if (!state.currentScene) return;
      const deg = Number($('sel-rot').value || 0);
      if (state.selectedTarget.kind === 'cabinet') {
        state.currentScene.productPose.rotationDeg = deg;
      } else {
        const p = state.currentScene.props?.[state.selectedTarget.index];
        if (p) p.rotationDeg = deg;
      }
      syncSelectedBar();
      refreshPreviewPlan();
    });

    $('sel-color').addEventListener('input', () => {
      const p = state.currentScene?.props?.[state.selectedTarget.index];
      if (!p) return;
      p.colorHex = $('sel-color').value;
      drawFloorplan();
      renderLive3DScene($('scene3d-canvas'), state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
    });

    $('sel-w').addEventListener('change', () => {
      const p = state.currentScene?.props?.[state.selectedTarget.index];
      if (!p) return;
      p.widthM = Math.max(0.2, Math.min(4.0, Number($('sel-w').value) || 1.0));
      refreshPreviewPlan();
    });

    $('sel-d').addEventListener('change', () => {
      const p = state.currentScene?.props?.[state.selectedTarget.index];
      if (!p) return;
      p.depthM = Math.max(0.1, Math.min(4.0, Number($('sel-d').value) || 0.6));
      refreshPreviewPlan();
    });

    $('sel-delete-btn').addEventListener('click', () => {
      if (state.selectedTarget.kind !== 'prop' || !state.currentScene?.props) return;
      state.currentScene.props.splice(state.selectedTarget.index, 1);
      state.selectedTarget = { kind: 'cabinet', index: -1 };
      syncSelectedBar();
      refreshPreviewPlan();
    });

    $('new-scene-btn').addEventListener('click', () => {
      ++sceneToken;
      ++batchToken;
      clearTimeout(state.pollTimer);
      state.currentScene = {
        id: 'SCENE_CUSTOM_' + Date.now().toString(36).toUpperCase(),
        name: '我的自訂電商場景',
        category: '自訂空間',
        builtin: false,
        roomWidthM: 5.4,
        roomDepthM: 4.0,
        roomHeightM: 3.0,
        wallColorHex: '#c9bfae',
        sideWallColorHex: '#b5bcb5',
        floorColorHex: '#826142',
        lightingPreset: 'WARM_SUNLIGHT',
        productPose: { x: 0.0, y: 1.12, z: 0.0, rotationDeg: 0 },
        props: [
          { id: 'p1', type: 'RUG', label: '地毯', x: 0.0, y: 0.3, z: 0.0, widthM: 2.2, depthM: 1.4, heightM: 0.015, rotationDeg: 0, colorHex: '#e5ddd0', accentColorHex: '#cabba6' },
          { id: 'p2', type: 'PLANT', label: '室內植栽', x: 1.1, y: 1.05, z: 0.0, widthM: 0.42, depthM: 0.42, heightM: 0.92, rotationDeg: 0, colorHex: '#2e6b47', accentColorHex: '#c87d55' }
        ]
      };
      syncSceneInputsFromState();
      refreshPreviewPlan();
      notify('已建立新房間：點上方家具道具加入，再到 2D 平面圖拖拉擺放。');
    });

    $('save-scene-btn').addEventListener('click', async () => {
      const btn = $('save-scene-btn');
      if (!state.currentScene || btn.disabled) return;
      btn.disabled = true;
      const token = sceneToken;
      try {
        const payload = clone(state.currentScene);
        if (payload.builtin) {
          payload.id = 'SCENE_CUSTOM_' + Date.now().toString(36).toUpperCase();
          payload.name = $('scene-name').value + ' (自訂版)';
          payload.builtin = false;
        }
        const saved = await api('/api/ecommerce-scenes/scenes', {
          method: 'POST',
          body: JSON.stringify(payload)
        });
        const ov = await api('/api/ecommerce-scenes/overview');
        state.overview = ov;
        if (token !== sceneToken) return;
        ++sceneToken;
        state.currentScene = clone(saved);
        syncSceneInputsFromState();
        renderMatrixChecklists();
        notify(`已儲存場景「${saved.name}」，步驟 3 的場景清單已同步。`);
      } catch (e) {
        notify(e.message, true);
      } finally { btn.disabled = false; }
    });

    $('delete-scene-btn').addEventListener('click', async () => {
      const btn = $('delete-scene-btn');
      if (!state.currentScene || state.currentScene.builtin || btn.disabled) return;
      btn.disabled = true;
      const token = sceneToken;
      try {
        await api(`/api/ecommerce-scenes/scenes/${encodeURIComponent(state.currentScene.id)}`, { method: 'DELETE' });
        const ov = await api('/api/ecommerce-scenes/overview');
        state.overview = ov;
        if (token !== sceneToken) return;
        ++sceneToken;
        state.currentScene = clone(ov.scenes[0]);
        syncSceneInputsFromState();
        renderMatrixChecklists();
        refreshPreviewPlan();
        notify('已刪除自訂場景。');
      } catch (e) {
        notify(e.message, true);
      } finally { btn.disabled = false; }
    });

    $('reset-cam-btn').addEventListener('click', () => {
      state.camOrbit = { yawOffset: 0, pitchOffset: 0, zoom: 1.0, dragging: false, lastX: 0, lastY: 0 };
      renderLive3DScene($('scene3d-canvas'), state.currentScene, state.previewPlan?.cabinetSpec, $('scene-view').value, state.camOrbit);
    });

    $('snapshot-png-btn').addEventListener('click', () => {
      const canvas = $('scene3d-canvas');
      const url = canvas.toDataURL('image/png');
      const a = document.createElement('a');
      a.href = url;
      a.download = `${state.cabinet?.sku || 'cabinet'}_${state.currentScene?.id || 'scene'}.png`;
      a.click();
    });

    $('check-all-scenes').addEventListener('click', () => {
      document.querySelectorAll('input[name="mat-scene"]').forEach(cb => { cb.checked = true; });
      updateMatrixFormula();
    });

    $('check-all-themes').addEventListener('click', () => {
      document.querySelectorAll('input[name="mat-theme"]').forEach(cb => { cb.checked = true; });
      updateMatrixFormula();
    });

    $('instant-matrix-btn').addEventListener('click', generateInstant3DMatrixGallery);
    $('blender-matrix-btn').addEventListener('click', startRealBlenderBatch);
    if ($('render-single-photoreal-btn')) {
      $('render-single-photoreal-btn').addEventListener('click', startSinglePhotorealRender);
    }
    if ($('sel-ph-model')) {
      $('sel-ph-model').addEventListener('change', () => {
        const p = state.currentScene?.props?.[state.selectedTarget.index];
        if (!p) return;
        const val = $('sel-ph-model').value;
        if (val) {
          p.glbPath = val;
        } else {
          delete p.glbPath;
        }
        refreshPreviewPlan();
        notify('已切換此家具的 3D 高模；按「算這張逼真圖」即可套用。');
      });
    }
    if ($('upload-glb-btn') && $('upload-glb-input')) {
      $('upload-glb-btn').addEventListener('click', () => $('upload-glb-input').click());
      $('upload-glb-input').addEventListener('change', async (ev) => {
        const file = ev.target.files && ev.target.files[0];
        const btn = $('upload-glb-btn');
        if (!file || !state.currentScene || btn.disabled) return;
        const token = sceneToken;
        btn.disabled = true;
        ev.target.disabled = true;
        try {
          notify(`正在匯入 3D 家具模型「${file.name}」…`);
          const reader = new FileReader();
          const dataBase64 = await new Promise((resolve, reject) => {
            reader.onload = () => resolve(String(reader.result || ''));
            reader.onerror = () => reject(new Error('讀取檔案失敗'));
            reader.readAsDataURL(file);
          });
          const res = await api('/api/ecommerce-scenes/props/upload-glb', {
            method: 'POST',
            body: JSON.stringify({ filename: file.name, dataBase64 })
          });
          if (token !== sceneToken) return;
          state.currentScene.props = state.currentScene.props || [];
          state.currentScene.props.push({
            id: res.propId,
            type: 'CUSTOM_BOX',
            label: res.label,
            glbPath: res.glbPath,
            x: -0.8,
            y: 0.4,
            z: 0.0,
            widthM: 0.75,
            depthM: 0.75,
            heightM: 0.85,
            rotationDeg: 0,
            colorHex: '#a38970',
            accentColorHex: '#5e4934'
          });
          state.selectedTarget = { kind: 'prop', index: state.currentScene.props.length - 1 };
          syncSelectedBar();
          await refreshPreviewPlan();
          notify(`已將「${res.label}」放入房間；可在平面圖拖拉位置，Blender 算圖時會載入此 GLB。`);
        } catch (err) {
          notify(err.message, true);
        } finally {
          ev.target.value = '';
          ev.target.disabled = false;
          btn.disabled = false;
        }
      });
    }

    // ---- 地端 AI 實景：engine panel, prompt preview, fleet settings, gallery delegation
    $('ai-engine-refresh').addEventListener('click', refreshEngineStatus);
    $('ai-prompt-preview-btn').addEventListener('click', () => previewAiPrompt(false));
    $('ai-prompt-polish-btn').addEventListener('click', () => previewAiPrompt(true));
    $('ai-variants').addEventListener('change', updateMatrixFormula);
    if ($('blender-engine')) {
      $('blender-engine').addEventListener('change', async () => {
        const input = $('blender-engine');
        if (input.disabled) return;
        input.disabled = true;
        try {
          await api('/api/ecommerce-scenes/ai-settings', { method: 'POST', body: JSON.stringify({ blenderEngine: $('blender-engine').value }) });
          refreshEngineStatus();
        } catch (e) { notify(`儲存光追引擎失敗：${e.message}`, true); }
        finally { input.disabled = false; }
      });
    }
    ['ai-variation', 'ai-upsample', 'ai-pin-product'].forEach(id => {
      $(id).addEventListener('change', async () => {
        const input = $(id);
        if (input.disabled) return;
        input.disabled = true;
        try {
          await api('/api/ecommerce-scenes/ai-settings', { method: 'POST', body: JSON.stringify({ aiVariation: $('ai-variation').value, aiUpsample: $('ai-upsample').checked, aiPinProduct: $('ai-pin-product').checked, aiVariants: Number($('ai-variants').value || 2) }) });
        } catch (e) { notify(e.message, true); }
        finally { input.disabled = false; }
      });
    });
    $('fleet-settings-save').addEventListener('click', async () => {
      const btn = $('fleet-settings-save');
      if (btn.disabled) return;
      btn.disabled = true;
      const payload = {
        fleetApiUrl: $('fleet-url').value.trim(),
        publicBaseUrl: $('public-base-url').value.trim(),
        aiVariants: Number($('ai-variants').value || 2),
        aiVariation: $('ai-variation').value,
        aiUpsample: $('ai-upsample').checked,
        aiPinProduct: $('ai-pin-product').checked,
        imageEngine: state.aiEngine
      };
      const tok = $('fleet-token').value.trim();
      if (tok) payload.fleetToken = tok;
      try {
        await api('/api/ecommerce-scenes/ai-settings', { method: 'POST', body: JSON.stringify(payload) });
        $('fleet-token').value = '';
        notify('已儲存 GPU 艦隊設定。');
        await refreshAiKeyStatus();
        refreshEngineStatus();
      } catch (e) {
        notify(e.message, true);
      } finally {
        btn.disabled = false;
      }
    });
    const delegateGallery = root => {
      if (!root) return;
      root.addEventListener('click', ev => {
        const tab = ev.target.closest('.thumb-tab');
        if (tab && tab.dataset.src) {
          const img = $(tab.dataset.target);
          if (img) img.src = tab.dataset.src;
          tab.parentElement.querySelectorAll('.thumb-tab').forEach(b => b.classList.remove('primary'));
          tab.classList.add('primary');
          return;
        }
        const rerun = ev.target.closest('.rerun-variants-btn');
        if (rerun && !rerun.disabled) {
          rerun.disabled = true;
          rerunItemVariants(rerun.dataset.batch, rerun.dataset.item).finally(() => { rerun.disabled = false; });
        }
      });
    };
    delegateGallery($('blender-gallery'));
    $('batch-picker').addEventListener('change', () => showBatch($('batch-picker').value));
    $('batch-rerun').addEventListener('click', async () => {
      const b = state.lastBatch;
      if (!b || !b.request || $('batch-rerun').disabled) return;
      $('batch-rerun').disabled = true;
      try {
        await submitBatch({ ...b.request, aiSeed: 0 });
        notify(`已用同樣設定重新送出 ${b.total} 組。`);
      } catch (e) {
        notify(e.message, true);
      } finally {
        $('batch-rerun').disabled = false;
      }
    });
    const cancelBtn = $('batch-cancel');
    if (cancelBtn) {
      cancelBtn.addEventListener('click', async () => {
        const batchId = state.lastBatch && state.lastBatch.batchId;
        if (!batchId || cancelBtn.disabled) return;
        cancelBtn.disabled = true;
        try {
          if (!window.confirm('確定取消此批次？')) return;
          const path = `/api/ecommerce-scenes/batches/${encodeURIComponent(batchId)}/cancel`;
          const result = await api(path, { method: 'POST' });
          if (state.activeBatchId === batchId) { ++batchToken; clearTimeout(state.pollTimer); }
          state.batches = upsertBatch(state.batches, result);
          if (state.historyItems.some(b => b.batchId === batchId)) {
            state.historyItems = state.historyItems.map(b => (b.batchId === batchId ? result : b));
          }
          renderBatchPicker();
          renderBatchHistory();
          if (state.activeBatchId === batchId) {
            renderBlenderBatch(result);
            if (result.state === 'running') pollBlenderBatch(batchId);
          }
        } catch (e) {
          notify(e.message, true);
        } finally {
          cancelBtn.disabled = false;
        }
      });
    }
    const deleteBtn = $('batch-delete');
    if (deleteBtn) {
      deleteBtn.addEventListener('click', () => {
        if (!state.lastBatch || deleteBtn.disabled) return;
        openDeleteBatchDialog(state.lastBatch, deleteBtn);
      });
    }
    const deleteDialog = $('batch-delete-dialog');
    if (deleteDialog) {
      deleteDialog.addEventListener('close', () => {
        if (!deleteInFlight) {
          deleteSnapshot = null;
          setDeleteControlsLocked(false);
        }
      });
    }
    const deleteForm = $('batch-delete-form');
    if (deleteForm) {
      deleteForm.addEventListener('submit', async e => {
        if (e.submitter && e.submitter.value !== 'confirm') {
          deleteSnapshot = null;
          setDeleteControlsLocked(false);
          return;
        }
        e.preventDefault();
        await executeDeleteBatch();
      });
    }
    if ($('batch-history-state')) {
      $('batch-history-state').addEventListener('change', () => {
        state.historyLoading = false;
        loadBatchHistory({ append: false });
      });
    }
    if ($('batch-history-more')) {
      $('batch-history-more').addEventListener('click', () => loadBatchHistory({ append: true }));
    }
    if ($('batch-history-refresh')) {
      $('batch-history-refresh').addEventListener('click', () => {
        state.historyLoading = false;
        loadBatchHistory({ append: false });
      });
    }
    $('batch-refresh').addEventListener('click', () => refreshBatchList($('batch-picker').value || null));

    // Step Tabs Switching Logic
    function switchTab(tabId) {
      document.querySelectorAll('.wf-tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === tabId);
      });
      document.querySelectorAll('.tab-section').forEach(sec => {
        sec.classList.toggle('active', sec.id === tabId);
      });
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }

    document.querySelectorAll('.wf-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll('.next-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => switchTab(btn.dataset.go));
    });
  }

  async function init() {
    try {
      const ov = await api('/api/ecommerce-scenes/overview');
      state.overview = ov;
      state.engines = ov.sceneAiEngines || [];
      $('blender-pill').textContent = ov.blenderAvailable ? 'Blender 已連線' : 'Blender 未偵測（可用即時 3D 草圖）';
      $('blender-pill').className = `pill ${ov.blenderAvailable ? 'ok' : 'warn'}`;

      [['scene-lighting', ov.lightingPresets || [], true], ['scene-view', ov.cameraViews || [], false], ['ai-style-select', ov.aiStylePresets || [], true]].forEach(([id, entries, strip]) => {
        $(id).replaceChildren(...entries.map(entry => new Option(strip ? stripEmoji(entry.label) : entry.label, entry.id)));
      });
      if ($('sel-ph-model')) $('sel-ph-model').replaceChildren(new Option('預設（程序式高模）', ''), ...(ov.polyhavenModels || []).map(m => new Option(stripEmoji(m.label), m.glbPath)));

      state.cabinet = clone(ov.cabinetPresets[1] || ov.cabinetPresets[0]);
      state.cabinet.name = '收納王妃雙併六格組合櫃';
      state.cabinet.sku = 'SQ-MOD-6GRID';
      state.currentScene = clone(ov.scenes[0]);

      syncCabinetInputsFromState();
      syncSceneInputsFromState();
      renderPropPalette();
      renderCameraPills();
      renderMatrixChecklists();
      renderEngineCards();
      setupFloorplanEvents();
      setup3DViewportEvents();
      bindEvents();

      state.batches = ov.batches || [];
      state.historyItems = [...state.batches];
      state.historyOffset = state.historyItems.length;
      state.historyTotal = state.historyItems.length;
      renderBatchPicker();
      renderBatchHistory();
      const historyPromise = loadBatchHistory({ append: false, silent: true });

      await refreshAiKeyStatus();
      refreshEngineStatus();
      await historyPromise;

      if (state.batches.length) {
        const wanted = rememberedBatch();
        const running = state.batches.find(b => b.state === 'running');
        const pick = (running && running.batchId) || (state.batches.some(b => b.batchId === wanted) ? wanted : state.batches[0].batchId);
        await showBatch(pick);
      }
      await refreshPreviewPlan();
    } catch (e) {
      notify('載入電商場景工坊失敗：' + e.message, true);
    }
  }

  // ---- AI 室內設計師（排景 LLM：地端閘道 / Ollama / LM Studio / Claude）----
  function updateAiProviderVisibility(provider) {
    const isLocal = provider === 'local';
    $('ai-anthropic-box').hidden = isLocal;
    $('ai-local-box').hidden = !isLocal;
  }

  document.querySelectorAll('input[name="ai-provider"]').forEach(r => {
    r.addEventListener('change', () => updateAiProviderVisibility(r.value));
  });

  async function refreshAiKeyStatus() {
    try {
      const s = await api('/api/ecommerce-scenes/ai-settings');
      state.aiSettings = s;
      const provider = s.provider || 'local';
      const rad = [...document.querySelectorAll('input[name="ai-provider"]')].find(input => input.value === provider);
      if (rad) rad.checked = true;
      updateAiProviderVisibility(provider);
      $('ai-local-url').value = s.localBaseUrl || '';
      $('ai-local-model').value = s.localModel || '';

      const chip = $('ai-key-status');
      if (provider === 'local') {
        chip.textContent = `地端模型：${s.localModel || '未指定模型'}`;
        chip.className = `status-chip ${s.localModel ? 'ok' : 'warn'}`;
      } else {
        chip.textContent = s.hasKey ? 'Claude 雲端（金鑰已設定）' : 'Claude 雲端（尚未設定金鑰）';
        chip.className = `status-chip ${s.hasKey ? 'ok' : 'warn'}`;
      }

      state.aiEngine = s.imageEngine || 'fleet_flux3';
      renderEngineCards();
      $('fleet-url').value = s.fleetApiUrl || '';
      $('public-base-url').value = s.publicBaseUrl || '';
      $('fleet-token').placeholder = s.fleetTokenConfigured ? '已設定（留空＝沿用）' : '尚未設定，請貼上 FLEET_SERVICE_TOKEN';
      $('ai-variants').value = String(s.aiVariants || 2);
      $('ai-variation').value = s.aiVariation || 'faithful';
      $('ai-upsample').checked = s.aiUpsample === true;
      if ($('ai-pin-product')) $('ai-pin-product').checked = s.aiPinProduct !== false;
      if ($('blender-engine')) $('blender-engine').value = s.blenderEngine || 'auto';
      updateMatrixFormula();
    } catch (e) {
      $('ai-key-status').textContent = 'AI 設定讀取失敗';
      $('ai-key-status').className = 'status-chip warn';
    }
  }

  let engineSaving = false;
  function renderEngineCards() {
    const box = $('ai-engine-cards');
    if (!box) return;
    box.replaceChildren(...(state.engines || []).map(e => {
      const el = button(`engine-card ${state.aiEngine === e.id ? 'active' : ''}`, null, 'engine', e.id);
      el.disabled = engineSaving;
      const details = node('span'); details.append(node('strong', '', e.label), node('span', '', e.description));
      el.append(node('span', 'radio-dot'), details); return el;
    }));
    box.querySelectorAll('[data-engine]').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (engineSaving) return;
        engineSaving = true;
        state.aiEngine = btn.dataset.engine;
        renderEngineCards();
        updateMatrixFormula();
        try {
          await api('/api/ecommerce-scenes/ai-settings', { method: 'POST', body: JSON.stringify({ imageEngine: state.aiEngine }) });
        } catch (e) {
          notify(e.message, true);
        } finally {
          engineSaving = false;
          renderEngineCards();
        }
      });
    });
  }

  function renderBlenderEngineStatus(b) {
    const el = $('blender-engine-status');
    if (!el) return;
    if (!b) { el.textContent = ''; return; }
    const f = b.fleet || {};
    const cap = f.capability || {};
    let txt;
    if (b.effective === 'fleet') txt = `這批會送 GPU 艦隊光追 · Blender 節點 ${cap.capableNodes ?? '?'} 台${cap.queueDepth ? ` · 排隊 ${cap.queueDepth}` : ''}${b.localAvailable ? '（本機 Blender 備援）' : ''}`;
    else if (b.effective === 'local') txt = `這批會在本機 Blender 光追${f.error ? `（艦隊：${f.error}）` : ''}`;
    else txt = `目前沒有可用的光追引擎：${f.error || '艦隊未就緒'}${b.localAvailable ? '' : '；本機也沒有 Blender'}`;
    el.textContent = txt;
    el.className = `hint blender-engine-status ${b.effective === 'none' ? 'bad' : (b.effective === 'fleet' ? 'ok' : 'warn')}`;
  }

  async function refreshEngineStatus() {
    const box = $('ai-engine-status');
    const text = box.querySelector('.engine-status-text');
    const pill = $('engine-pill');
    box.className = 'engine-status';
    text.textContent = '檢查 GPU 艦隊…';
    try {
      const st = await api('/api/ecommerce-scenes/ai-engine-status');
      state.engineStatus = st;
      const cap = st.capability;
      let cls = 'bad';
      let main = st.error || '地端 AI 無法使用';
      let sub = (st.warnings || []).join('；');
      if (st.ready) {
        cls = 'ok';
        main = `GPU 艦隊就緒 · FLUX 3 可用節點 ${cap.capableNodes ?? '?'} · 排隊 ${cap.queueDepth ?? 0}${cap.runningCount ? ` · 執行中 ${cap.runningCount}` : ''}`;
        sub = `預估每張約 ${cap.estimatedRuntimeSec ?? '?'} 秒（排隊時會更久）· 參考圖位址 ${st.publicBaseUrl}`;
      } else if (st.reachable && cap) {
        cls = 'warn';
        main = '艦隊已連線，但尚未就緒';
        sub = (st.warnings || []).concat(st.error ? [st.error] : []).join('；') || '請檢查設定';
      } else if (!st.tokenConfigured) {
        main = '尚未設定 GPU 艦隊服務金鑰';
        sub = '展開下方「GPU 艦隊連線設定」貼上金鑰；或改用內建合成。';
      }
      box.classList.add(cls);
      text.replaceChildren(document.createTextNode(main));
      if (sub) text.append(node('small', '', sub));
      renderBlenderEngineStatus(st.blender);
      pill.textContent = st.ready ? '地端 AI 就緒' : (st.reachable ? '地端 AI 待設定' : '地端 AI 離線');
      pill.className = `pill ${cls}`;
    } catch (e) {
      box.classList.add('bad');
      text.textContent = `狀態查詢失敗：${e.message}`;
      pill.textContent = '地端 AI 離線';
      pill.className = 'pill bad';
    }
  }

  async function previewAiPrompt(polish) {
    const btn = polish ? $('ai-prompt-polish-btn') : $('ai-prompt-preview-btn');
    if (!state.currentScene || btn.disabled) return;
    const token = sceneToken;
    btn.disabled = true;
    const oldLabel = btn.textContent;
    if (polish) btn.textContent = '地端 LLM 擴寫中…';
    try {
      const res = await api('/api/ecommerce-scenes/ai-prompt', {
        method: 'POST',
        body: JSON.stringify({
          scene: state.currentScene,
          cabinet: state.cabinet,
          themeId: state.cabinet?.themeId,
          aiStyleId: $('ai-style-select').value,
          aiPrompt: $('ai-prompt-input').value,
          view: $('scene-view').value || 'THREE_QUARTER',
          aiVariation: $('ai-variation').value,
          polish: Boolean(polish)
        })
      });
      if (token !== sceneToken) return;
      $('ai-final-prompt').value = res.prompt;
      $('ai-final-prompt-wrap').hidden = false;
      if (polish) {
        $('ai-use-final-prompt').checked = Boolean(res.polished);
        notify(res.polished ? '地端 LLM 已擴寫提示詞，送出時會使用下方版本。' : '地端 LLM 沒有回應，顯示的是內建組出的提示詞。', !res.polished);
      } else {
        notify('這是依目前場景組出的提示詞（每組場景會各自組一版）；修改後勾選即可整批共用。');
      }
    } catch (e) {
      notify(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel;
    }
  }

  $('ai-local-scan')?.addEventListener('click', async () => {
    const btn = $('ai-local-scan');
    btn.disabled = true;
    btn.textContent = '掃描中…';
    try {
      const res = await api('/api/ecommerce-scenes/ai-local-models');
      if (res.ok && res.models?.length) {
        const dl = $('ai-local-model-list');
        if (dl) dl.replaceChildren(...res.models.map(m => new Option('', m)));
        if ($('ai-local-model') && !$('ai-local-model').value) $('ai-local-model').value = res.models[0];
        notify(`找到模型：${res.models.join(', ')}`);
      } else {
        notify(res.error || '未偵測到模型，請確認閘道或 Ollama 已啟動', true);
      }
    } catch (e) {
      notify(`偵測失敗：${e.message}`, true);
    } finally {
      btn.disabled = false;
      btn.textContent = '偵測模型';
    }
  });

  $('ai-key-save').addEventListener('click', async () => {
    const btn = $('ai-key-save');
    if (btn.disabled) return;
    btn.disabled = true;
    const provider = document.querySelector('input[name="ai-provider"]:checked')?.value || 'local';
    const payload = {
      provider,
      anthropicApiKey: $('ai-key-input')?.value || '',
      localBaseUrl: $('ai-local-url')?.value || '',
      localModel: $('ai-local-model')?.value || ''
    };
    try {
      await api('/api/ecommerce-scenes/ai-settings', { method: 'POST', body: JSON.stringify(payload) });
      if ($('ai-key-input')) $('ai-key-input').value = '';
      notify('已儲存 AI 排景設定。');
      refreshAiKeyStatus();
    } catch (e) {
      notify(e.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $('ai-layout-btn').addEventListener('click', async () => {
    const btn = $('ai-layout-btn');
    const resultBox = $('ai-result');
    const prompt = $('ai-prompt').value.trim();
    if (!prompt) { notify('請先輸入想要的空間風格。', true); return; }
    if (btn.disabled) return;
    const token = sceneToken;
    btn.disabled = true;
    const oldLabel = btn.textContent;
    btn.textContent = 'AI 設計中…（地端 27B 約 1～3 分鐘；改 qwen3:8b 約 30 秒）';
    try {
      const scene = await api('/api/ecommerce-scenes/ai-layout', { method: 'POST', body: JSON.stringify({ prompt, cabinet: state.cabinet }) });
      if (token !== sceneToken) return;
      ++sceneToken;
      state.currentScene = scene;
      state.selectedTarget = { kind: 'cabinet', index: -1 };
      syncSceneInputsFromState();
      refreshPreviewPlan();
      const lines = [`${scene.name}：AI 擺了 ${scene.props.length} 件家具。${scene.aiRationale || ''}`];
      if (scene.aiDropped && scene.aiDropped.length) lines.push(`（已略過：${scene.aiDropped.join('、')}）`);
      lines.push('可在 2D 平面圖拖拉微調，滿意後按「儲存場景」。');
      resultBox.textContent = lines.join(' ');
      resultBox.hidden = false;
      notify('AI 已完成場景設計，預覽已更新。');
    } catch (e) {
      notify(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel;
    }
  });

  init();
})();


// ---- Image lightbox: click any generated image to enlarge it in-page (no download) ----
(function initImageLightbox() {

  const box = document.createElement('div');
  box.id = 'img-lightbox';
  box.innerHTML = '<img alt=""><div class="lb-hint">點圖放大／縮小 · 點背景或按 Esc 關閉</div>';
  document.body.appendChild(box);
  const big = box.querySelector('img');

  const close = () => { box.classList.remove('open', 'full'); big.removeAttribute('src'); };
  box.addEventListener('click', (e) => {
    if (e.target === big) { box.classList.toggle('full'); } else { close(); }
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });

  document.addEventListener('click', (e) => {
    const img = e.target.closest && e.target.closest('.gallery-card img.card-hero, .gallery-card > img, img.photoreal-hero-img');
    if (!img || !img.src) return;
    e.preventDefault();
    big.src = img.currentSrc || img.src;
    box.classList.remove('full');
    box.classList.add('open');
  });
})();
