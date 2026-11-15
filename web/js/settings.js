/* settings.js — inference defaults, providers, web search, storage, API view. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;
  let folderBound = false;

  function current() {
    return S.settings || {};
  }

  function num(key, label, note, min, max, step) {
    const value = current()[key];
    return '<label class="field"><span>' + LMR.esc(label) + (note ? ' <small>' + LMR.esc(note) + '</small>' : '') + '</span>' +
      '<input type="number" id="set_' + LMR.attr(key) + '" data-setting="' + LMR.attr(key) + '"' +
      ' min="' + (min == null ? '' : min) + '" max="' + (max == null ? '' : max) + '"' +
      (step ? ' step="' + step + '"' : '') + ' value="' + LMR.attr(value == null ? '' : value) + '"></label>';
  }

  function text(key, label, note, placeholder, type) {
    const value = current()[key];
    return '<label class="field"><span>' + LMR.esc(label) + (note ? ' <small>' + LMR.esc(note) + '</small>' : '') + '</span>' +
      '<input id="set_' + LMR.attr(key) + '" data-setting="' + LMR.attr(key) + '" type="' + (type || 'text') + '"' +
      ' value="' + LMR.attr(value == null ? '' : value) + '" placeholder="' + LMR.attr(placeholder || '') + '"></label>';
  }

  function select(key, label, note, options) {
    const value = String(current()[key] == null ? '' : current()[key]);
    return '<label class="field"><span>' + LMR.esc(label) + (note ? ' <small>' + LMR.esc(note) + '</small>' : '') + '</span>' +
      '<select id="set_' + LMR.attr(key) + '" data-setting="' + LMR.attr(key) + '">' +
      options.map((option) => '<option value="' + LMR.attr(option[0]) + '"' + (option[0] === value ? ' selected' : '') + '>' +
        LMR.esc(option[1]) + '</option>').join('') +
      '</select></label>';
  }

  function toggle(key, label, note, checked) {
    return '<label class="switch-row"><input type="checkbox" id="set_' + LMR.attr(key) + '" data-setting="' + LMR.attr(key) + '"' +
      (checked ? ' checked' : '') + '><span>' + LMR.esc(label) +
      (note ? '<small style="display:block;color:var(--faint);font-weight:400">' + LMR.esc(note) + '</small>' : '') + '</span></label>';
  }

  function panel(title, body, cls) {
    return '<div class="panel ' + (cls || '') + '"><h2>' + LMR.esc(title) + '</h2>' + body + '</div>';
  }

  // -------------------------------------------------------------- providers
  const providerTypes = [
    ['openai', 'OpenAI compatible'],
    ['openrouter', 'OpenRouter'],
    ['custom', 'Custom endpoint'],
  ];

  function providerCard(provider, index) {
    const p = provider || { name: '', type: 'openai', base_url: '', api_key: '', models: [] };
    const models = (p.models || []).map((item) => (typeof item === 'string' ? item : item.id || item.name || '')).join('\n');
    return '<div class="provider-card" data-provider-card="' + index + '">' +
      '<input type="hidden" data-p="id" value="' + LMR.attr(p.id || '') + '">' +
      '<div class="provider-head">' +
        '<input data-p="name" placeholder="Provider name (e.g. OpenRouter)" value="' + LMR.attr(p.name || '') + '">' +
        '<button class="icon-btn danger" data-provider-remove title="Remove provider">' + LMR.icon('trash') + '</button>' +
      '</div>' +
      '<div class="provider-fields">' +
        '<select data-p="type">' + providerTypes.map((type) =>
          '<option value="' + type[0] + '"' + ((p.type || 'openai') === type[0] ? ' selected' : '') + '>' + type[1] + '</option>').join('') +
        '</select>' +
        '<input data-p="base_url" placeholder="https://api.openai.com/v1" value="' + LMR.attr(p.base_url || '') + '">' +
        '<input data-p="api_key" type="password" class="full" placeholder="API key (stored locally)" value="' + LMR.attr(p.api_key || '') + '">' +
        '<textarea data-p="models" class="full" rows="2" placeholder="Model ids, one per line">' + LMR.esc(models) + '</textarea>' +
      '</div>' +
      '<div class="form-actions">' +
        '<button class="btn tiny" data-provider-test>Test connection</button>' +
        '<span class="inline-status" data-provider-status></span>' +
      '</div>' +
    '</div>';
  }

  function renderProviders() {
    const root = LMR.byId('providersList');
    if (!root) return;
    const providers = current().providers || [];
    root.innerHTML = providers.length
      ? providers.map(providerCard).join('')
      : '<div class="side-empty" style="padding:14px 8px">No external providers yet. Add one to use OpenAI, OpenRouter or any compatible API alongside local models.</div>';
  }

  function readProvider(card) {
    const value = (name) => card.querySelector('[data-p="' + name + '"]')?.value || '';
    return {
      id: value('id'),
      name: value('name').trim(),
      type: value('type') || 'openai',
      base_url: value('base_url').trim(),
      api_key: value('api_key').trim(),
      models: value('models').split(/[\n,]/).map((m) => m.trim()).filter(Boolean),
    };
  }

  function collectProviders() {
    return LMR.els('[data-provider-card]').map(readProvider).filter((p) => p.name || p.base_url || p.models.length);
  }

  // ---------------------------------------------------------------- hardware
  function backendRows() {
    const list = (S.system && S.system.backends) || [];
    if (!list.length) {
      return '<div class="side-empty" style="padding:12px 6px">No llama.cpp backend installed yet. Install Vulkan for GPU acceleration, or CPU to run without a GPU.</div>';
    }
    return list.map((b) =>
      '<div class="backend-row"><span class="variant">' + LMR.esc(String(b.variant || '').toUpperCase()) + '</span>' +
        '<span title="' + LMR.attr(b.dir || '') + '">' + LMR.esc(b.name || '') + '</span>' +
        '<span class="size">' + LMR.fmtBytes(b.size) + '</span></div>'
    ).join('');
  }

  function toolchainHtml() {
    const tc = (S.system && S.system.toolchain) || {};
    if (tc.ready) {
      return '<div class="notice info">' + LMR.icon('check') + '<span><b>Quantizer toolchain ready.</b> llama.cpp ' +
        LMR.esc(tc.tag || '') + ' · conversion script and llama-quantize are installed.</span></div>';
    }
    return '<div class="notice">' + LMR.icon('warning') + '<div><b>Quantizer toolchain not installed.</b> ' +
      'A one-time setup downloads the llama.cpp source and installs the Python conversion requirements.' +
      '<div class="form-actions"><button class="btn tiny primary" data-toolchain-install>' + LMR.icon('download') +
      'Install toolchain</button></div></div></div>';
  }

  function hardwareHtml() {
    const hw = (S.system && S.system.hardware) || {};
    const gpuNames = (hw.gpus || []).map((g) => g.name).join(', ');
    return '<div class="verdict-grid">' +
        '<div class="verdict-stat"><div class="vs-label">CPU</div><div class="vs-value">' + LMR.esc(hw.cpu || '—') + '</div>' +
          '<div class="stat-sub">' + (hw.cpu_physical_cores || '—') + ' cores · ' + (hw.cpu_logical_cores || '—') + ' threads</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">RAM</div><div class="vs-value">' + (hw.ram_available_gb || 0).toFixed(1) + ' GB free</div>' +
          '<div class="stat-sub">' + (hw.ram_total_gb || 0).toFixed(1) + ' GB total</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">VRAM</div><div class="vs-value">' + (hw.vram_free_gb || 0).toFixed(1) + ' GB free</div>' +
          '<div class="stat-sub">' + LMR.esc(gpuNames || 'No dedicated GPU') + '</div></div>' +
      '</div>' +
      '<h2 style="margin-top:16px">Installed backends</h2>' +
      '<div class="backend-list">' + backendRows() + '</div>' +
      '<div class="form-actions">' +
        '<button class="btn tiny primary" data-backend-install="vulkan">' + LMR.icon('download') + 'Install Vulkan</button>' +
        '<button class="btn tiny" data-backend-install="cpu">' + LMR.icon('cpu') + 'Install CPU</button>' +
        '<button class="btn tiny" data-backend-install="cuda">' + LMR.icon('download') + 'Install CUDA</button>' +
      '</div>' +
      '<h2 style="margin-top:16px">Quantizer toolchain</h2>' + toolchainHtml();
  }

  // ------------------------------------------------------------------ build
  function appearanceHtml() {
    const s = current();
    const theme = ['dark', 'light', 'system'].includes(s.theme) ? s.theme : 'system';
    const accent = /^#[0-9a-f]{6}$/i.test(String(s.accent || '')) ? s.accent : '#24d4ee';
    const fontScale = Number(s.font_scale) || 1;
    const chatWidth = Number(s.chat_width) || 900;
    const density = s.ui_density === 'compact' ? 'compact' : 'comfortable';
    const presets = (LMR.THEME_PRESETS || ['#24d4ee', '#8b7cff', '#34d399', '#f59e0b', '#fb7185', '#60a5fa']);
    return '<div class="form-grid two">' +
        '<div class="field"><span>Theme</span>' +
          '<div class="segmented" id="themeSegment">' +
            [['dark', 'Dark'], ['light', 'Light'], ['system', 'System']].map((item) =>
              '<button type="button" data-theme-choice="' + item[0] + '"' + (theme === item[0] ? ' class="active"' : '') + '>' + item[1] + '</button>').join('') +
          '</div>' +
          '<input type="hidden" id="set_theme" data-setting="theme" value="' + LMR.attr(theme) + '">' +
          '<small class="hint">System follows the Windows light / dark setting.</small>' +
        '</div>' +
        '<div class="field"><span>Accent colour</span><div class="accent-row">' +
          presets.map((color) => '<button type="button" class="accent-swatch' + (color.toLowerCase() === String(accent).toLowerCase() ? ' active' : '') +
            '" data-accent-choice="' + LMR.attr(color) + '" style="background:' + LMR.attr(color) + '" title="' + LMR.attr(color) + '"></button>').join('') +
          '<input type="color" id="set_accent" data-setting="accent" value="' + LMR.attr(accent) + '">' +
        '</div><small class="hint">Used for buttons, highlights and the composer glow.</small></div>' +
        '<label class="field"><span>Font size <small>text scale</small></span><div class="range-row">' +
          '<input type="range" id="set_font_scale" data-setting="font_scale" min="0.85" max="1.3" step="0.05" value="' + LMR.attr(fontScale) + '">' +
          '<span class="range-value" id="fontScaleValue">' + Math.round(fontScale * 100) + '%</span>' +
        '</div></label>' +
        '<label class="field"><span>Chat width <small>message column</small></span><div class="range-row">' +
          '<input type="range" id="set_chat_width" data-setting="chat_width" min="680" max="1200" step="20" value="' + LMR.attr(chatWidth) + '">' +
          '<span class="range-value" id="chatWidthValue">' + chatWidth + 'px</span>' +
        '</div></label>' +
        '<label class="field"><span>Density</span><select id="set_ui_density" data-setting="ui_density">' +
          '<option value="comfortable"' + (density === 'comfortable' ? ' selected' : '') + '>Comfortable</option>' +
          '<option value="compact"' + (density === 'compact' ? ' selected' : '') + '>Compact</option>' +
        '</select></label>' +
      '</div>';
  }

  function previewAppearance() {
    const root = LMR.byId('settingsRoot');
    if (!root) return;
    const value = (selector, fallback) => root.querySelector(selector)?.value ?? fallback;
    const fontScale = Number(value('#set_font_scale', 1)) || 1;
    const chatWidth = Number(value('#set_chat_width', 900)) || 900;
    const fontLabel = LMR.byId('fontScaleValue');
    const widthLabel = LMR.byId('chatWidthValue');
    if (fontLabel) fontLabel.textContent = Math.round(fontScale * 100) + '%';
    if (widthLabel) widthLabel.textContent = chatWidth + 'px';
    if (LMR.applyTheme) {
      LMR.applyTheme({
        theme: value('#set_theme', 'system'),
        accent: value('#set_accent', '#24d4ee'),
        font_scale: fontScale,
        chat_width: chatWidth,
        ui_density: value('#set_ui_density', 'comfortable'),
      });
    }
  }

  function render() {
    const root = LMR.byId('settingsRoot');
    if (!root) return;
    if (!S.settings) {
      root.innerHTML = '<div class="panel span-2"><div class="search-loading"><span class="spinner"></span>Loading settings…</div></div>';
      return;
    }
    const stats = (S.system && S.system.stats) || {};
    root.innerHTML =
      panel('Appearance', appearanceHtml(), 'span-2') +

      panel('Inference defaults',
        '<div class="form-grid two">' +
          num('context_size', 'Context length', 'tokens', 512, 131072, 512) +
          num('threads', 'CPU threads', '0 = auto', 0, 128, 1) +
          num('max_tokens', 'Max reply tokens', '', 16, 32768, 16) +
          num('temperature', 'Temperature', '', 0, 2, 0.05) +
          num('top_p', 'Top-p', '', 0, 1, 0.01) +
          num('repeat_penalty', 'Repeat penalty', '', 0.8, 2, 0.01) +
        '</div>' +
        select('backend_preference', 'Preferred backend', 'auto picks the fastest installed build', [
          ['auto', 'Auto'], ['vulkan', 'Vulkan'], ['cuda', 'CUDA'], ['cpu', 'CPU'],
          ['metal', 'Metal'], ['rocm', 'ROCm'],
        ]) +
        toggle('gpu_only', 'Prefer GPU offload', 'LM Runner fills VRAM first. If the model is larger, the rest is offloaded to RAM/CPU and a slow warning is shown.', !!current().gpu_only) +
        toggle('no_mmap', 'Avoid memory-mapped weights', 'Safer on low-RAM laptops; slightly slower loading.', current().no_mmap !== false) +
        toggle('auto_load_last', 'Reload the last model on server start', '', !!current().auto_load_last)) +

      panel('Hardware & acceleration', hardwareHtml()) +

      panel('External API providers',
        '<p class="muted small-text" style="margin-top:-6px">Use cloud models in the same chat picker as local GGUFs. Keys stay in the local SQLite database.</p>' +
        '<div id="providersList"></div>' +
        '<div class="form-actions"><button class="btn" data-add-provider>' + LMR.icon('plus') + 'Add provider</button></div>',
        'span-2') +

      panel('Web search & agent',
        select('web_search_provider', 'Search provider', '', [
          ['duckduckgo', 'DuckDuckGo (no key needed)'],
          ['tavily', 'Tavily'],
          ['brave', 'Brave Search'],
          ['serper', 'Serper'],
        ]) +
        text('web_search_api_key', 'Search API key', 'only for Tavily / Brave / Serper', 'Paste key', 'password') +
        num('agent_max_steps', 'Agent tool steps', 'per reply', 1, 20, 1) +
        '<div class="notice small">' + LMR.icon('info') + '<span>DuckDuckGo works without a key. Agent mode also needs a model that can follow tool instructions; small 0.5B models may struggle.</span></div>') +

      panel('Knowledge & retrieval',
        toggle('rag_enabled', 'Enable knowledge retrieval in chat', '', current().rag_enabled !== false) +
        num('rag_top_k', 'Retrieved chunks', 'per question', 1, 20, 1) +
        '<div class="notice small">' + LMR.icon('book') + '<span>BM25 retrieval runs locally. Enable knowledge bases per chat from the input toolbar.</span></div>') +

      panel('Downloads & quantization',
        text('hf_token', 'Hugging Face token', 'for gated repositories', 'hf_…', 'password') +
        select('conversion_outtype', 'Intermediate GGUF type', 'the conversion target before quantization', [
          ['f16', 'F16 (recommended)'], ['bf16', 'BF16'], ['f32', 'F32 (largest)'],
        ]) +
        toggle('quant_keep_intermediate', 'Keep intermediate F16 files', 'Uses extra disk space.', !!current().quant_keep_intermediate) +
        toggle('allow_unsafe_download', 'Allow bypassing the hardware check', 'Downloads can then be forced even when they may not fit or run well.', !!current().allow_unsafe_download) +
        '<div class="notice small">' + LMR.icon('shield') + '<span>Quantize any GGUF to any llama.cpp type. F16/BF16/F32 sources give the best quality; re-quantizing an already quantized file works too, with a quality warning.</span></div>') +

      panel('Server & desktop',
        '<div class="form-grid two">' +
          text('host', 'Bind host', '127.0.0.1 = local only', '127.0.0.1') +
          num('port', 'Port', 'restart required', 1, 65535, 1) +
        '</div>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Changing the host or port requires restarting the LM Runner server.</span></div>' +
        '<div class="form-actions">' +
          '<button class="btn" data-desktop-shortcut>' + LMR.icon('zap') + (S.system && S.system.desktop_shortcut ? 'Reinstall desktop shortcut' : 'Install desktop shortcut') + '</button>' +
          '<button class="btn" data-open-folder="models">' + LMR.icon('folder') + 'Models folder</button>' +
        '</div>' +
        '<label class="switch-row"><input type="checkbox" id="settingsAutostart"' + (current().autostart_installed ? ' checked' : '') + '><span>Start the background server at Windows login</span></label>' +
        '<div class="folder-grid">' +
          '<button class="btn tiny ghost" data-open-folder="data">' + LMR.icon('folder') + 'Data</button>' +
          '<button class="btn tiny ghost" data-open-folder="logs">' + LMR.icon('folder') + 'Logs</button>' +
          '<button class="btn tiny ghost" data-open-folder="workspace">' + LMR.icon('folder') + 'Workspace</button>' +
          '<button class="btn tiny ghost" data-open-folder="exports">' + LMR.icon('folder') + 'Exports</button>' +
        '</div>',
        'span-2') +

      panel('Library',
        '<div class="verdict-grid">' +
          '<div class="verdict-stat"><div class="vs-label">Models</div><div class="vs-value">' + (stats.models || 0) + '</div>' +
            '<div class="stat-sub">' + LMR.fmtBytes(stats.model_bytes || 0) + ' on disk</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Chats</div><div class="vs-value">' + (stats.chats || 0) + '</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Jobs</div><div class="vs-value">' + (stats.jobs || 0) + '</div></div>' +
        '</div>' +
        '<p class="hint" style="margin-top:12px">LM Runner ' + LMR.esc((S.system && S.system.version) || '') +
        ' · local-first, no telemetry. Everything is stored under the app folder.</p>',
        'span-2');

    renderProviders();
    bindSettingsAutostart();
  }

  function bindSettingsAutostart() {
    const toggleEl = LMR.byId('settingsAutostart');
    toggleEl?.addEventListener('change', () => setAutostart(toggleEl.checked, toggleEl));
  }

  // ------------------------------------------------------------------- save
  function collectValues() {
    const values = {};
    LMR.els('[data-setting]', LMR.byId('settingsRoot')).forEach((el) => {
      const key = el.dataset.setting;
      if (!key) return;
      if (el.type === 'checkbox') values[key] = el.checked;
      else if (el.type === 'number' || el.type === 'range') {
        const raw = el.value.trim();
        values[key] = raw === '' ? 0 : Number(raw);
      } else values[key] = el.value;
    });
    values.providers = collectProviders();
    return values;
  }

  async function save(button) {
    if (!S.settings) return;
    const values = collectValues();
    const previousApiKey = S.apiKey;
    if (button) {
      button.disabled = true;
      button.dataset.label = button.innerHTML;
      button.innerHTML = '<span class="spinner"></span>Saving…';
    }
    try {
      const data = await LMR.patch('/api/settings', values);
      S.settings = data.settings || Object.assign({}, S.settings, values);
      if (LMR.applyTheme) LMR.applyTheme(S.settings);
      const health = await LMR.get('/api/health').catch(() => null);
      S.authRequired = health ? !!health.auth_required : !!S.settings.api_key;
      render();
      refreshApiView();
      if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
      if (LMR.models?.refreshSystem) LMR.models.refreshSystem();
      LMR.toast(data.restart_required ? 'Settings saved · restart the server to apply host/port' : 'Settings saved', 'success');
    } catch (error) {
      S.apiKey = previousApiKey;
      LMR.toast(LMR.friendlyError(error), 'error', 8000);
    } finally {
      if (button) {
        button.disabled = false;
        button.innerHTML = button.dataset.label || (LMR.icon('check') + 'Save settings');
      }
    }
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/settings');
      S.settings = data;
      S.authRequired = !!data.api_key;
      if (LMR.applyTheme) LMR.applyTheme(data);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
    render();
    refreshApiView();
    if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
  }

  // --------------------------------------------------------------- operations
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

  async function installToolchain() {
    try {
      const data = await LMR.post('/api/backend/toolchain/install');
      LMR.toast('Installing the quantizer toolchain…', 'success');
      if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
      if (LMR.jobs?.refresh) LMR.jobs.refresh();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function testProvider(card) {
    const provider = readProvider(card);
    const status = card.querySelector('[data-provider-status]');
    const model = provider.models[0];
    if (!model) {
      if (status) {
        status.className = 'inline-status warn';
        status.textContent = 'Add at least one model id first.';
      }
      return;
    }
    if (status) {
      status.className = 'inline-status';
      status.textContent = 'Testing…';
    }
    try {
      const data = await LMR.post('/api/providers/test', { provider, model });
      if (status) {
        status.className = 'inline-status ok';
        status.textContent = 'Connected · reply: ' + (data.reply || 'OK').slice(0, 60);
      }
    } catch (error) {
      if (status) {
        status.className = 'inline-status warn';
        status.textContent = LMR.friendlyError(error);
      }
    }
  }

  function addProvider() {
    const root = LMR.byId('providersList');
    if (!root) return;
    const index = LMR.els('[data-provider-card]', root).length;
    const empty = root.querySelector('.side-empty');
    if (empty) empty.remove();
    root.insertAdjacentHTML('beforeend', providerCard(null, index));
    root.querySelector('[data-provider-card]:last-child [data-p="name"]')?.focus();
  }

  async function openFolder(kind) {
    try {
      const data = await LMR.post('/api/open-folder', { kind });
      LMR.toast('Opened ' + (data.path || kind), 'success', 2500);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function installShortcut(button) {
    if (button) button.disabled = true;
    try {
      const data = await LMR.post('/api/desktop/shortcut');
      LMR.toast('Desktop shortcut created' + (data.path ? ' · ' + data.path : ''), 'success', 9000);
      if (LMR.models?.refreshSystem) await LMR.models.refreshSystem();
      render();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function setAutostart(enabled, sourceEl) {
    try {
      const data = await LMR.post('/api/desktop/autostart', { enabled });
      if (S.settings) S.settings.autostart_installed = !!data.enabled;
      const mainToggle = LMR.byId('autostartToggle');
      if (mainToggle) mainToggle.checked = !!data.enabled;
      const settingsToggle = LMR.byId('settingsAutostart');
      if (settingsToggle) settingsToggle.checked = !!data.enabled;
      LMR.toast(enabled ? 'Server will start at Windows login' : 'Autostart disabled', 'success');
    } catch (error) {
      if (sourceEl) sourceEl.checked = !enabled;
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  // ---------------------------------------------------------------- API view
  function snippetModelId() {
    const model = (S.models || []).find((m) => m.format === 'gguf' && m.exists) || (S.models || []).find((m) => m.format === 'gguf');
    return (model && model.id) || 'your-model-id';
  }

  function buildSnippet(lang) {
    const base = (location.origin || 'http://127.0.0.1:8765') + '/v1';
    const model = snippetModelId();
    if (lang === 'curl') {
      return [
        'curl ' + base + '/chat/completions \\',
        '  -H "Content-Type: application/json" \\',
        '  -H "Authorization: Bearer YOUR_API_KEY" \\',
        '  -d \'{"model": "' + model + '", "messages": [{"role": "user", "content": "Hello!"}]}\'',
      ].join('\n');
    }
    if (lang === 'js') {
      return [
        'const res = await fetch("' + base + '/chat/completions", {',
        '  method: "POST",',
        '  headers: {',
        '    "Content-Type": "application/json",',
        '    "Authorization": "Bearer YOUR_API_KEY",',
        '  },',
        '  body: JSON.stringify({',
        '    model: "' + model + '",',
        '    messages: [{ role: "user", content: "Hello!" }],',
        '  }),',
        '});',
        '',
        'const data = await res.json();',
        'console.log(data.choices[0].message.content);',
      ].join('\n');
    }
    return [
      'from openai import OpenAI',
      '',
      'client = OpenAI(',
      '    base_url="' + base + '",',
      '    api_key="YOUR_API_KEY",  # any non-empty value when no key is set',
      ')',
      '',
      'stream = client.chat.completions.create(',
      '    model="' + model + '",',
      '    messages=[{"role": "user", "content": "Hello!"}],',
      '    stream=True,',
      ')',
      '',
      'for chunk in stream:',
      '    print(chunk.choices[0].delta.content or "", end="")',
    ].join('\n');
  }

  function setSnippetLang(lang) {
    S.snippetLang = lang || 'python';
    LMR.els('#snippetTabs button').forEach((btn) => btn.classList.toggle('active', btn.dataset.lang === S.snippetLang));
    const target = LMR.byId('apiSnippet');
    if (target) target.textContent = buildSnippet(S.snippetLang);
  }

  function refreshApiView() {
    const baseInput = LMR.byId('apiBaseUrl');
    if (baseInput) baseInput.value = (location.origin || 'http://127.0.0.1:8765') + '/v1';
    setSnippetLang(S.snippetLang || 'python');

    const keyInput = LMR.byId('apiKeyField');
    const hasKey = !!(S.settings && S.settings.api_key);
    S.authRequired = hasKey;
    if (keyInput) {
      keyInput.value = '';
      keyInput.placeholder = hasKey ? 'Key is set — type a new key to replace it' : 'No key set';
    }
    const status = LMR.byId('apiKeyStatus');
    if (status) {
      status.className = 'inline-status ' + (hasKey ? 'ok' : 'warn');
      status.textContent = hasKey
        ? 'Protection is on. /api and /v1 require the key.'
        : 'No key set. Anyone who can reach the port can use the server — keep it on 127.0.0.1.';
    }
    const autostart = LMR.byId('autostartToggle');
    if (autostart) autostart.checked = !!(S.settings && S.settings.autostart_installed);
    const shortcutBtn = LMR.byId('installShortcutBtn');
    if (shortcutBtn) {
      shortcutBtn.innerHTML = LMR.icon('zap') + (S.system && S.system.desktop_shortcut ? 'Reinstall desktop shortcut' : 'Install desktop shortcut');
    }
  }

  async function saveApiKey() {
    const field = LMR.byId('apiKeyField');
    if (!field) return;
    const newKey = field.value.trim();
    const hasKey = !!(S.settings && S.settings.api_key);
    if (!newKey && !hasKey) {
      LMR.toast('Enter a key first', 'warn');
      field.focus();
      return;
    }
    if (!newKey && hasKey) {
      const ok = await LMR.confirmDialog({
        title: 'Remove API key protection?',
        message: 'Requests to /api and /v1 will no longer need a key.',
        detail: 'Only do this if the server is bound to 127.0.0.1.',
        confirmText: 'Remove protection',
        danger: true,
      });
      if (!ok) return;
    }
    const button = LMR.byId('saveApiKeyBtn');
    if (button) button.disabled = true;
    try {
      const data = await LMR.patch('/api/settings', { api_key: newKey });
      S.settings = data.settings || S.settings;
      S.apiKey = newKey;
      if (newKey) localStorage.setItem('lmr_api_key', newKey);
      else localStorage.removeItem('lmr_api_key');
      S.authRequired = !!newKey;
      field.value = '';
      LMR.reconnectEvents();
      refreshApiView();
      LMR.toast(newKey ? 'API key saved — use it for /api and /v1' : 'API key protection removed', 'success');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    } finally {
      if (button) button.disabled = false;
    }
  }

  // -------------------------------------------------------------------- init
  function init() {
    LMR.byId('saveSettingsBtn')?.addEventListener('click', (event) => save(event.currentTarget));
    LMR.byId('reloadSettingsBtn')?.addEventListener('click', (event) => {
      const btn = event.currentTarget;
      btn.disabled = true;
      refresh().finally(() => { btn.disabled = false; });
    });
    LMR.byId('saveApiKeyBtn')?.addEventListener('click', saveApiKey);
    LMR.byId('apiKeyField')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); saveApiKey(); }
    });
    LMR.els('#snippetTabs button').forEach((btn) => {
      btn.addEventListener('click', () => setSnippetLang(btn.dataset.lang));
    });
    LMR.byId('installShortcutBtn')?.addEventListener('click', (event) => installShortcut(event.currentTarget));
    LMR.byId('autostartToggle')?.addEventListener('change', (event) => setAutostart(event.target.checked, event.target));
    LMR.byId('openModelsFolder')?.addEventListener('click', () => openFolder('models'));

    const root = LMR.byId('settingsRoot');
    if (root) {
      root.addEventListener('click', (event) => {
        const installBackendBtn = event.target.closest('[data-backend-install]');
        if (installBackendBtn) {
          installBackend(installBackendBtn.dataset.backendInstall);
          return;
        }
        if (event.target.closest('[data-toolchain-install]')) {
          installToolchain();
          return;
        }
        if (event.target.closest('[data-add-provider]')) {
          addProvider();
          return;
        }
        const card = event.target.closest('[data-provider-card]');
        if (card && event.target.closest('[data-provider-remove]')) {
          card.remove();
          if (!LMR.els('[data-provider-card]', root).length) renderProviders();
          return;
        }
        if (card && event.target.closest('[data-provider-test]')) {
          testProvider(card);
          return;
        }
        if (event.target.closest('[data-desktop-shortcut]')) {
          installShortcut(event.target.closest('[data-desktop-shortcut]'));
          return;
        }
        const themeChoice = event.target.closest('[data-theme-choice]');
        if (themeChoice) {
          const input = LMR.byId('set_theme');
          if (input) input.value = themeChoice.dataset.themeChoice;
          LMR.els('#themeSegment button').forEach((btn) => btn.classList.toggle('active', btn === themeChoice));
          previewAppearance();
          return;
        }
        const accentChoice = event.target.closest('[data-accent-choice]');
        if (accentChoice) {
          const input = LMR.byId('set_accent');
          if (input) input.value = accentChoice.dataset.accentChoice;
          LMR.els('.accent-swatch').forEach((btn) => btn.classList.toggle('active', btn === accentChoice));
          previewAppearance();
        }
      });
      const onAppearanceInput = (event) => {
        const target = event.target;
        if (!target || !target.id) return;
        if (!['set_font_scale', 'set_chat_width', 'set_accent', 'set_theme', 'set_ui_density'].includes(target.id)) return;
        if (target.id === 'set_accent') {
          LMR.els('.accent-swatch').forEach((btn) => btn.classList.toggle('active', btn.dataset.accentChoice.toLowerCase() === String(target.value).toLowerCase()));
        }
        previewAppearance();
      };
      root.addEventListener('input', onAppearanceInput);
      root.addEventListener('change', onAppearanceInput);
      root.addEventListener('click', (event) => {
        const saveBtn = event.target.closest('[data-save-settings]');
        if (saveBtn) save(saveBtn);
      });
    }

    if (!folderBound) {
      folderBound = true;
      document.addEventListener('click', (event) => {
        const button = event.target.closest('[data-open-folder]');
        if (button) {
          event.preventDefault();
          openFolder(button.dataset.openFolder);
        }
      });
    }

    LMR.onEvent('settings', LMR.debounce(async () => {
      try {
        const data = await LMR.get('/api/settings');
        S.settings = data;
        S.authRequired = !!data.api_key;
        if (S.view !== 'settings') {
          refreshApiView();
          if (LMR.chat?.refreshModelPicker) LMR.chat.refreshModelPicker();
        }
      } catch (_error) {
        /* transient */
      }
    }, 350));
  }

  LMR.settings = { refresh, render, refreshApiView, openFolder, installBackend, installToolchain };
  LMR.views = LMR.views || {};
  LMR.views.settings = { refresh };
  LMR.views.api = { refresh: refreshApiView };
  LMR.initSettings = init;
})();
