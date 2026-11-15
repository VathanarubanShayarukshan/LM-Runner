/* quantize.js — HF/raw GGUF to any-bit GGUF, imatrix, toolchain. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  let hfCheckTimer = null;
  let hfVerdict = null;
  let quantRenderTimer = null;

  function quants() {
    return (S.quantOptions && S.quantOptions.quants) || LMR.QUANTS_FALLBACK;
  }

  function quantById(id) {
    return quants().find((q) => q.id === id) || LMR.QUANTS_FALLBACK.find((q) => q.id === id) || { id: id, bits: 0, bpw: 4.85, label: id };
  }

  function chosenQuant() {
    const custom = (LMR.byId('quantCustom')?.value || '').trim().toUpperCase();
    return custom || S.quantType;
  }

  function selectedSource() {
    if (S.quantSource === 'hf') {
      return {
        kind: 'hf',
        params: (hfVerdict && hfVerdict.params) || 0,
        name: (hfVerdict && hfVerdict.repo_id) || (LMR.byId('quantRepoInput')?.value || '').trim(),
        raw: true,
      };
    }
    const id = LMR.byId('quantSourceModel')?.value || '';
    const model = (S.quantOptions?.sources || []).find((m) => m.id === id);
    if (!model) return null;
    return {
      kind: model.format === 'repo' ? 'repo' : 'gguf',
      params: Number(model.params || 0),
      name: model.name,
      model,
    };
  }

  function outputSize(params, quant) {
    const q = quantById(quant);
    if (!params) return 0;
    return Math.round((params * Number(q.bpw || 4.85) / 8) * 1.02);
  }

  function renderQuantGrid() {
    const root = LMR.byId('quantGrid');
    if (!root) return;
    const source = selectedSource();
    const params = (source && source.params) || 0;
    const selected = chosenQuant();
    root.innerHTML = quants().map((q) => {
      const size = outputSize(params, q.id);
      const active = q.id === selected;
      return '<button type="button" class="quant-card' + (active ? ' active' : '') + '" data-quant="' + LMR.attr(q.id) + '">' +
        '<div class="q-top"><span class="q-id">' + LMR.esc(q.id) + '</span><span class="q-bits">' + q.bits + '-bit</span></div>' +
        '<div class="q-label">' + LMR.esc(q.label || '') + '</div>' +
        '<div class="q-size">' + (size ? '≈ ' + LMR.fmtBytes(size) : 'size after download') + '</div>' +
      '</button>';
    }).join('');
    root.querySelectorAll('[data-quant]').forEach((card) => {
      card.addEventListener('click', () => {
        S.quantType = card.dataset.quant;
        const custom = LMR.byId('quantCustom');
        if (custom) custom.value = '';
        renderQuantGrid();
        renderEstimate();
      });
    });
    const note = LMR.byId('quantBitNote');
    if (note) {
      const q = quantById(selected);
      note.textContent = q.id === selected ? q.bits + '-bit · ' + q.id : 'custom · ' + selected;
    }
  }

  function renderEstimate() {
    const root = LMR.byId('quantEstimate');
    if (!root) return;
    const source = selectedSource();
    const quant = chosenQuant();
    const q = quantById(quant);
    if (!source) {
      root.innerHTML = '<span>Select a source model to see the estimated output size.</span>';
      return;
    }
    const params = Number(source.params || 0);
    const outBytes = outputSize(params, quant);
    const parts = [];
    parts.push('<span>Quant: <b>' + LMR.esc(q.id) + '</b> · ' + (q.bits ? q.bits + ' bits' : 'custom type') + '</span>');
    if (outBytes) parts.push('<span>Output: <b>≈ ' + LMR.fmtBytes(outBytes) + '</b></span>');
    if (source.kind === 'repo') {
      const f16 = params ? params * 2 : 0;
      parts.push('<span>Temp F16: <b>' + (f16 ? '≈ ' + LMR.fmtBytes(f16) : 'unknown') + '</b></span>');
      parts.push('<span>Disk needed: <b>' + (f16 && outBytes ? '≈ ' + LMR.fmtBytes(f16 + outBytes) : '—') + '</b></span>');
    }
    if (source.kind === 'hf' && hfVerdict) {
      if (hfVerdict.download_bytes) parts.push('<span>Download: <b>' + LMR.fmtBytes(hfVerdict.download_bytes) + '</b></span>');
      if (hfVerdict.headline) parts.push('<span>Hardware: <b>' + LMR.esc(hfVerdict.headline) + '</b></span>');
    }
    if (source.kind === 'gguf' && source.model && source.model.requantize) {
      parts.push('<span class="warn-text">' + LMR.icon('warning') + ' Re-quantizing from ' +
        LMR.esc(source.model.quant || 'a quantized file') + ' — quality will drop. F16 is recommended.</span>');
    }
    if (!params) parts.push('<span class="muted">Parameters unknown until the repo metadata is read.</span>');
    root.innerHTML = parts.join('');
  }

  function renderSources() {
    const select = LMR.byId('quantSourceModel');
    if (!select) return;
    const sources = (S.quantOptions && S.quantOptions.sources) || [];
    const previous = select.value;
    select.innerHTML = sources.length
      ? sources.map((model) =>
          '<option value="' + LMR.attr(model.id) + '">' + LMR.esc(model.name) + ' · ' +
          (model.format === 'repo' ? 'raw repo' : (model.quant || 'GGUF')) +
          (model.params_human && model.params_human !== '—' ? ' · ' + LMR.esc(model.params_human) : '') +
          '</option>'
        ).join('')
      : '<option value="">No repos or GGUF models installed</option>';
    if (previous && sources.some((m) => m.id === previous)) select.value = previous;
    const hasSources = sources.length > 0;
    const startBtn = LMR.byId('startQuantBtn');
    if (startBtn && S.quantSource === 'model') startBtn.disabled = !hasSources;
    if (!hasSources && S.quantSource === 'model') {
      const note = LMR.byId('quantSourceModel');
      if (note) note.title = 'Download a Hugging Face repo or import any GGUF file — every GGUF can be re-quantized.';
    }
    const chosen = sources.find((m) => m.id === select.value);
    const hint = LMR.byId('quantSourceNote');
    if (hint && chosen) {
      hint.innerHTML = chosen.requantize
        ? LMR.icon('warning') + ' Source is already <b>' + LMR.esc(chosen.quant || 'quantized') + '</b>. Re-quantization works but reduces quality; an F16 source is best.'
        : 'F16/BF16 sources give the best quality. Already-quantized files can be re-quantized with a warning.';
    }
  }

  function renderToolchain() {
    const root = LMR.byId('quantToolchain');
    if (!root) return;
    const status = (S.quantOptions && S.quantOptions.toolchain) || (S.system && S.system.toolchain) || {};
    if (status.ready) {
      root.innerHTML = '<div class="notice info">' + LMR.icon('check') +
        '<span><b>Quantizer toolchain ready.</b> llama.cpp ' + LMR.esc(status.tag || '') +
        ' · convert_hf_to_gguf.py and llama-quantize are installed.</span></div>';
    } else {
      root.innerHTML = '<div class="notice">' + LMR.icon('warning') +
        '<div><b>Quantizer toolchain is not installed.</b> A one-time setup downloads the llama.cpp source and installs Python conversion requirements (~2–5 minutes).' +
        '<div class="form-actions"><button class="btn tiny primary" id="installToolchainBtn">' + LMR.icon('download') + 'Install toolchain</button></div></div></div>';
      root.querySelector('#installToolchainBtn')?.addEventListener('click', installToolchain);
    }
  }

  async function installToolchain() {
    try {
      const data = await LMR.post('/api/backend/toolchain/install');
      LMR.toast('Installing quantizer toolchain…', 'success');
      if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
      if (LMR.jobs?.refresh) LMR.jobs.refresh();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  function renderQuantJobs() {
    const root = LMR.byId('quantJobs');
    if (!root) return;
    const jobs = S.jobs.filter((job) => job.type === 'quantize').slice(0, 6);
    if (!jobs.length) {
      root.innerHTML = '<div class="side-empty" style="padding:18px 8px">No quantizations yet.<br>Jobs survive closing this window.</div>';
      return;
    }
    root.innerHTML = jobs.map((job) => {
      const status = LMR.statusClass(job.status);
      const pct = LMR.clamp(Number(job.progress || 0), 0, 100);
      const actions = [];
      if (job.status === 'running' || job.status === 'queued') {
        actions.push('<button class="btn tiny" data-qjob="pause" data-id="' + LMR.attr(job.id) + '">Pause</button>');
        actions.push('<button class="btn tiny danger-ghost" data-qjob="cancel" data-id="' + LMR.attr(job.id) + '">Stop</button>');
      } else if (['paused', 'interrupted', 'error'].includes(job.status)) {
        actions.push('<button class="btn tiny primary" data-qjob="resume" data-id="' + LMR.attr(job.id) + '">Resume</button>');
        actions.push('<button class="btn tiny danger-ghost" data-qjob="cancel" data-id="' + LMR.attr(job.id) + '">Cancel</button>');
      }
      return '<div class="qjob">' +
        '<div class="qj-top"><span>' + LMR.esc(job.title || 'Quantize') + '</span>' +
          '<span class="job-status ' + status + '">' + LMR.statusLabel(job.status) + '</span></div>' +
        '<div class="qj-msg">' + LMR.esc(job.message || job.error || 'Waiting…') + '</div>' +
        LMR.progressHtml(pct) +
        (actions.length ? '<div class="qj-actions">' + actions.join('') + '</div>' : '') +
      '</div>';
    }).join('');
    root.querySelectorAll('[data-qjob]').forEach((btn) => {
      btn.addEventListener('click', () => quantJobAction(btn.dataset.qjob, btn.dataset.id));
    });
  }

  async function quantJobAction(action, id) {
    try {
      if (action === 'pause') await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/pause');
      else if (action === 'resume') await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/resume');
      else if (action === 'cancel') await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/cancel');
      if (LMR.jobs?.refresh) LMR.jobs.refresh();
      setTimeout(refresh, 300);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/quantize/options');
      S.quantOptions = data;
    } catch (error) {
      S.quantOptions = { quants: LMR.QUANTS_FALLBACK, sources: [], toolchain: {} };
      console.warn('Quantize options failed', error);
    }
    renderToolchain();
    renderSources();
    renderQuantGrid();
    renderEstimate();
    renderQuantJobs();
  }

  function setSourceTab(tab) {
    S.quantSource = tab === 'hf' ? 'hf' : 'model';
    LMR.els('#quantSourceTabs button').forEach((btn) => btn.classList.toggle('active', btn.dataset.source === S.quantSource));
    LMR.byId('quantModelSource')?.classList.toggle('hidden', S.quantSource !== 'model');
    LMR.byId('quantHfSource')?.classList.toggle('hidden', S.quantSource !== 'hf');
    const startBtn = LMR.byId('startQuantBtn');
    if (startBtn) startBtn.disabled = S.quantSource === 'model' && !((S.quantOptions?.sources || []).length);
    renderQuantGrid();
    renderEstimate();
  }

  async function resolveRepo() {
    const input = LMR.byId('quantRepoInput');
    const raw = (input?.value || '').trim();
    if (!raw) return '';
    if (!raw.includes('://') && /^[\w.-]+\/[\w.-]+$/.test(raw)) return raw;
    try {
      const data = await LMR.post('/api/hf/resolve', { url: raw });
      if (!data.repo_id) throw new Error('Could not find a Hugging Face repo id');
      if (input) input.value = data.repo_id;
      return data.repo_id;
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
      return '';
    }
  }

  async function checkHfSource(silent) {
    if (S.quantSource !== 'hf') return null;
    const repoId = await resolveRepo();
    if (!repoId) return null;
    const estimate = LMR.byId('quantEstimate');
    if (estimate && !silent) estimate.innerHTML = '<span class="spinner"></span><span>Reading repository metadata…</span>';
    try {
      const params = new URLSearchParams({ id: repoId, quant: chosenQuant() });
      const data = await LMR.get('/api/hf/check?' + params.toString());
      hfVerdict = data.verdict;
      renderQuantGrid();
      renderEstimate();
      return hfVerdict;
    } catch (error) {
      hfVerdict = null;
      if (estimate) {
        estimate.innerHTML = '<span class="notice error" style="margin:0">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></span>';
      }
      return null;
    }
  }

  function scheduleHfCheck() {
    clearTimeout(hfCheckTimer);
    hfVerdict = null;
    renderEstimate();
    hfCheckTimer = setTimeout(() => checkHfSource(true), 750);
  }

  async function startQuantization() {
    const btn = LMR.byId('startQuantBtn');
    const quant = chosenQuant();
    const customRaw = (LMR.byId('quantCustom')?.value || '').trim();
    if (!/^[A-Za-z0-9_]+$/.test(quant)) {
      LMR.toast('Use a valid llama-quantize type such as Q4_K_M or IQ4_XS', 'warn');
      LMR.byId('quantCustom')?.focus();
      return;
    }
    const useImatrix = !!LMR.byId('quantImatrix')?.checked;
    const calibrationText = (LMR.byId('quantCalibrationText')?.value || '').trim();
    const calibrationPath = (LMR.byId('quantCalibrationPath')?.value || '').trim();
    const outName = (LMR.byId('quantOutName')?.value || '').trim();
    if (useImatrix && !calibrationText && !calibrationPath) {
      LMR.toast('Add calibration text or a calibration file for imatrix', 'warn');
      LMR.byId('quantCalibrationText')?.focus();
      return;
    }
    let sourceModel = null;
    if (S.quantSource === 'model') {
      const sourceId = LMR.byId('quantSourceModel')?.value || '';
      if (!sourceId) {
        LMR.toast('Choose a repo or GGUF source', 'warn');
        return;
      }
      sourceModel = (S.quantOptions?.sources || []).find((m) => m.id === sourceId) || null;
      if (sourceModel && sourceModel.requantize) {
        const ok = await LMR.confirmDialog({
          title: 'Re-quantize an already quantized file?',
          message: '"' + sourceModel.name + '" is ' + (sourceModel.quant || 'already quantized') + '. Re-quantizing to ' + quant + ' will reduce quality.',
          detail: 'llama-quantize supports this with --allow-requantize. For the best result, start from the original HF repo or an F16 GGUF instead.',
          confirmText: 'Re-quantize anyway',
          danger: true,
        });
        if (!ok) return;
      }
    }
    const payload = {
      source_type: S.quantSource,
      quant: quant,
      out_name: outName,
      imatrix: useImatrix,
      calibration_text: calibrationText,
      calibration_path: calibrationPath,
      threads: Number(LMR.byId('quantThreads')?.value || 0),
    };
    if (S.quantSource === 'model') {
      payload.source_model_id = LMR.byId('quantSourceModel')?.value || '';
    } else {
      const repoId = await resolveRepo();
      if (!repoId) return;
      payload.repo_id = repoId;
    }
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span>Starting…';
    }
    try {
      const data = await LMR.post('/api/quantize', payload);
      LMR.toast('Quantization started — it runs in the background', 'success');
      LMR.byId('quantOutName').value = '';
      if (LMR.jobs?.watchJob) LMR.jobs.watchJob(data.job);
      if (LMR.jobs?.refresh) LMR.jobs.refresh();
      setTimeout(refresh, 400);
    } catch (error) {
      const message = LMR.friendlyError(error);
      LMR.toast(message, 'error', 9000);
      if (error.status === 409) LMR.openHfRepo(payload.repo_id);
      else if (message.toLowerCase().includes('toolchain')) installToolchain();
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = LMR.icon('quant') + 'Start quantization';
      }
    }
  }

  function selectSource(modelId) {
    setSourceTab('model');
    const select = LMR.byId('quantSourceModel');
    if (select) {
      select.value = modelId;
      if (select.value !== modelId) {
        LMR.toast('That model is not in the quantize source list. Refresh the page.', 'warn');
      }
    }
    renderQuantGrid();
    renderEstimate();
  }

  LMR.quantize = { refresh, selectSource, _renderJobs: renderQuantJobs };

  function init() {
    LMR.els('#quantSourceTabs button').forEach((btn) => {
      btn.addEventListener('click', () => setSourceTab(btn.dataset.source));
    });
    LMR.byId('quantSourceModel')?.addEventListener('change', () => { renderSources(); renderQuantGrid(); renderEstimate(); });
    LMR.byId('quantCustom')?.addEventListener('input', () => { renderQuantGrid(); renderEstimate(); });
    LMR.byId('quantRepoInput')?.addEventListener('input', scheduleHfCheck);
    LMR.byId('quantImatrix')?.addEventListener('change', (event) => {
      LMR.byId('imatrixOptions')?.classList.toggle('hidden', !event.target.checked);
    });
    LMR.byId('startQuantBtn')?.addEventListener('click', startQuantization);
    LMR.byId('quantRefresh')?.addEventListener('click', refresh);
    LMR.onEvent('job', (data) => {
      if (!data.job || data.job.type !== 'quantize') return;
      clearTimeout(quantRenderTimer);
      quantRenderTimer = setTimeout(renderQuantJobs, 180);
    });
    LMR.onEvent('settings', () => {
      if (S.view === 'quantize') refresh();
    });
  }

  LMR.views = LMR.views || {};
  LMR.views.quantize = { refresh };
  LMR.initQuantize = init;
})();
