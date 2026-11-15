/* models.js — hardware, installed models, Hugging Face, backends. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  function backendChip(state) {
    const chip = LMR.byId('backendChip');
    if (!chip) return;
    const status = state.status || 'unloaded';
    const label = chip.querySelector('.chip-label');
    chip.classList.remove('live', 'loading', 'error');
    if (status === 'loaded') {
      chip.classList.add('live');
      if (label) label.textContent = state.model_name || 'Model loaded';
      chip.title = (state.model_name || 'Model') + ' · ' + (state.backend || 'CPU') + ' · port ' + (state.port || '—');
    } else if (status === 'loading' || status === 'stopping') {
      chip.classList.add('loading');
      if (label) label.textContent = (status === 'stopping' ? 'Stopping…' : 'Loading…') + ' ' + Math.round(state.progress || 0) + '%';
      chip.title = state.message || '';
    } else if (status === 'error') {
      chip.classList.add('error');
      if (label) label.textContent = 'Load failed';
      chip.title = state.error || 'Backend error';
    } else {
      if (label) label.textContent = 'No model';
      chip.title = 'No model is loaded';
    }
  }
  LMR.updateBackendChip = backendChip;

  function hwChip(hw) {
    const chip = LMR.byId('hwChip');
    if (!chip) return;
    const label = chip.querySelector('.chip-label');
    if (!label) return;
    if (hw.gpus && hw.gpus.length) {
      label.textContent = hw.vram_free_gb.toFixed(1) + 'G VRAM · ' + hw.ram_available_gb.toFixed(0) + 'G RAM';
    } else {
      label.textContent = hw.ram_available_gb.toFixed(0) + 'G RAM · CPU';
    }
    chip.title = 'Click for hardware details';
  }

  function hwStrip(hw) {
    const root = LMR.byId('hwStrip');
    if (!root) return;
    const gpuName = hw.gpus && hw.gpus.length
      ? hw.gpus.map((g) => g.name).join(', ')
      : 'No dedicated GPU detected';
    const gpuSub = hw.gpus && hw.gpus.length
      ? hw.vram_free_gb.toFixed(1) + ' GB free of ' + hw.vram_total_gb.toFixed(1) + ' GB'
      : 'CPU inference will be used';
    root.innerHTML =
      '<div class="stat-card"><div class="stat-ico">' + LMR.icon('cpu') + '</div><div><div class="stat-label">Processor</div>' +
        '<div class="stat-value">' + LMR.esc(hw.cpu || 'Unknown CPU') + '</div>' +
        '<div class="stat-sub">' + hw.cpu_physical_cores + ' cores · ' + hw.cpu_logical_cores + ' threads</div></div></div>' +
      '<div class="stat-card"><div class="stat-ico">' + LMR.icon('zap') + '</div><div><div class="stat-label">Memory</div>' +
        '<div class="stat-value">' + hw.ram_available_gb.toFixed(1) + ' GB free</div>' +
        '<div class="stat-sub">' + hw.ram_total_gb.toFixed(1) + ' GB total RAM</div></div></div>' +
      '<div class="stat-card"><div class="stat-ico">' + LMR.icon('gpu') + '</div><div><div class="stat-label">Graphics</div>' +
        '<div class="stat-value">' + LMR.esc(gpuSub) + '</div>' +
        '<div class="stat-sub">' + LMR.esc(gpuName) + '</div></div></div>' +
      '<div class="stat-card"><div class="stat-ico">' + LMR.icon('folder') + '</div><div><div class="stat-label">Storage</div>' +
        '<div class="stat-value">' + hw.disk_free_gb.toFixed(1) + ' GB free</div>' +
        '<div class="stat-sub">for models and quantization</div></div></div>';
  }

  function backends() {
    return (S.system && S.system.backends) || [];
  }

  function hasGpuBackend() {
    return backends().some((b) => b.variant !== 'cpu');
  }

  function renderAlerts() {
    const root = LMR.byId('modelAlerts');
    if (!root) return;
    const parts = [];
    if (!backends().length) {
      parts.push(
        '<div class="notice">' + LMR.icon('warning') +
          '<div><b>No llama.cpp backend installed yet.</b> Install the Vulkan build for GPU acceleration (recommended), or the CPU build to run on this machine. ' +
          '<div class="form-actions"><button class="btn tiny primary" data-install-backend="vulkan">Install Vulkan</button>' +
          '<button class="btn tiny" data-install-backend="cpu">Install CPU</button></div></div></div>'
      );
    } else if (!hasGpuBackend()) {
      parts.push(
        '<div class="notice">' + LMR.icon('info') +
          '<span>Only the CPU backend is installed. Models will run on the CPU. Install Vulkan/CUDA for GPU acceleration.</span></div>'
      );
    }
    const settings = S.settings || {};
    if (settings.gpu_only && hasGpuBackend() === false && backends().length) {
      parts.push(
        '<div class="notice error">' + LMR.icon('warning') +
          '<span><b>GPU-only mode is on</b> but no GPU backend is installed, so loads will be blocked. Install Vulkan/CUDA or turn off GPU-only mode in Settings.</span></div>'
      );
    }
    if (settings.gpu_only && hasGpuBackend() && (S.system?.hardware?.vram_total_gb || 0) < 2) {
      parts.push(
        '<div class="notice">' + LMR.icon('info') +
          '<span>GPU-only mode is on. With ' + (S.system.hardware.vram_total_gb || 0).toFixed(1) + ' GB VRAM only tiny models or 2–3-bit quants will fit entirely in VRAM.</span></div>'
      );
    }
    root.innerHTML = parts.join('');
    root.querySelectorAll('[data-install-backend]').forEach((btn) => {
      btn.addEventListener('click', () => installBackend(btn.dataset.installBackend));
    });
  }

  function modelBadges(model) {
    const badges = [];
    if (model.loaded) badges.push('<span class="badge green">loaded</span>');
    if (model.format === 'gguf') {
      badges.push('<span class="badge quant">' + LMR.esc(model.quant || 'GGUF') + '</span>');
    } else {
      badges.push('<span class="badge raw">raw HF repo</span>');
    }
    if (model.source === 'huggingface') badges.push('<span class="badge">Hugging Face</span>');
    if (model.status === 'downloading') badges.push('<span class="badge">downloading</span>');
    if (!model.exists) badges.push('<span class="badge red">missing files</span>');
    return badges.join('');
  }

  function modelRow(model) {
    const canChat = model.format === 'gguf' && model.exists;
    const actions = [];
    if (canChat) {
      actions.push('<button class="btn tiny primary" data-model-action="chat" data-id="' + LMR.attr(model.id) + '">' + LMR.icon('chat') + 'Chat</button>');
      if (model.loaded) {
        actions.push('<button class="btn tiny" data-model-action="unload" data-id="' + LMR.attr(model.id) + '">Unload</button>');
      } else {
        actions.push('<button class="btn tiny" data-model-action="load" data-id="' + LMR.attr(model.id) + '">' + LMR.icon('play') + 'Load</button>');
      }
    } else if (model.format === 'repo') {
      actions.push('<button class="btn tiny primary" data-model-action="quantize" data-id="' + LMR.attr(model.id) + '">' + LMR.icon('quant') + 'Quantize</button>');
    }
    actions.push('<button class="icon-btn" title="Export ZIP" data-model-action="export" data-id="' + LMR.attr(model.id) + '">' + LMR.icon('upload') + '</button>');
    actions.push('<button class="icon-btn danger" title="Remove" data-model-action="delete" data-id="' + LMR.attr(model.id) + '">' + LMR.icon('trash') + '</button>');
    return '<div class="model-row' + (model.loaded ? ' loaded' : '') + '">' +
      '<div class="model-ico">' + LMR.icon(model.format === 'gguf' ? 'models' : 'folder') + '</div>' +
      '<div class="model-main">' +
        '<div class="model-name">' + (model.loaded ? '<span class="loaded-dot"></span>' : '') + LMR.esc(model.name) + '</div>' +
        '<div class="model-sub">' +
          '<span>' + LMR.fmtBytes(model.size_bytes) + '</span>' +
          (model.params_human && model.params_human !== '—' ? '<span>' + LMR.esc(model.params_human) + ' params</span>' : '') +
          (model.context_length ? '<span>' + LMR.fmtNum(model.context_length) + ' ctx</span>' : '') +
          '<span title="' + LMR.attr(model.path) + '">' + LMR.esc(model.path.length > 58 ? '…' + model.path.slice(-56) : model.path) + '</span>' +
        '</div>' +
        '<div class="model-badges">' + modelBadges(model) + '</div>' +
      '</div>' +
      '<div class="model-actions">' + actions.join('') + '</div>' +
    '</div>';
  }

  function renderModels() {
    const root = LMR.byId('installedModels');
    const sub = LMR.byId('installedSub');
    if (!root) return;
    const filter = S.modelFilter || 'all';
    const models = S.models.filter((m) => {
      if (filter === 'all') return true;
      if (filter === 'gguf') return m.format === 'gguf';
      if (filter === 'repo') return m.format === 'repo';
      return true;
    });
    if (sub) {
      const total = S.models.reduce((sum, m) => sum + Number(m.size_bytes || 0), 0);
      sub.textContent = S.models.length
        ? S.models.length + ' model' + (S.models.length === 1 ? '' : 's') + ' · ' + LMR.fmtBytes(total) + ' on disk'
        : 'No models yet. Download from Hugging Face or import a GGUF file.';
    }
    if (!models.length) {
      root.innerHTML = LMR.emptyState('models', filter === 'all' ? 'No models yet' : 'Nothing matches this filter',
        filter === 'all' ? 'Search Hugging Face below, or import an existing GGUF file.' : 'Try the All filter.');
      return;
    }
    root.innerHTML = models.map(modelRow).join('');
    const side = LMR.byId('sideModels');
    if (side) side.textContent = String(S.models.filter((m) => m.format === 'gguf').length);
  }

  async function refreshSystem() {
    try {
      const system = await LMR.get('/api/system');
      S.system = system;
      if (system.hardware) {
        hwChip(system.hardware);
        hwStrip(system.hardware);
      }
      backendChip(system.backend || {});
      renderAlerts();
      const toggle = LMR.byId('autostartToggle');
      if (toggle && system.desktop_shortcut !== undefined) {
        // The autostart state is exposed through settings once loaded.
        if (S.settings) toggle.checked = !!S.settings.autostart_installed;
      }
      return system;
    } catch (error) {
      console.warn('System refresh failed', error);
      return null;
    }
  }

  async function refresh() {
    const result = await refreshSystem();
    try {
      const data = await LMR.get('/api/models');
      S.models = data.models || [];
    } catch (error) {
      S.models = [];
      LMR.toast(LMR.friendlyError(error), 'error');
    }
    renderModels();
    renderAlerts();
    if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
    if (LMR.quantize?.refresh) LMR.quantize.refresh();
    return result;
  }

  // -------------------------------------------------------------- load modal
  let loadWatch = null;

  function verdictHtml(verdict) {
    if (!verdict) return '';
    const level = ['excellent', 'ok', 'slow', 'blocked', 'unknown'].includes(verdict.level) ? verdict.level : 'ok';
    const iconName = level === 'excellent' ? 'check' : level === 'blocked' ? 'warning' : level === 'slow' ? 'warning' : 'info';
    const items = []
      .concat(verdict.reasons || [])
      .concat(verdict.suggestions || [])
      .slice(0, 8);
    return '<div class="verdict ' + level + '">' +
      '<div class="verdict-top">' + LMR.icon(iconName) + LMR.esc(verdict.headline || 'Hardware check') + '</div>' +
      '<div class="verdict-grid">' +
        '<div class="verdict-stat"><div class="vs-label">Model weights</div><div class="vs-value">' + (verdict.weights_gb || 0) + ' GB</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">Memory needed</div><div class="vs-value">' + (verdict.required_gb || 0) + ' GB</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">Est. speed</div><div class="vs-value">' + LMR.esc(verdict.speed || '—') + '</div></div>' +
      '</div>' +
      (items.length ? '<ul>' + items.map((item) => '<li>' + LMR.esc(item) + '</li>').join('') + '</ul>' : '') +
      (verdict.memory_note ? '<p class="field-note" style="margin:8px 0 0">' + LMR.esc(verdict.memory_note) + '</p>' : '') +
    '</div>';
  }
  LMR.verdictHtml = verdictHtml;

  async function checkAndRender(modelId, body, contextInput, gpuInput, verdictBox, loadBtn) {
    verdictBox.innerHTML = '<div class="search-loading"><span class="spinner"></span>Checking hardware compatibility…</div>';
    const params = new URLSearchParams();
    params.set('context', String(contextInput.value || 4096));
    params.set('gpu_only', gpuInput.checked ? 'true' : 'false');
    try {
      const data = await LMR.get('/api/models/' + encodeURIComponent(modelId) + '/check?' + params.toString());
      verdictBox.innerHTML = verdictHtml(data.verdict);
      if (loadBtn) loadBtn.disabled = !data.verdict.can_load;
      return data.verdict;
    } catch (error) {
      verdictBox.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
      if (loadBtn) loadBtn.disabled = true;
      return null;
    }
  }

  function openLoadModal(modelId) {
    const model = S.models.find((m) => m.id === modelId);
    if (!model) return;
    const settings = S.settings || {};
    const handle = LMR.openModal({
      title: 'Load ' + model.name,
      subtitle: 'The model stays in memory until you unload it.',
      body:
        '<div id="loadVerdict"></div>' +
        '<div class="form-grid two">' +
          '<label class="field"><span>Context length</span><input id="loadContext" type="number" min="512" max="131072" step="512" value="' + Number(settings.context_size || 4096) + '"></label>' +
          '<label class="field"><span>GPU-only mode <small>weights stay in VRAM</small></span>' +
            '<label class="switch-row"><input type="checkbox" id="loadGpuOnly" ' + ((settings.gpu_only ?? true) ? 'checked' : '') + '><span>Require GPU, no CPU offload</span></label>' +
          '</label>' +
        '</div>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Context length increases KV-cache memory. Start at 4096 on 8 GB machines.</span></div>' +
        '<div id="loadProgress" class="job-watch hidden">' +
          '<div class="jw-msg" id="loadProgressText">Loading…</div>' + LMR.progressHtml(0) +
        '</div>',
      footer:
        '<button class="btn" data-act="cancel">Cancel</button>' +
        '<button class="btn primary" data-act="load" disabled>' + LMR.icon('play') + 'Load model</button>',
      size: '',
    });
    const verdictBox = handle.body.querySelector('#loadVerdict');
    const contextInput = handle.body.querySelector('#loadContext');
    const gpuInput = handle.body.querySelector('#loadGpuOnly');
    const loadBtn = handle.foot.querySelector('[data-act="load"]');
    const progressBox = handle.body.querySelector('#loadProgress');
    const progressText = handle.body.querySelector('#loadProgressText');
    const progressBar = progressBox.querySelector('.bar-fill');
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());

    let lastVerdict = null;
    const runCheck = async () => {
      lastVerdict = await checkAndRender(modelId, null, contextInput, gpuInput, verdictBox, loadBtn);
    };
    runCheck();
    contextInput.addEventListener('change', runCheck);
    gpuInput.addEventListener('change', runCheck);

    loadBtn.addEventListener('click', async () => {
      loadBtn.disabled = true;
      loadBtn.innerHTML = '<span class="spinner"></span>Loading…';
      progressBox.classList.remove('hidden');
      progressText.textContent = 'Starting llama-server…';
      progressBar.style.width = '3%';
      loadWatch = {
        text: progressText,
        bar: progressBar,
        modelId,
        onDone() {
          handle.close();
          refresh();
          if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
        },
      };
      try {
        await LMR.post('/api/models/' + encodeURIComponent(modelId) + '/load', {
          context: Number(contextInput.value || 4096),
          gpu_only: gpuInput.checked,
        });
        loadWatch = null;
        handle.close();
        LMR.toast(model.name + ' loaded', 'success');
        await refreshSystem();
        await refresh();
        if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
      } catch (error) {
        loadWatch = null;
        progressBox.classList.add('hidden');
        loadBtn.disabled = false;
        loadBtn.innerHTML = LMR.icon('play') + 'Load model';
        verdictBox.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>' + (lastVerdict ? verdictHtml(lastVerdict) : '');
      }
    });
  }

  // -------------------------------------------------------------- HF browser
  function hfCard(model) {
    const tags = (model.tags || []).slice(0, 4);
    return '<button class="hf-card" data-hf-id="' + LMR.attr(model.id) + '">' +
      '<div class="hf-top"><span class="hf-id">' + LMR.esc(model.id) + '</span>' +
        (model.gguf ? '<span class="badge quant">GGUF</span>' : '') +
        (model.gated ? '<span class="badge red">gated</span>' : '') + '</div>' +
      '<div class="hf-meta"><span>' + LMR.icon('download') + ' ' + LMR.fmtNum(model.downloads) + '</span>' +
        '<span>' + LMR.icon('spark') + ' ' + LMR.fmtNum(model.likes) + '</span>' +
        (model.pipeline_tag ? '<span>' + LMR.esc(model.pipeline_tag) + '</span>' : '') + '</div>' +
      (tags.length ? '<div class="hf-tags">' + tags.map((tag) => '<span class="tag">' + LMR.esc(tag) + '</span>').join('') + '</div>' : '') +
    '</button>';
  }

  async function hfSearch() {
    const query = (LMR.byId('hfQuery')?.value || '').trim();
    const ggufOnly = !!LMR.byId('hfGgufOnly')?.checked;
    S.hfQuery = query;
    S.hfGgufOnly = ggufOnly;
    const root = LMR.byId('hfResults');
    if (!root) return;
    if (!query) {
      root.innerHTML = '<div class="hf-empty">Type a model name to search Hugging Face.</div>';
      return;
    }
    root.innerHTML = '<div class="search-loading"><span class="spinner"></span>Searching Hugging Face for “' + LMR.esc(query) + '”…</div>';
    const params = new URLSearchParams({ q: query, limit: '30', gguf_only: ggufOnly ? 'true' : 'false' });
    try {
      const data = await LMR.get('/api/hf/search?' + params.toString());
      if (!data.ok) throw new Error(data.error || 'Search failed');
      if (!data.models.length) {
        root.innerHTML = '<div class="hf-empty">No repositories found. Try a different name or turn off “GGUF only”.</div>';
        return;
      }
      root.innerHTML = data.models.map(hfCard).join('');
      root.querySelectorAll('[data-hf-id]').forEach((card) => {
        card.addEventListener('click', () => openHfRepo(card.dataset.hfId));
      });
    } catch (error) {
      root.innerHTML = '<div class="notice error" style="grid-column:1/-1">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
    }
  }

  async function resolveUrl() {
    const input = LMR.byId('hfUrl');
    const raw = (input?.value || '').trim();
    if (!raw) return;
    try {
      const data = await LMR.post('/api/hf/resolve', { url: raw });
      if (!data.repo_id) throw new Error('Could not parse a repository id');
      openHfRepo(data.repo_id, data.filename || '');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  let hfState = { info: null, filename: '', verdict: null, quant: 'Q3_K_M' };

  async function openHfRepo(repoId, filename) {
    hfState = { info: null, filename: filename || '', verdict: null, quant: 'Q3_K_M' };
    const handle = LMR.openModal({
      title: repoId,
      subtitle: 'Hugging Face repository',
      size: 'wide',
      body: '<div id="hfModalBody"><div class="search-loading"><span class="spinner"></span>Reading repository metadata…</div></div>',
      footer:
        '<button class="btn" data-act="close">Close</button>' +
        '<button class="btn" data-act="recheck" disabled>' + LMR.icon('refresh') + 'Re-check</button>' +
        '<button class="btn primary" data-act="download" disabled>' + LMR.icon('download') + 'Download</button>',
    });
    const body = handle.body.querySelector('#hfModalBody');
    const downloadBtn = handle.foot.querySelector('[data-act="download"]');
    const recheckBtn = handle.foot.querySelector('[data-act="recheck"]');
    handle.foot.querySelector('[data-act="close"]').addEventListener('click', () => handle.close());

    const renderInfo = function () {
      const info = hfState.info;
      if (!info) return;
      const isGguf = info.format === 'gguf';
      const files = (info.gguf_files || []).filter((f) => f.size > 0).slice(0, 80);
      if (!hfState.filename && isGguf && info.recommended_file) hfState.filename = info.recommended_file;
      const fileList = isGguf
        ? '<label class="field"><span>GGUF file <small>pick a quantization</small></span><div class="file-list">' +
            files.map((file) => {
              const active = file.name === hfState.filename;
              return '<div class="file-row' + (active ? ' active' : '') + '" data-file="' + LMR.attr(file.name) + '">' +
                '<span class="badge quant">' + LMR.esc(file.quant || 'GGUF') + '</span>' +
                '<span class="fname" title="' + LMR.attr(file.name) + '">' + LMR.esc(file.name) + '</span>' +
                '<span class="fsize">' + LMR.fmtBytes(file.size) + '</span></div>';
            }).join('') +
          '</div></label>'
        : '<div class="notice info">' + LMR.icon('info') +
            '<span>This repository contains raw safetensors weights. It will be downloaded, then you can convert + quantize it to any GGUF bit width. The estimate below is for <b>' + LMR.esc(hfState.quant) + '</b> after quantization.</span></div>' +
          (isGguf ? '' : '<label class="field"><span>Target quantization <small>for the hardware estimate</small></span><select id="hfQuant">' +
            LMR.QUANTS_FALLBACK.map((q) => '<option value="' + q.id + '"' + (q.id === hfState.quant ? ' selected' : '') + '>' + q.id + ' · ' + LMR.esc(q.label) + '</option>').join('') +
          '</select></label>');
      body.innerHTML =
        '<div class="hf-modal-head">' +
          '<div class="hf-tags">' +
            '<span class="badge ' + (isGguf ? 'quant' : 'raw') + '">' + (isGguf ? 'GGUF' : 'raw HF repo') + '</span>' +
            (info.gated ? '<span class="badge red">gated</span>' : '') +
            (info.params ? '<span class="badge">' + LMR.esc(paramsHuman(info.params)) + ' params</span>' : '') +
            (info.pipeline_tag ? '<span class="badge">' + LMR.esc(info.pipeline_tag) + '</span>' : '') +
            (info.last_modified ? '<span class="badge">' + LMR.esc(info.last_modified.slice(0, 10)) + '</span>' : '') +
          '</div>' +
        '</div>' +
        '<div class="model-sub" style="margin:8px 0 14px">' +
          '<span>' + LMR.icon('download') + ' ' + LMR.fmtNum(info.downloads) + ' downloads</span>' +
          '<span>' + LMR.icon('spark') + ' ' + LMR.fmtNum(info.likes) + ' likes</span>' +
          (info.weight_bytes ? '<span>' + LMR.fmtBytes(info.weight_bytes) + ' raw weights</span>' : '') +
        '</div>' +
        fileList +
        '<div id="hfVerdict"></div>' +
        (info.gated ? '<div class="notice small">' + LMR.icon('key') + '<span>This repository is gated. Add your Hugging Face token in Settings before downloading.</span></div>' : '');
      body.querySelectorAll('[data-file]').forEach((row) => {
        row.addEventListener('click', () => {
          hfState.filename = row.dataset.file;
          renderInfo();
          runCheck();
        });
      });
      const quantSelect = body.querySelector('#hfQuant');
      if (quantSelect) {
        quantSelect.addEventListener('change', () => {
          hfState.quant = quantSelect.value;
          runCheck();
        });
      }
    };

    const runCheck = async function () {
      const box = body.querySelector('#hfVerdict');
      if (!box) return;
      box.innerHTML = '<div class="search-loading"><span class="spinner"></span>Checking compatibility with this PC…</div>';
      const params = new URLSearchParams();
      params.set('id', repoId);
      if (hfState.filename) params.set('filename', hfState.filename);
      params.set('quant', hfState.quant);
      try {
        const data = await LMR.get('/api/hf/check?' + params.toString());
        hfState.verdict = data.verdict;
        box.innerHTML = verdictHtml(data.verdict);
        downloadBtn.disabled = !data.verdict.can_download;
        recheckBtn.disabled = false;
        updateDownloadLabel();
      } catch (error) {
        hfState.verdict = null;
        box.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
        downloadBtn.disabled = true;
      }
    };

    const updateDownloadLabel = function () {
      if (!hfState.info) return;
      downloadBtn.innerHTML = LMR.icon('download') + (hfState.info.format === 'gguf' ? 'Download GGUF' : 'Download for quantization');
    };

    try {
      const data = await LMR.get('/api/hf/model?id=' + encodeURIComponent(repoId));
      hfState.info = data.info;
      renderInfo();
      recheckBtn.disabled = false;
      await runCheck();
    } catch (error) {
      body.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
      return;
    }

    recheckBtn.addEventListener('click', runCheck);
    downloadBtn.addEventListener('click', async () => {
      downloadBtn.disabled = true;
      downloadBtn.innerHTML = '<span class="spinner"></span>Starting…';
      try {
        const payload = {
          repo_id: repoId,
          filename: hfState.filename || null,
          quant: hfState.quant,
          mode: hfState.info.format === 'gguf' ? 'gguf' : 'convert',
        };
        const result = await LMR.post('/api/hf/download', payload);
        handle.close();
        LMR.toast('Download started in the background', 'success');
        if (LMR.jobs?.watchJob) LMR.jobs.watchJob(result.job);
        if (LMR.jobs?.refresh) LMR.jobs.refresh();
      } catch (error) {
        const payload = error && error.payload;
        downloadBtn.disabled = false;
        updateDownloadLabel();
        if (payload && payload.verdict) {
          body.querySelector('#hfVerdict').innerHTML = verdictHtml(payload.verdict);
        }
        const box = body.querySelector('#hfVerdict');
        if (box) {
          box.insertAdjacentHTML('beforeend',
            '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>' +
            (S.settings && S.settings.allow_unsafe_download
              ? '<button class="btn tiny danger" id="hfForce">Download anyway</button>'
              : ''));
          const force = box.querySelector('#hfForce');
          if (force) {
            force.addEventListener('click', () => {
              force.disabled = true;
              LMR.post('/api/hf/download', {
                repo_id: repoId, filename: hfState.filename || null, quant: hfState.quant,
                mode: hfState.info.format === 'gguf' ? 'gguf' : 'convert', force: true,
              }).then((res) => {
                handle.close();
                LMR.toast('Download started (compatibility override)', 'warn');
                if (LMR.jobs?.watchJob) LMR.jobs.watchJob(res.job);
              }).catch((err) => LMR.toast(LMR.friendlyError(err), 'error'));
            });
          }
        }
      }
    });
  }
  LMR.openHfRepo = openHfRepo;

  function paramsHuman(params) {
    const n = Number(params || 0);
    if (n >= 1e12) return (n / 1e12).toFixed(1) + 'T';
    if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B';
    return (n / 1e6).toFixed(0) + 'M';
  }

  // --------------------------------------------------------------- operations
  async function unloadModel(id) {
    try {
      await LMR.post('/api/models/' + encodeURIComponent(id) + '/unload');
      LMR.toast('Model unloaded', 'success');
      await refreshSystem();
      await refresh();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function exportModel(id) {
    const model = S.models.find((m) => m.id === id);
    LMR.toast('Packing model…', 'info');
    try {
      const result = await LMR.post('/api/models/' + encodeURIComponent(id) + '/export');
      const path = result.path || result.zip || result.file || '';
      LMR.toast('Exported ' + (model ? model.name : 'model') + (path ? ' → ' + path : ''), 'success', 9000);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  function deleteModel(id) {
    const model = S.models.find((m) => m.id === id);
    if (!model) return;
    const handle = LMR.openModal({
      title: 'Remove ' + model.name,
      body: '<p class="modal-text">Remove this model from the LM Runner library?</p>' +
        '<label class="switch-row"><input type="checkbox" id="deleteFiles" ' + (model.exists ? '' : 'checked disabled') + '><span>Also delete the files from disk (' + LMR.fmtBytes(model.size_bytes) + ')</span></label>' +
        '<div class="notice error">' + LMR.icon('warning') + '<span>Deleting files cannot be undone.</span></div>',
      footer: '<button class="btn" data-act="cancel">Cancel</button><button class="btn danger" data-act="ok">' + LMR.icon('trash') + 'Remove model</button>',
    });
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    handle.foot.querySelector('[data-act="ok"]').addEventListener('click', async () => {
      const deleteFiles = !!handle.body.querySelector('#deleteFiles')?.checked;
      try {
        await LMR.del('/api/models/' + encodeURIComponent(id) + '?delete_files=' + (deleteFiles ? 'true' : 'false'));
        handle.close();
        LMR.toast('Model removed', 'success');
        await refresh();
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }

  function importDialog() {
    const handle = LMR.openModal({
      title: 'Import a model',
      subtitle: 'Upload a GGUF, point to a local file, or register a raw Hugging Face repository folder.',
      body:
        '<div class="segmented" id="importModeTabs" style="margin-bottom:12px">' +
          '<button type="button" class="active" data-import-mode="upload">Upload a file</button>' +
          '<button type="button" data-import-mode="path">Local path</button>' +
        '</div>' +
        '<div id="importUploadPane">' +
          '<div class="dropzone" id="importDrop">' +
            '<svg><use href="#i-upload"/></svg>' +
            '<b>Drop a .gguf file here</b>' +
            '<span>or choose it from your computer · up to 64 GB</span>' +
            '<button class="btn tiny" type="button" id="importBrowse">Choose file</button>' +
            '<input type="file" id="importFile" accept=".gguf" class="hidden">' +
          '</div>' +
          '<div class="inline-status" id="importFileStatus"></div>' +
        '</div>' +
        '<div id="importPathPane" class="hidden">' +
          '<label class="field"><span>Local path</span><input id="importPath" placeholder="C:\\Users\\you\\Downloads\\model.gguf"></label>' +
        '</div>' +
        '<label class="field"><span>Display name <small>optional</small></span><input id="importName" placeholder="auto"></label>' +
        '<label class="switch-row" id="importCopyRow"><input type="checkbox" id="importCopy" checked><span>Copy files into the LM Runner models folder</span></label>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Files uploaded here are copied into your models folder. Quantized GGUF files can also be re-quantized; LM Runner shows a quality warning first.</span></div>',
      footer: '<button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="ok">' + LMR.icon('upload') + 'Import</button>',
    });
    const body = handle.body;
    const okBtn = handle.foot.querySelector('[data-act="ok"]');
    const uploadPane = body.querySelector('#importUploadPane');
    const pathPane = body.querySelector('#importPathPane');
    const copyRow = body.querySelector('#importCopyRow');
    const fileInput = body.querySelector('#importFile');
    const drop = body.querySelector('#importDrop');
    const fileStatus = body.querySelector('#importFileStatus');
    let mode = 'upload';
    let file = null;

    function setMode(next) {
      mode = next === 'path' ? 'path' : 'upload';
      LMR.els('[data-import-mode]', body).forEach((btn) => btn.classList.toggle('active', btn.dataset.importMode === mode));
      uploadPane.classList.toggle('hidden', mode !== 'upload');
      pathPane.classList.toggle('hidden', mode !== 'path');
      copyRow.classList.toggle('hidden', mode === 'upload');
      if (mode === 'path') body.querySelector('#importPath')?.focus();
    }
    function setFile(next) {
      file = next || null;
      if (!file) {
        fileStatus.textContent = '';
        fileStatus.className = 'inline-status';
        return;
      }
      fileStatus.className = 'inline-status ok';
      fileStatus.textContent = file.name + ' · ' + LMR.fmtBytes(file.size);
    }

    LMR.els('[data-import-mode]', body).forEach((btn) => btn.addEventListener('click', () => setMode(btn.dataset.importMode)));
    body.querySelector('#importBrowse')?.addEventListener('click', () => fileInput.click());
    drop?.addEventListener('click', (event) => {
      if (event.target.closest('button')) return;
      fileInput.click();
    });
    fileInput?.addEventListener('change', () => setFile((fileInput.files || [])[0]));
    ['dragenter', 'dragover'].forEach((type) => drop?.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.add('over');
    }));
    ['dragleave', 'drop'].forEach((type) => drop?.addEventListener(type, (event) => {
      event.preventDefault();
      if (type === 'dragleave' && drop.contains(event.relatedTarget)) return;
      drop.classList.remove('over');
    }));
    drop?.addEventListener('drop', (event) => {
      const dropped = (event.dataTransfer && event.dataTransfer.files || [])[0];
      if (!dropped) return;
      if (!/\.gguf$/i.test(dropped.name)) {
        LMR.toast('Drop a .gguf file. Raw HF repository folders must use the Local path tab.', 'warn', 7000);
        return;
      }
      setFile(dropped);
    });

    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    okBtn.addEventListener('click', async () => {
      const name = body.querySelector('#importName')?.value.trim() || '';
      if (mode === 'upload') {
        if (!file) {
          LMR.toast('Choose or drop a .gguf file first', 'warn');
          fileInput.click();
          return;
        }
        okBtn.disabled = true;
        okBtn.dataset.label = okBtn.innerHTML;
        okBtn.innerHTML = '<span class="spinner"></span>Uploading…';
        try {
          const params = new URLSearchParams({ copy: 'true' });
          if (name) params.set('name', name);
          const form = new FormData();
          form.append('file', file, file.name);
          const data = await LMR.api('/api/models/upload?' + params.toString(), { method: 'POST', body: form });
          handle.close();
          LMR.toast('Upload finished · import started', 'success');
          if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
          if (LMR.jobs?.refresh) LMR.jobs.refresh();
        } catch (error) {
          LMR.toast(LMR.friendlyError(error), 'error', 9000);
          okBtn.disabled = false;
          okBtn.innerHTML = okBtn.dataset.label || (LMR.icon('upload') + 'Import');
        }
        return;
      }
      const path = body.querySelector('#importPath')?.value.trim();
      if (!path) {
        body.querySelector('#importPath')?.focus();
        return;
      }
      try {
        const data = await LMR.post('/api/models/import', {
          path,
          copy: !!body.querySelector('#importCopy')?.checked,
          name: name || null,
        });
        handle.close();
        LMR.toast('Import started', 'success');
        if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
        if (LMR.jobs?.refresh) LMR.jobs.refresh();
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }

  async function scanModels() {
    try {
      const data = await LMR.post('/api/models/scan');
      LMR.toast('Scanned models folder · ' + data.registered + ' registered', 'success');
      await refresh();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function installBackend(variant) {
    try {
      const data = await LMR.post('/api/backend/install', { variant });
      LMR.toast(variant.toUpperCase() + ' backend installation started', 'success');
      if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
      if (LMR.jobs?.refresh) LMR.jobs.refresh();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }
  LMR.installBackend = installBackend;

  // ---------------------------------------------------------- status dialogs
  async function showBackendStatus() {
    const handle = LMR.openModal({
      title: 'llama.cpp backends',
      subtitle: 'One llama-server process runs per loaded model.',
      size: 'wide',
      body: '<div id="backendStatusBody"><div class="search-loading"><span class="spinner"></span>Reading backend state…</div></div>',
      footer:
        '<button class="btn" data-act="cpu">Install CPU</button>' +
        '<button class="btn" data-act="vulkan">Install Vulkan</button>' +
        '<button class="btn" data-act="cuda">Install CUDA</button>' +
        '<button class="btn primary" data-act="close">Close</button>',
    });
    const body = handle.body.querySelector('#backendStatusBody');
    handle.foot.querySelector('[data-act="close"]').addEventListener('click', () => handle.close());
    ['cpu', 'vulkan', 'cuda'].forEach((variant) => {
      handle.foot.querySelector('[data-act="' + variant + '"]').addEventListener('click', () => {
        handle.close();
        installBackend(variant);
      });
    });
    try {
      const [data, system] = await Promise.all([LMR.get('/api/backend/logs?limit=200'), refreshSystem()]);
      const state = data.state || {};
      const list = (system && system.backends) || backends();
      body.innerHTML =
        '<div class="backend-list">' +
          (list.length ? list.map((b) =>
            '<div class="backend-row"><span class="variant">' + LMR.esc(b.variant.toUpperCase()) + '</span>' +
              '<span title="' + LMR.attr(b.dir) + '">' + LMR.esc(b.name) + '</span>' +
              '<span class="size">' + LMR.fmtBytes(b.size) + '</span></div>'
          ).join('') : '<div class="empty-state" style="padding:16px"><p>No backends installed.</p></div>') +
        '</div>' +
        '<div class="verdict-grid">' +
          '<div class="verdict-stat"><div class="vs-label">Status</div><div class="vs-value">' + LMR.esc(state.status || 'unloaded') + '</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Model</div><div class="vs-value">' + LMR.esc(state.model_name || '—') + '</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Port</div><div class="vs-value">' + LMR.esc(state.port || '—') + '</div></div>' +
        '</div>' +
        '<h2 style="margin-top:16px">Recent llama-server output</h2>' +
        '<pre class="code-block" style="max-height:320px;margin-top:8px">' + LMR.esc((data.logs || []).slice(-160).join('\n') || 'No output yet.') + '</pre>';
    } catch (error) {
      body.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
    }
  }
  LMR.models = { refresh, refreshSystem, renderModels, installBackend, showBackendStatus };

  function showHardwareModal() {
    const hw = S.system && S.system.hardware;
    if (!hw) {
      refreshSystem().then(showHardwareModal);
      return;
    }
    const gpus = (hw.gpus || []).map((g) =>
      '<div class="backend-row"><span class="variant">GPU</span><span>' + LMR.esc(g.name) + '</span>' +
      '<span class="size">' + (Number(g.vram_bytes || 0) / 1024 ** 3).toFixed(1) + ' GB · ' + LMR.fmtBytes(g.vram_free_bytes) + ' free</span></div>'
    ).join('');
    LMR.openModal({
      title: 'Hardware',
      subtitle: hw.platform,
      size: 'wide',
      body:
        '<div class="verdict-grid">' +
          '<div class="verdict-stat"><div class="vs-label">CPU</div><div class="vs-value">' + LMR.esc(hw.cpu) + '</div><div class="stat-sub">' + hw.cpu_physical_cores + ' cores / ' + hw.cpu_logical_cores + ' threads</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">RAM</div><div class="vs-value">' + hw.ram_available_gb.toFixed(1) + ' GB free</div><div class="stat-sub">' + hw.ram_total_gb.toFixed(1) + ' GB total</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">VRAM</div><div class="vs-value">' + hw.vram_free_gb.toFixed(1) + ' GB free</div><div class="stat-sub">' + hw.vram_total_gb.toFixed(1) + ' GB total</div></div>' +
        '</div>' +
        '<h2 style="margin-top:16px">Graphics cards</h2>' +
        '<div class="backend-list">' + (gpus || '<p class="muted small-text">No dedicated GPU detected. CPU inference is available.</p>') + '</div>' +
        '<h2 style="margin-top:16px">Installed backends</h2>' +
        '<div class="backend-list">' + (backends().map((b) =>
          '<div class="backend-row"><span class="variant">' + LMR.esc(b.variant.toUpperCase()) + '</span><span>' + LMR.esc(b.name) + '</span><span class="size">' + LMR.fmtBytes(b.size) + '</span></div>'
        ).join('') || '<p class="muted small-text">None installed.</p>') + '</div>',
      footer: '<button class="btn primary" data-act="close">Close</button>',
    }).foot.querySelector('[data-act="close"]').addEventListener('click', () => LMR.closeModal());
  }
  LMR.showHardwareModal = showHardwareModal;

  // -------------------------------------------------------------------- init
  LMR.views = LMR.views || {};
  LMR.views.models = { refresh };

  function init() {
    LMR.byId('scanModelsBtn')?.addEventListener('click', scanModels);
    LMR.byId('importModelBtn')?.addEventListener('click', importDialog);
    LMR.byId('hfSearchBtn')?.addEventListener('click', hfSearch);
    LMR.byId('hfQuery')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); hfSearch(); }
    });
    LMR.byId('hfUrlBtn')?.addEventListener('click', resolveUrl);
    LMR.byId('hfUrl')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); resolveUrl(); }
    });
    LMR.byId('hfSearchFocus')?.addEventListener('click', () => {
      const panel = LMR.byId('hfSearchPanel');
      panel?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      setTimeout(() => LMR.byId('hfQuery')?.focus(), 350);
    });
    LMR.byId('hfGgufOnly')?.addEventListener('change', () => {
      S.hfGgufOnly = !!LMR.byId('hfGgufOnly').checked;
      if (LMR.byId('hfQuery')?.value.trim()) hfSearch();
    });
    LMR.els('#modelFilter button').forEach((btn) => {
      btn.addEventListener('click', () => {
        S.modelFilter = btn.dataset.filter || 'all';
        LMR.els('#modelFilter button').forEach((b) => b.classList.toggle('active', b === btn));
        renderModels();
      });
    });
    LMR.byId('installedModels')?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-model-action]');
      if (!btn) return;
      const id = btn.dataset.id;
      const action = btn.dataset.modelAction;
      if (action === 'chat') {
        if (LMR.chat?.startWithModel) LMR.chat.startWithModel(id);
      } else if (action === 'load') openLoadModal(id);
      else if (action === 'unload') unloadModel(id);
      else if (action === 'export') exportModel(id);
      else if (action === 'delete') deleteModel(id);
      else if (action === 'quantize') {
        LMR.showView('quantize');
        if (LMR.quantize?.selectSource) LMR.quantize.selectSource(id);
      }
    });
    LMR.onEvent('backend', (data) => {
      if (data.backend) {
        backendChip(data.backend);
        if (loadWatch) {
          const pct = Number(data.backend.progress || 0);
          loadWatch.bar.style.width = pct.toFixed(1) + '%';
          loadWatch.text.textContent = data.backend.message || ('Loading… ' + Math.round(pct) + '%');
          if (data.backend.status === 'loaded' && loadWatch.modelId === data.backend.model_id) {
            const watch = loadWatch;
            loadWatch = null;
            refreshSystem();
            refresh();
            LMR.toast((data.backend.model_name || 'Model') + ' loaded', 'success');
            watch.onDone && watch.onDone();
          } else if (data.backend.status === 'error') {
            const watch = loadWatch;
            loadWatch = null;
            LMR.toast(data.backend.error || 'Model failed to load', 'error');
            watch && watch.onDone && watch.onDone();
          }
        }
      }
    });
  }

  const observer = new MutationObserver(() => {});
  observer.observe(document.documentElement, { childList: true, subtree: true });
  LMR.initModels = init;
})();
