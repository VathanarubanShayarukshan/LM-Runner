/* jobs.js — persistent background jobs, progress and controls. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  const watchers = new Map();
  const handledTerminal = new Set();
  let renderTimer = null;

  function activeJobs() {
    return S.jobs.filter((job) => ['queued', 'running', 'paused', 'interrupted'].includes(job.status));
  }

  function isIndeterminate(job) {
    return job.type === 'generation' && ['queued', 'running', 'paused', 'interrupted'].includes(job.status);
  }

  function readyPercent(job) {
    if (isIndeterminate(job)) return null;
    if (job.status === 'done') return 100;
    return LMR.clamp(Number(job.progress || 0), 0, 100);
  }

  function updateBadge() {
    const badge = LMR.byId('jobsBadge');
    const count = activeJobs().length;
    if (badge) {
      badge.textContent = String(count);
      badge.classList.toggle('hidden', count === 0);
    }
    const sideJobs = LMR.byId('sideJobs');
    if (sideJobs) sideJobs.textContent = String(count);
  }

  function renderJobCard(job) {
    const status = LMR.statusClass(job.status);
    const pct = readyPercent(job);
    const meta = job.result_meta || {};
    const actions = [];
    if (job.status === 'running' || job.status === 'queued') {
      actions.push('<button class="btn tiny" data-job-action="pause" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('pause') + 'Pause</button>');
      actions.push('<button class="btn tiny danger-ghost" data-job-action="cancel" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('stop') + 'Stop</button>');
    } else if (['paused', 'interrupted', 'error'].includes(job.status)) {
      actions.push('<button class="btn tiny primary" data-job-action="resume" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('play') + 'Resume</button>');
      actions.push('<button class="btn tiny danger-ghost" data-job-action="cancel" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('stop') + 'Cancel</button>');
    }
    if (['done', 'canceled'].includes(job.status) || (job.status === 'error' && !['generation'].includes(job.type))) {
      actions.push('<button class="btn tiny danger-ghost" data-job-action="delete" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('trash') + 'Delete</button>');
    }
    if (job.payload && job.payload.chat_id && job.status === 'done') {
      actions.push('<button class="btn tiny primary" data-job-action="open-chat" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('chat') + 'Open chat</button>');
    } else if (job.result_meta && job.result_meta.model_id && job.status === 'done') {
      actions.push('<button class="btn tiny primary" data-job-action="open-model" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('play') + 'Use model</button>');
    }
    actions.push('<button class="btn tiny ghost" data-job-action="details" data-id="' + LMR.attr(job.id) + '">' + LMR.icon('info') + 'Details</button>');
    const chips = [];
    if (job.payload && job.payload.quant) chips.push('<span class="badge quant">' + LMR.esc(job.payload.quant) + '</span>');
    if (job.payload && job.payload.mode) chips.push('<span class="badge">' + LMR.esc(job.payload.mode) + '</span>');
    if (job.result_meta && job.result_meta.tokens) chips.push('<span class="badge">' + job.result_meta.tokens + ' tokens</span>');
    if (job.result_meta && job.result_meta.steps) chips.push('<span class="badge">' + job.result_meta.steps + ' tool steps</span>');
    return '<div class="job-card ' + status + '" data-job-card="' + LMR.attr(job.id) + '">' +
      '<div class="job-top">' +
        '<span class="job-type-ico">' + LMR.icon(LMR.jobIcon(job.type)) + '</span>' +
        '<span class="job-title">' + LMR.esc(job.title || job.type) + '</span>' +
        '<span class="job-status ' + status + '">' + LMR.statusLabel(job.status) + '</span>' +
      '</div>' +
      '<div class="job-msg">' + LMR.esc((job.status === 'error' ? job.error : job.message) || 'Waiting…') + '</div>' +
      (chips.length ? '<div class="job-chips">' + chips.join('') + '</div>' : '') +
      '<div class="job-bottom">' + LMR.progressHtml(pct) +
        '<span class="job-progress-num">' + (pct === null ? 'live' : pct.toFixed(0) + '%') + '</span></div>' +
      '<div class="job-bottom"><span class="hint">' + LMR.esc(job.type) + ' · ' + LMR.esc(LMR.fmtDate(job.updated_at || job.created_at, true)) + '</span>' +
        '<div class="job-actions">' + actions.join('') + '</div></div>' +
    '</div>';
  }

  function filteredJobs() {
    return S.jobs.filter((job) => {
      if (S.jobFilter.status && job.status !== S.jobFilter.status) {
        if (S.jobFilter.status === 'done' && job.status !== 'done') return false;
        if (S.jobFilter.status !== 'done' && job.status !== S.jobFilter.status) return false;
      }
      if (S.jobFilter.type && job.type !== S.jobFilter.type) return false;
      return true;
    });
  }

  function render() {
    const root = LMR.byId('jobsList');
    if (!root) return;
    const jobs = filteredJobs();
    if (!jobs.length) {
      root.innerHTML = LMR.emptyState('jobs', 'No jobs to show',
        S.jobs.length ? 'Try a different filter.' : 'Downloads, conversions, quantizations and chat responses appear here.');
      return;
    }
    root.innerHTML = jobs.map(renderJobCard).join('');
  }

  function scheduleRender() {
    updateBadge();
    if (S.view !== 'jobs') {
      // The quantize panel has its own compact job list.
      if (S.view === 'quantize' && LMR.quantize?.refresh) {
        clearTimeout(renderTimer);
        renderTimer = setTimeout(() => {
          if (LMR.quantize?._renderJobs) LMR.quantize._renderJobs();
        }, 250);
      }
      return;
    }
    clearTimeout(renderTimer);
    renderTimer = setTimeout(render, 180);
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/jobs?limit=100');
      S.jobs = data.jobs || [];
    } catch (error) {
      console.warn('Job refresh failed', error);
      return;
    }
    render();
    updateBadge();
  }

  function mergeJob(job) {
    const idx = S.jobs.findIndex((item) => item.id === job.id);
    if (idx >= 0) S.jobs[idx] = Object.assign({}, S.jobs[idx], job);
    else S.jobs.unshift(job);
    S.jobs.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
  }

  function updateWatchers(job) {
    const watcher = watchers.get(job.id);
    if (!watcher) return;
    const pct = readyPercent(job);
    const indeterminate = pct === null;
    if (watcher.msg) watcher.msg.textContent = (job.status === 'error' ? job.error : job.message) || LMR.statusLabel(job.status);
    if (watcher.bar) {
      const wrap = watcher.bar.parentElement;
      if (wrap) wrap.classList.toggle('indeterminate', indeterminate);
      if (indeterminate) watcher.bar.style.width = '';
      else watcher.bar.style.width = pct.toFixed(1) + '%';
    }
    if (watcher.status) {
      watcher.status.textContent = LMR.statusLabel(job.status);
      watcher.status.className = 'job-status ' + LMR.statusClass(job.status);
    }
    if (watcher.pauseBtn) watcher.pauseBtn.classList.toggle('hidden', !(job.status === 'running' || job.status === 'queued'));
    if (watcher.resumeBtn) watcher.resumeBtn.classList.toggle('hidden', !['paused', 'interrupted', 'error'].includes(job.status));
    if (watcher.stopBtn) watcher.stopBtn.classList.toggle('hidden', !['running', 'queued', 'paused'].includes(job.status));
    if (watcher.errorBox && job.status === 'error') {
      watcher.errorBox.classList.remove('hidden');
      watcher.errorBox.textContent = job.error || job.message || 'Job failed';
    }
    if (job.status === 'done') {
      if (watcher.doneBox) {
        watcher.doneBox.classList.remove('hidden');
        watcher.doneBox.textContent = 'Completed' + (job.result && job.result.model_name ? ' · ' + job.result.model_name : '');
      }
      if (watcher.spinner) watcher.spinner.style.display = 'none';
      if (watcher.closeBtn) watcher.closeBtn.textContent = 'Close';
    }
  }

  async function watchJob(initialJob) {
    if (!initialJob) return;
    let job = initialJob;
    const handle = LMR.openModal({
      title: job.title || 'Background job',
      subtitle: 'This runs on the server even if you close the window.',
      body:
        '<div class="job-watch">' +
          '<div class="gen-row"><span class="spinner"></span><span class="gen-text" id="watchJobMsg">' + LMR.esc(job.message || 'Starting…') + '</span>' +
            '<span class="job-status ' + LMR.statusClass(job.status) + '" id="watchJobStatus">' + LMR.statusLabel(job.status) + '</span></div>' +
          '<div class="bar" style="margin-top:8px"><div class="bar-fill" id="watchJobBar" style="width:' + (job.type === 'generation' && ['queued', 'running', 'paused', 'interrupted'].includes(job.status) ? '' : LMR.clamp(Number(job.progress || 0), 0, 100) + '%') + '"></div></div>' +
          '<div id="watchJobDone" class="notice info hidden" style="margin-top:12px"></div>' +
          '<div id="watchJobError" class="notice error hidden" style="margin-top:12px"></div>' +
          '<div class="notice small">' + LMR.icon('info') + '<span>You can close this dialog. The job keeps running and progress stays visible in Jobs.</span></div>' +
        '</div>',
      footer:
        '<button class="btn" data-act="view-jobs">' + LMR.icon('jobs') + 'View all jobs</button>' +
        '<button class="btn" data-act="pause">' + LMR.icon('pause') + 'Pause</button>' +
        '<button class="btn primary hidden" data-act="resume">' + LMR.icon('play') + 'Resume</button>' +
        '<button class="btn danger-ghost" data-act="stop">' + LMR.icon('stop') + 'Stop</button>' +
        '<button class="btn primary" data-act="close">Close</button>',
      onClose() {
        watchers.delete(job.id);
      },
    });
    const watcher = {
      handle,
      msg: handle.body.querySelector('#watchJobMsg'),
      status: handle.body.querySelector('#watchJobStatus'),
      bar: handle.body.querySelector('#watchJobBar'),
      doneBox: handle.body.querySelector('#watchJobDone'),
      errorBox: handle.body.querySelector('#watchJobError'),
      spinner: handle.body.querySelector('.spinner'),
      pauseBtn: handle.foot.querySelector('[data-act="pause"]'),
      resumeBtn: handle.foot.querySelector('[data-act="resume"]'),
      stopBtn: handle.foot.querySelector('[data-act="stop"]'),
      closeBtn: handle.foot.querySelector('[data-act="close"]'),
    };
    watchers.set(job.id, watcher);
    updateWatchers(job);
    handle.foot.querySelector('[data-act="close"]').addEventListener('click', () => handle.close());
    handle.foot.querySelector('[data-act="view-jobs"]').addEventListener('click', () => {
      handle.close();
      LMR.showView('jobs');
    });
    const act = async (action) => {
      try {
        if (action === 'pause') await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/pause');
        else if (action === 'resume') await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/resume');
        else if (action === 'stop') await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/cancel');
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    };
    watcher.pauseBtn.addEventListener('click', () => act('pause'));
    watcher.resumeBtn.addEventListener('click', () => act('resume'));
    watcher.stopBtn.addEventListener('click', () => act('stop'));
    // Fetch the freshest copy in case the event arrived before this modal opened.
    try {
      const data = await LMR.get('/api/jobs/' + encodeURIComponent(job.id));
      job = data.job;
      updateWatchers(job);
    } catch (_err) { /* keep initial */ }
  }
  LMR.jobs = { refresh, watchJob, openDetails: openJobDetails };

  async function jobAction(action, id) {
    const job = S.jobs.find((item) => item.id === id);
    try {
      if (action === 'pause') {
        await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/pause');
      } else if (action === 'resume') {
        await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/resume');
        LMR.toast('Job resumed', 'success');
      } else if (action === 'cancel') {
        await LMR.post('/api/jobs/' + encodeURIComponent(id) + '/cancel');
        LMR.toast('Job canceled', 'info');
      } else if (action === 'delete') {
        await LMR.del('/api/jobs/' + encodeURIComponent(id));
        S.jobs = S.jobs.filter((item) => item.id !== id);
        render();
        updateBadge();
      } else if (action === 'open-chat' && job && job.payload && job.payload.chat_id) {
        LMR.showView('chat');
        await LMR.chat.openChat(job.payload.chat_id);
      } else if (action === 'open-model' && job && job.result_meta && job.result_meta.model_id) {
        await LMR.models.refresh();
        if (LMR.chat?.startWithModel) LMR.chat.startWithModel(job.result_meta.model_id);
      } else if (action === 'details') {
        openJobDetails(id);
      }
      if (['pause', 'resume', 'cancel'].includes(action)) setTimeout(refresh, 250);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function openJobDetails(id) {
    const handle = LMR.openModal({
      title: 'Job details',
      size: 'wide',
      body: '<div class="search-loading"><span class="spinner"></span>Loading…</div>',
      footer: '<button class="btn primary" data-act="close">Close</button>',
    });
    handle.foot.querySelector('[data-act="close"]').addEventListener('click', () => handle.close());
    try {
      const data = await LMR.get('/api/jobs/' + encodeURIComponent(id));
      let logs = [];
      try {
        const logData = await LMR.get('/api/jobs/' + encodeURIComponent(id) + '/logs?limit=400');
        logs = logData.lines || [];
      } catch (_err) { logs = []; }
      const job = data.job;
      const raw = data.raw || {};
      const result = job.result || {};
      const payload = raw.payload || {};
      const safePayload = Object.assign({}, payload);
      ['messages', 'options'].forEach((key) => { if (safePayload[key]) safePayload[key] = '…'; });
      handle.body.innerHTML =
        '<div class="verdict-grid">' +
          '<div class="verdict-stat"><div class="vs-label">Type</div><div class="vs-value">' + LMR.esc(job.type) + '</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Status</div><div class="vs-value">' + LMR.esc(LMR.statusLabel(job.status)) + '</div></div>' +
          '<div class="verdict-stat"><div class="vs-label">Progress</div><div class="vs-value">' + (isIndeterminate(job) ? 'live tokens' : LMR.clamp(Number(job.progress || 0), 0, 100).toFixed(0) + '%') + '</div></div>' +
        '</div>' +
        (job.error ? '<div class="notice error" style="margin-top:12px">' + LMR.icon('warning') + '<span>' + LMR.esc(job.error) + '</span></div>' : '') +
        '<p class="modal-text" style="margin-top:12px">' + LMR.esc(job.message || '') + '</p>' +
        '<h2 style="margin-top:16px">Job log</h2>' +
        (logs.length
          ? '<pre class="code-block job-log" id="jobLogBlock" style="margin-top:8px;max-height:320px">' + LMR.esc(logs.join('\n')) + '</pre>' +
            '<div style="margin-top:8px"><button class="btn tiny" data-act="copy-log">' + LMR.icon('copy') + 'Copy log</button></div>'
          : '<p class="hint" style="margin-top:8px">No log lines were recorded for this job.</p>') +
        '<h2 style="margin-top:16px">Result</h2>' +
        '<pre class="code-block" style="margin-top:8px;max-height:280px">' + LMR.esc(JSON.stringify(result, null, 2)) + '</pre>' +
        '<h2 style="margin-top:16px">Payload</h2>' +
        '<pre class="code-block" style="margin-top:8px;max-height:220px">' + LMR.esc(JSON.stringify(safePayload, null, 2)) + '</pre>' +
        '<p class="hint" style="margin-top:10px">Created ' + LMR.esc(LMR.fmtDate(job.created_at)) + ' · Updated ' + LMR.esc(LMR.fmtDate(job.updated_at)) + '</p>';
      handle.body.querySelector('[data-act="copy-log"]')?.addEventListener('click', () => {
        LMR.copyText(logs.join('\n'));
        LMR.toast('Job log copied', 'success', 2500);
      });
    } catch (error) {
      handle.body.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
    }
  }

  function sideEffects(job) {
    if (!job) return;
    const key = job.id + ':' + job.status + ':' + (job.updated_at || '');
    if (handledTerminal.has(key)) return;
    if (!['done', 'error', 'canceled'].includes(job.status)) return;
    handledTerminal.add(key);
    if (['download', 'import', 'quantize', 'backend_install', 'toolchain_install'].includes(job.type)) {
      setTimeout(() => {
        if (LMR.models?.refresh) LMR.models.refresh();
        if (job.type === 'quantize' && LMR.quantize?.refresh) LMR.quantize.refresh();
        if (job.type === 'toolchain_install' && LMR.quantize?.refresh) LMR.quantize.refresh();
      }, 400);
    }
    if (job.type === 'download' && job.status === 'done') {
      LMR.notify({
        title: 'Download finished',
        message: (job.result && job.result.model_name ? job.result.model_name + ' is ready to use.' : 'The model download completed.'),
        kind: 'success', category: 'job', view: 'jobs', jobId: job.id,
      });
    } else if (job.type === 'quantize' && job.status === 'done') {
      LMR.notify({
        title: 'Quantization finished',
        message: (job.result && job.result.quant ? job.result.quant + ' model is ready.' : 'The quantized model is ready.'),
        kind: 'success', category: 'job', view: 'jobs', jobId: job.id,
      });
    } else if (job.type === 'backend_install' && job.status === 'done') {
      LMR.notify({ title: 'llama.cpp backend installed', message: 'The backend is ready to load models.', kind: 'success', category: 'job', view: 'jobs', jobId: job.id });
    } else if (job.type === 'toolchain_install' && job.status === 'done') {
      LMR.notify({ title: 'Quantizer toolchain ready', message: 'HF to GGUF conversion is available.', kind: 'success', category: 'job', view: 'jobs', jobId: job.id });
    } else if (job.status === 'error' && job.type !== 'generation') {
      LMR.notify({
        title: (job.title || LMR.titleCase(job.type)) + ' failed',
        message: job.error || job.message || 'Unknown error',
        kind: 'error', category: 'job', view: 'jobs', jobId: job.id,
      });
    }
  }

  LMR.onEvent('job', (data) => {
    if (!data.job) return;
    mergeJob(data.job);
    updateWatchers(data.job);
    sideEffects(data.job);
    scheduleRender();
    if (LMR.quantize?.refresh && data.job.type === 'quantize' && ['done', 'error', 'canceled'].includes(data.job.status)) {
      setTimeout(() => LMR.quantize.refresh(), 350);
    }
  });

  function init() {
    LMR.byId('jobsRefresh')?.addEventListener('click', refresh);
    LMR.els('#jobStatusFilter button').forEach((btn) => {
      btn.addEventListener('click', () => {
        S.jobFilter.status = btn.dataset.status || '';
        LMR.els('#jobStatusFilter button').forEach((item) => item.classList.toggle('active', item === btn));
        render();
      });
    });
    LMR.byId('jobTypeFilter')?.addEventListener('change', (event) => {
      S.jobFilter.type = event.target.value;
      render();
    });
    LMR.byId('jobsList')?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-job-action]');
      if (!btn) return;
      jobAction(btn.dataset.jobAction, btn.dataset.id);
    });
    LMR.onEvent('server', (data) => {
      if (data.status === 'started') refresh();
    });
  }

  LMR.views = LMR.views || {};
  LMR.views.jobs = { refresh };
  LMR.initJobs = init;
})();
