/* chat.js — chat list, streaming, pause/resume, model picker, RAG + skills. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  const chatState = {
    watch: null,
    pickerSignature: '',
    renderTimer: null,
    lastChatRefresh: 0,
  };

  function currentChat() {
    return S.chats.find((c) => c.id === S.currentChatId) || S.currentChat;
  }

  function modelRefFromId(id) {
    if (!id) return '';
    if (id.startsWith('local:') || id.startsWith('ext:')) return id;
    return 'local:' + id;
  }

  function escapeAttr(value) {
    return LMR.attr(value);
  }

  function shortModelName(ref) {
    if (!ref) return 'No model';
    if (ref.startsWith('ext:')) {
      const parts = ref.split(':');
      return parts.slice(2).join(':') || parts[1] || 'External';
    }
    const id = ref.startsWith('local:') ? ref.slice(6) : ref;
    const model = S.models.find((m) => m.id === id);
    return model ? model.name : id || 'Local model';
  }

  // -------------------------------------------------------------- chat list
  function renderChatList() {
    const root = LMR.byId('chatList');
    if (!root) return;
    const query = (S.chatFilter || '').toLowerCase();
    const scoped = S.chats.filter((chat) => !S.currentProjectId || chat.project_id === S.currentProjectId);
    const chats = scoped.filter((chat) => {
      if (!query) return true;
      return (chat.title || '').toLowerCase().includes(query) || (chat.preview || '').toLowerCase().includes(query);
    });
    if (!chats.length) {
      root.innerHTML = '<div class="side-empty">' +
        (S.currentProjectId
          ? (query ? 'No chats match your search in this project.' : 'No chats in this project yet.<br>Send a message to start one.')
          : (S.chats.length ? 'No chats match your search.' : 'No chats yet.<br>Start a conversation to see it here.')) +
      '</div>';
      return;
    }
    root.innerHTML = chats.map((chat) => {
      const active = chat.active_job;
      const working = active && (active.status === 'queued' || active.status === 'running');
      const paused = active && (active.status === 'paused' || active.status === 'interrupted');
      const project = chat.project_id ? S.projects.find((item) => item.id === chat.project_id) : null;
      return '<div class="chat-item' + (chat.id === S.currentChatId ? ' active' : '') + '" data-chat-id="' + escapeAttr(chat.id) + '">' +
        '<div class="ci-title">' + LMR.esc(chat.title || 'New chat') + '</div>' +
        '<div class="ci-preview">' + LMR.esc((chat.preview || 'No messages yet').slice(0, 120)) + '</div>' +
        '<div class="ci-meta">' +
          '<span>' + LMR.esc(LMR.fmtDate(chat.updated_at, true)) + '</span>' +
          (project && !S.currentProjectId ? '<span>· ' + LMR.esc(project.name) + '</span>' : '') +
          (chat.model ? '<span>· ' + LMR.esc(shortModelName(chat.model)) + '</span>' : '') +
          (working ? '<span class="ci-working" title="Generating"></span>' : '') +
          (paused ? '<span class="badge" style="padding:0 4px">paused</span>' : '') +
        '</div>' +
        '<button class="icon-btn ci-del" title="Delete chat" data-chat-delete="' + escapeAttr(chat.id) + '">' + LMR.icon('trash') + '</button>' +
      '</div>';
    }).join('');
    root.querySelectorAll('[data-chat-id]').forEach((item) => {
      item.addEventListener('click', (event) => {
        if (event.target.closest('[data-chat-delete]')) return;
        openChat(item.dataset.chatId);
      });
    });
    root.querySelectorAll('[data-chat-delete]').forEach((btn) => {
      btn.addEventListener('click', (event) => {
        event.stopPropagation();
        deleteChat(btn.dataset.chatDelete);
      });
    });
    const sideJobs = LMR.byId('sideJobs');
    if (sideJobs) sideJobs.textContent = String(S.jobs.filter((j) => ['queued', 'running', 'paused'].includes(j.status)).length);
  }

  async function refreshChats() {
    try {
      const data = await LMR.get('/api/chats');
      S.chats = data.chats || [];
      renderChatList();
      if (S.currentChatId) {
        const updated = S.chats.find((c) => c.id === S.currentChatId);
        if (updated) S.currentChat = updated;
      }
    } catch (error) {
      console.warn('Chat list refresh failed', error);
    }
  }

  // ---------------------------------------------------------------- messages
  function agentStepsHtml(steps) {
    if (!steps || !steps.length) return '';
    return '<div class="agent-steps">' + steps.map((step) => {
      const status = step.status || 'running';
      const args = step.arguments ? JSON.stringify(step.arguments) : '';
      return '<div class="agent-step ' + (status === 'done' ? 'done' : status === 'error' ? 'error' : 'running') + '">' +
        '<span class="tool-ico">' + LMR.icon('zap') + '</span>' +
        '<div><span class="as-name">' + LMR.esc(step.tool || 'tool') + '</span> ' +
          (args && args !== '{}' ? '<span class="as-args">' + LMR.esc(args.length > 180 ? args.slice(0, 180) + '…' : args) + '</span>' : '') +
          (step.result ? '<div class="as-args" style="margin-top:3px">' + LMR.esc(String(step.result).slice(0, 260)) + '</div>' : '') +
        '</div>' +
        '<span class="as-status">' + (status === 'done' ? (step.elapsed ? step.elapsed + 's' : 'done') : status === 'error' ? 'failed' : 'running…') + '</span>' +
      '</div>';
    }).join('') + '</div>';
  }

  function metaPills(meta) {
    meta = meta || {};
    const usage = meta.usage || {};
    const pills = [];
    if (meta.status && meta.status !== 'done') {
      const label = LMR.statusLabel(meta.status);
      const cls = meta.status === 'error' ? 'err' : meta.status === 'paused' || meta.status === 'interrupted' ? 'warn' : '';
      pills.push('<span class="pill ' + cls + '">' + LMR.esc(label) + '</span>');
    }
    if (usage.completion_tokens) pills.push('<span class="pill">' + usage.completion_tokens + ' tokens</span>');
    if (meta.model) pills.push('<span class="pill">' + LMR.esc(shortModelName(meta.model)) + '</span>');
    return pills.join('');
  }

  function sourcesHtml(meta) {
    const rag = (meta && meta.rag_sources) || [];
    const web = (meta && meta.web_sources) || [];
    let html = '';
    if (rag.length) {
      html += '<div class="sources"><span class="pill" style="align-self:center">Knowledge</span>' +
        rag.slice(0, 6).map((source) =>
          '<span class="source-link" title="' + escapeAttr(source.document || '') + '">' + LMR.icon('book') +
            '<span>' + LMR.esc(source.document || 'source') + ' · #' + (Number(source.chunk || 0) + 1) + '</span></span>'
        ).join('') + '</div>';
    }
    if (web.length) {
      html += '<div class="sources"><span class="pill" style="align-self:center">Web</span>' +
        web.slice(0, 6).map((source) => {
          const url = source.url || source.href || '';
          return '<a class="source-link" href="' + escapeAttr(url) + '" target="_blank" rel="noopener noreferrer" title="' + escapeAttr(url) + '">' +
            LMR.icon('external') + '<span>' + LMR.esc(source.title || url || 'source') + '</span></a>';
        }).join('') + '</div>';
    }
    return html;
  }

  function attachmentsHtml(items) {
    return '<div class="msg-attachments">' + (items || []).map((item) => {
      let href = '/api/attachments/' + encodeURIComponent(item.id) + '/download';
      if (S.apiKey) href += '?key=' + encodeURIComponent(S.apiKey);
      return '<a class="attach-chip" href="' + escapeAttr(href) + '" target="_blank" rel="noopener noreferrer" title="Open ' + escapeAttr(item.name || 'file') + '">' +
        LMR.icon('paperclip') + '<span>' + LMR.esc(item.name || 'file') + '</span>' +
        (item.size ? '<small>' + LMR.fmtBytes(item.size) + '</small>' : '') +
      '</a>';
    }).join('') + '</div>';
  }

  // ------------------------------------------------------------- attachments
  function renderAttachments() {
    const wrap = LMR.byId('attachChips');
    if (!wrap) return;
    const items = S.pendingAttachments || [];
    wrap.classList.toggle('hidden', !items.length);
    wrap.innerHTML = items.map((item) => {
      const key = item.localId || item.id || '';
      return '<span class="attach-chip' + (item.uploading ? ' uploading' : '') + '">' +
        LMR.icon('paperclip') +
        '<span>' + LMR.esc(item.name || 'file') + '</span>' +
        (item.uploading ? '<small>uploading…</small>' : item.size ? '<small>' + LMR.fmtBytes(item.size) + '</small>' : '') +
        '<button class="attach-remove" data-attach-remove="' + escapeAttr(key) + '" title="Remove attachment">' + LMR.icon('close') + '</button>' +
      '</span>';
    }).join('');
  }

  async function uploadAttachments(files) {
    const list = Array.from(files || []).filter(Boolean);
    if (!list.length) return;
    const stamp = Date.now().toString(36);
    const entries = list.map((file, index) => ({
      localId: 'local_' + stamp + '_' + index,
      id: '',
      name: file.name,
      size: file.size,
      uploading: true,
      file,
    }));
    S.pendingAttachments.push(...entries);
    renderAttachments();
    for (const entry of entries) {
      const form = new FormData();
      form.append('files', entry.file, entry.name);
      try {
        const data = await LMR.api('/api/attachments', { method: 'POST', body: form });
        const saved = (data.attachments || [])[0];
        if (!saved || !saved.id) throw new Error('The server did not return an attachment id');
        entry.id = saved.id;
        entry.name = saved.name || entry.name;
        entry.size = saved.size || entry.size;
        entry.chars = saved.chars;
        entry.kind = saved.kind;
        entry.uploading = false;
        entry.localId = saved.id;
      } catch (error) {
        S.pendingAttachments = S.pendingAttachments.filter((item) => item !== entry);
        LMR.toast('Could not attach ' + entry.name + ': ' + LMR.friendlyError(error), 'error', 7000);
      }
      renderAttachments();
    }
    const input = LMR.byId('attachInput');
    if (input) input.value = '';
  }

  function removeAttachment(key) {
    const item = (S.pendingAttachments || []).find((entry) => (entry.localId || entry.id) === key);
    if (!item) return;
    S.pendingAttachments = S.pendingAttachments.filter((entry) => entry !== item);
    if (item.id) LMR.del('/api/attachments/' + encodeURIComponent(item.id)).catch(() => {});
    renderAttachments();
  }

  function messageHtml(message, streaming) {
    const role = message.role === 'user' ? 'user' : 'assistant';
    const meta = message.meta || {};
    const isStreaming = streaming && (meta.status === 'queued' || meta.status === 'running' || meta.status === 'streaming');
    const content = message.content || '';
    const reasoning = meta.reasoning || '';
    const steps = meta.steps || [];
    const tools = steps.length ? agentStepsHtml(steps) : '';
    const attachments = (meta.attachments || []).length ? attachmentsHtml(meta.attachments) : '';
    const body = isStreaming
      ? '<div class="md stream-text">' + (content ? LMR.md(content) : '<span class="muted">Thinking…</span>') + '</div>'
      : '<div class="md">' + (role === 'user' ? LMR.esc(content) : LMR.md(content) || '<span class="muted">(no content)</span>') + '</div>';
    const reasoningHtml = reasoning
      ? '<details class="reasoning"' + (isStreaming ? ' open' : '') + '><summary>Reasoning</summary><div class="reasoning-body">' + LMR.esc(reasoning) + '</div></details>'
      : '';
    const actions = role === 'assistant'
      ? '<div class="msg-actions">' +
          '<button class="btn tiny ghost" data-msg-copy="' + escapeAttr(message.id) + '">' + LMR.icon('copy') + 'Copy</button>' +
        '</div>'
      : '';
    return '<article class="msg ' + role + '" data-message-id="' + escapeAttr(message.id) + '">' +
      '<div class="msg-avatar">' + (role === 'assistant' ? LMR.icon('zap') : 'YOU') + '</div>' +
      '<div class="msg-body">' +
        '<div class="msg-role">' + (role === 'assistant' ? 'LM Runner' : 'You') +
          '<span class="msg-time">' + LMR.fmtTime(message.created_at) + '</span>' +
          (meta.model ? '<span class="tag">' + LMR.esc(shortModelName(meta.model)) + '</span>' : '') +
        '</div>' +
        tools + reasoningHtml + attachments + '<div class="bubble">' + body + '</div>' +
        '<div class="msg-meta">' + metaPills(meta) + '</div>' +
        '<div class="msg-sources">' + sourcesHtml(meta) + '</div>' +
        actions +
      '</div>' +
    '</article>';
  }

  function chatEmptyHtml() {
    return '<div class="chat-empty">' +
      '<div class="empty-mark">' + LMR.icon('zap') + '</div>' +
      '<h2>What can I help you build?</h2>' +
      '<p>Run a local GGUF model privately, research with web search, or use your own documents with the knowledge base. Tamil and English both work.</p>' +
      '<div class="starter-grid">' +
        '<button class="starter" data-starter="Explain how quantization works in simple terms. Compare Q3_K_M, Q4_K_M and Q8_0.">' + LMR.icon('zap') +
          '<span>Explain quantization<small>Simple comparison of GGUF bit widths</small></span></button>' +
        '<button class="starter" data-starter="Write a short, friendly Tamil paragraph about running AI models privately on a laptop.">' + LMR.icon('spark') +
          '<span>Write in Tamil<small>Natural Tamil, technical terms in English</small></span></button>' +
        '<button class="starter" data-starter="Review this Python function for bugs and suggest a faster version:\n\n```python\ndef total(items):\n    total = 0\n    for item in items:\n        total += item\n    return total\n```">' + LMR.icon('api') +
          '<span>Review code<small>Find bugs and suggest improvements</small></span></button>' +
        '<button class="starter" data-starter="Search the web for the latest llama.cpp release and summarize what changed. Cite your sources.">' + LMR.icon('search') +
          '<span>Research with web<small>Search online and cite the sources</small></span></button>' +
      '</div>' +
    '</div>';
  }

  function renderMessages(keepScroll) {
    const root = LMR.byId('messages');
    if (!root) return;
    if (!S.messages.length) {
      root.innerHTML = chatEmptyHtml();
      root.querySelectorAll('[data-starter]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const input = LMR.byId('chatInput');
          if (input) {
            input.value = btn.dataset.starter;
            autoSize();
            input.focus();
          }
        });
      });
      return;
    }
    const stream = S.activeJob && ['queued', 'running', 'paused', 'interrupted'].includes(S.activeJob.status);
    root.innerHTML = S.messages.map((message) => messageHtml(message, stream)).join('');
    root.querySelectorAll('[data-msg-copy]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const message = S.messages.find((m) => m.id === btn.dataset.msgCopy);
        if (message) LMR.copyText(message.content || '');
      });
    });
    if (!keepScroll) scrollToBottom(true);
  }

  function scrollToBottom(force) {
    const scroller = LMR.byId('chatScroll');
    if (!scroller) return;
    if (!force) {
      const distance = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      if (distance > 220) return;
    }
    requestAnimationFrame(() => {
      scroller.scrollTop = scroller.scrollHeight + 200;
    });
  }

  function chatHead() {
    const chat = currentChat();
    const title = LMR.byId('chatTitle');
    const sub = LMR.byId('chatSub');
    if (title) title.textContent = chat ? chat.title || 'New chat' : 'New chat';
    if (sub) {
      const model = S.selectedModel || (chat && chat.model) || '';
      const bits = [];
      if (S.currentProject) bits.push(S.currentProject.name);
      bits.push(model ? shortModelName(model) : 'No model selected');
      if (S.agent) bits.push('agent');
      if (S.web) bits.push('web');
      if (S.ragKbIds.length) bits.push(S.ragKbIds.length + ' knowledge');
      sub.textContent = bits.join(' · ');
    }
    LMR.projects?.render?.();
  }

  function renderChat() {
    chatHead();
    renderMessages();
    renderGenerationUI();
    renderMenuCounts();
    updateToggles();
    const picker = LMR.byId('chatModelSelect');
    if (picker) {
      const desired = modelRefFromId((currentChat() && currentChat().model) || S.selectedModel);
      if (desired && Array.from(picker.options).some((o) => o.value === desired)) picker.value = desired;
    }
    updateChatSubModel();
  }

  function updateChatSubModel() {
    const picker = LMR.byId('chatModelSelect');
    if (picker && picker.value) {
      S.selectedModel = picker.value;
      LMR.storeToggle('lmr_model', picker.value);
    }
    chatHead();
  }

  async function openChat(chatId, options) {
    const opts = options || {};
    if (!chatId) {
      newChat();
      return;
    }
    try {
      const data = await LMR.get('/api/chats/' + encodeURIComponent(chatId));
      S.currentChatId = chatId;
      S.currentChat = data.chat;
      S.messages = data.messages || [];
      S.activeJob = data.active_job || null;
      if (data.chat) {
        const pid = data.chat.project_id || '';
        if (pid !== S.currentProjectId) {
          S.currentProjectId = pid;
          S.currentProject = pid ? S.projects.find((project) => project.id === pid) || null : null;
          try {
            if (pid) localStorage.setItem('lmr_project', pid);
            else localStorage.removeItem('lmr_project');
          } catch (_err) { /* ignore */ }
          LMR.projects?.render?.();
        }
      }
      if (data.chat && data.chat.model) {
        S.selectedModel = data.chat.model;
        LMR.storeToggle('lmr_model', data.chat.model);
      }
      chatState.watch = null;
      if (S.activeJob && S.activeJob.payload && S.activeJob.payload.assistant_message_id) {
        const message = S.messages.find((m) => m.id === S.activeJob.payload.assistant_message_id);
        if (message && ['queued', 'running'].includes(S.activeJob.status)) {
          chatState.watch = {
            jobId: S.activeJob.id,
            chatId,
            messageId: message.id,
            content: message.content || (S.activeJob.result && S.activeJob.result.content) || '',
            reasoning: message.meta?.reasoning || '',
            steps: message.meta?.steps || [],
            dirty: false,
          };
        }
      }
      renderChat();
      if (!opts.quiet) scrollToBottom(true);
      renderChatList();
      updateActiveJobUI(S.activeJob);
      if (S.activeJob && (S.activeJob.status === 'running' || S.activeJob.status === 'queued')) {
        // Token stream may have started before this page opened; show a clear message.
        const text = LMR.byId('genText');
        if (text && !S.activeJob.message) text.textContent = 'Generating…';
      }
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
      if (error.status === 404) newChat();
    }
  }

  function newChat() {
    S.currentChatId = null;
    S.currentChat = null;
    S.messages = [];
    S.activeJob = null;
    S.pendingAttachments = [];
    renderAttachments();
    chatState.watch = null;
    const search = LMR.byId('chatSearch');
    if (search) search.value = '';
    S.chatFilter = '';
    renderChat();
    renderChatList();
    setGenerationUI(null);
    setTimeout(() => LMR.byId('chatInput')?.focus(), 80);
  }
  LMR.newChat = newChat;

  async function deleteChat(chatId) {
    const chat = S.chats.find((c) => c.id === chatId);
    const ok = await LMR.confirmDialog({
      title: 'Delete chat',
      message: 'Delete “' + ((chat && chat.title) || 'this chat') + '” and all of its messages?',
      detail: 'An active generation in this chat will be stopped. This cannot be undone.',
      confirmText: 'Delete chat',
      danger: true,
    });
    if (!ok) return;
    try {
      await LMR.del('/api/chats/' + encodeURIComponent(chatId));
      if (S.currentChatId === chatId) newChat();
      await refreshChats();
      LMR.toast('Chat deleted', 'success');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  // ------------------------------------------------------------- model picker
  function refreshModelPicker() {
    const picker = LMR.byId('chatModelSelect');
    if (!picker) return;
    const providers = (S.settings && S.settings.providers) || [];
    const locals = S.models.filter((m) => m.format === 'gguf');
    const options = ['<option value="">Choose a model…</option>'];
    if (locals.length) {
      options.push('<optgroup label="Local GGUF">' + locals.map((m) =>
        '<option value="local:' + escapeAttr(m.id) + '"' + (m.loaded ? ' data-loaded="1"' : '') + '>' +
          LMR.esc(m.name) + (m.quant ? ' · ' + LMR.esc(m.quant) : '') + (m.loaded ? ' · loaded' : '') +
        '</option>'
      ).join('') + '</optgroup>');
    }
    providers.forEach((provider) => {
      const models = Array.isArray(provider.models) ? provider.models : [];
      if (!models.length) return;
      options.push('<optgroup label="' + escapeAttr(provider.name || provider.id) + '">' + models.map((model) => {
        const name = typeof model === 'string' ? model : model.id || model.name || '';
        return '<option value="ext:' + escapeAttr(provider.id) + ':' + escapeAttr(name) + '">' + LMR.esc(name) + '</option>';
      }).join('') + '</optgroup>');
    });
    const signature = options.join('|');
    if (signature !== chatState.pickerSignature) {
      chatState.pickerSignature = signature;
      const previous = S.selectedModel || '';
      picker.innerHTML = options.join('');
      const loaded = S.models.find((m) => m.loaded);
      const desired = previous || (loaded ? 'local:' + loaded.id : '');
      if (desired && Array.from(picker.options).some((o) => o.value === desired)) {
        picker.value = desired;
        S.selectedModel = desired;
      } else {
        const firstLocal = locals[0];
        if (firstLocal && !previous) {
          picker.value = 'local:' + firstLocal.id;
          S.selectedModel = picker.value;
          LMR.storeToggle('lmr_model', picker.value);
        }
      }
    } else {
      const desired = S.selectedModel || modelRefFromId(currentChat()?.model);
      if (desired && Array.from(picker.options).some((o) => o.value === desired)) picker.value = desired;
    }
    chatHead();
  }

  function startWithModel(modelId) {
    S.selectedModel = modelRefFromId(modelId);
    LMR.storeToggle('lmr_model', S.selectedModel);
    refreshModelPicker();
    LMR.showView('chat');
    if (S.currentChatId) {
      LMR.patch('/api/chats/' + encodeURIComponent(S.currentChatId), { model: S.selectedModel }).catch(() => {});
    }
    chatHead();
    setTimeout(() => LMR.byId('chatInput')?.focus(), 100);
  }
  LMR.chat = { init: null, refresh: refreshChats, openChat, refreshModelPicker, startWithModel, newChat };

  // --------------------------------------------------------------- generation
  function updateToggles() {
    LMR.byId('agentToggle')?.classList.toggle('active', !!S.agent);
    LMR.byId('webToggle')?.classList.toggle('active', !!S.web);
  }

  function renderMenuCounts() {
    const ragCount = LMR.byId('ragCount');
    if (ragCount) {
      ragCount.textContent = String(S.ragKbIds.length);
      ragCount.classList.toggle('hidden', !S.ragKbIds.length);
    }
    const skillCount = LMR.byId('skillCount');
    if (skillCount) {
      skillCount.textContent = String(S.skillIds.length);
      skillCount.classList.toggle('hidden', !S.skillIds.length);
    }
    const ragMenu = LMR.byId('ragMenuPanel');
    if (ragMenu) {
      if (!S.kbs.length) {
        ragMenu.innerHTML = '<div class="menu-empty">No knowledge bases yet.<br><button class="btn tiny" id="menuNewKb">Create one</button></div>';
        ragMenu.querySelector('#menuNewKb')?.addEventListener('click', () => LMR.showView('knowledge'));
      } else {
        ragMenu.innerHTML = '<div class="menu-title">Search these knowledge bases</div>' + S.kbs.map((kb) =>
          '<label class="menu-item"><input type="checkbox" value="' + escapeAttr(kb.id) + '"' + (S.ragKbIds.includes(kb.id) ? ' checked' : '') + '>' +
            '<span>' + LMR.esc(kb.name) + '<small>' + (kb.documents || 0) + ' docs · ' + (kb.chunks || 0) + ' chunks</small></span></label>'
        ).join('');
        ragMenu.querySelectorAll('input[type=checkbox]').forEach((input) => {
          input.addEventListener('change', () => {
            const id = input.value;
            if (input.checked) {
              if (!S.ragKbIds.includes(id)) S.ragKbIds.push(id);
            } else {
              S.ragKbIds = S.ragKbIds.filter((value) => value !== id);
            }
            LMR.storeToggle('lmr_rag_kbs', JSON.stringify(S.ragKbIds));
            renderMenuCounts();
            chatHead();
          });
        });
      }
    }
    const skillMenu = LMR.byId('skillMenuPanel');
    if (skillMenu) {
      if (!S.skills.length) {
        skillMenu.innerHTML = '<div class="menu-empty">No skills yet.<br><button class="btn tiny" id="menuNewSkill">Create one</button></div>';
        skillMenu.querySelector('#menuNewSkill')?.addEventListener('click', () => LMR.showView('skills'));
      } else {
        skillMenu.innerHTML = '<div class="menu-title">Active skills</div>' + S.skills.map((skill) =>
          '<label class="menu-item"><input type="checkbox" value="' + escapeAttr(skill.id) + '"' + (S.skillIds.includes(skill.id) ? ' checked' : '') + (skill.enabled === false ? ' disabled' : '') + '>' +
            '<span>' + LMR.esc(skill.name) + '<small>' + LMR.esc(skill.description || '') + '</small></span></label>'
        ).join('');
        skillMenu.querySelectorAll('input[type=checkbox]').forEach((input) => {
          input.addEventListener('change', () => {
            const id = input.value;
            if (input.checked) {
              if (!S.skillIds.includes(id)) S.skillIds.push(id);
            } else {
              S.skillIds = S.skillIds.filter((value) => value !== id);
            }
            LMR.storeToggle('lmr_skills', JSON.stringify(S.skillIds));
            renderMenuCounts();
            chatHead();
          });
        });
      }
    }
  }

  function setGenerationUI(job, extra) {
    const box = LMR.byId('genProgress');
    if (!box) return;
    const active = job && ['queued', 'running', 'paused', 'interrupted', 'error'].includes(job.status);
    if (!active) {
      box.classList.add('hidden');
      return;
    }
    box.classList.remove('hidden');
    const text = LMR.byId('genText');
    const bar = LMR.byId('genBar');
    const pause = LMR.byId('genPauseBtn');
    const resume = LMR.byId('genResumeBtn');
    const stop = LMR.byId('genCancelBtn');
    const spinner = box.querySelector('.spinner');
    const status = job.status;
    const message = (extra && extra.message) || job.message || (status === 'queued' ? 'Queued…' : status === 'running' ? 'Generating…' : LMR.statusLabel(status));
    if (text) text.textContent = message;
    const indeterminate = job.type === 'generation' && ['queued', 'running', 'paused', 'interrupted'].includes(status);
    const barWrap = bar && bar.parentElement;
    if (barWrap) barWrap.classList.toggle('indeterminate', indeterminate);
    if (bar) {
      if (indeterminate) bar.style.width = '';
      else bar.style.width = LMR.clamp(Number(job.progress || (status === 'queued' ? 2 : 0)), 0, 100).toFixed(1) + '%';
    }
    if (spinner) spinner.style.display = status === 'paused' || status === 'interrupted' || status === 'error' ? 'none' : '';
    if (pause) {
      pause.classList.toggle('hidden', !(status === 'running' || status === 'queued'));
      pause.disabled = !!(extra && extra.pausing);
      pause.innerHTML = extra && extra.pausing ? '<span class="spinner"></span>Pausing…' : LMR.icon('pause') + 'Pause';
    }
    if (resume) resume.classList.toggle('hidden', !(status === 'paused' || status === 'interrupted' || status === 'error'));
    if (stop) stop.classList.toggle('hidden', !(status === 'running' || status === 'queued' || status === 'paused'));
    if (status === 'error') {
      if (bar) bar.style.width = '100%';
      text.textContent = job.error || job.message || 'Generation failed';
    }
  }

  function renderGenerationUI() {
    setGenerationUI(S.activeJob);
  }
  LMR.setGenerationUI = setGenerationUI;

  function updateActiveJobUI(job) {
    S.activeJob = job;
    setGenerationUI(job);
    renderChatList();
  }

  function scheduleStreamRender() {
    const watch = chatState.watch;
    if (!watch || watch.dirty) return;
    watch.dirty = true;
    if (chatState.renderTimer) return;
    chatState.renderTimer = setTimeout(() => {
      chatState.renderTimer = null;
      if (!chatState.watch) return;
      chatState.watch.dirty = false;
      renderWatch();
    }, 70);
  }

  function renderWatch() {
    const watch = chatState.watch;
    if (!watch || watch.chatId !== S.currentChatId) return;
    const article = document.querySelector('.msg[data-message-id="' + CSS.escape(watch.messageId) + '"]');
    if (!article) {
      if (watch.content || watch.reasoning) {
        const message = S.messages.find((m) => m.id === watch.messageId);
        if (message) {
          message.content = watch.content;
          message.meta = Object.assign({}, message.meta, {
            status: 'streaming',
            reasoning: watch.reasoning,
            steps: watch.steps,
          });
          renderMessages(true);
        }
      }
      return;
    }
    const bubble = article.querySelector('.bubble .md');
    if (bubble) {
      bubble.innerHTML = watch.content ? LMR.md(watch.content) : '<span class="muted">Thinking…</span>';
      bubble.classList.add('stream-text');
    }
    let details = article.querySelector('details.reasoning');
    if (watch.reasoning) {
      if (!details) {
        const msgBody = article.querySelector('.msg-body');
        if (msgBody) {
          msgBody.insertAdjacentHTML('beforeend',
            '<details class="reasoning" open><summary>Reasoning</summary><div class="reasoning-body"></div></details>');
          details = article.querySelector('details.reasoning');
        }
      }
      if (details) {
        const body = details.querySelector('.reasoning-body');
        if (body) body.textContent = watch.reasoning;
      }
    }
    const stepsBox = article.querySelector('.agent-steps');
    if (watch.steps && watch.steps.length) {
      if (stepsBox) stepsBox.outerHTML = agentStepsHtml(watch.steps);
      else {
        const bubbleEl = article.querySelector('.msg-body .bubble');
        if (bubbleEl) bubbleEl.insertAdjacentHTML('beforebegin', agentStepsHtml(watch.steps));
      }
    }
    const message = S.messages.find((m) => m.id === watch.messageId);
    if (message) {
      message.content = watch.content;
      message.meta = Object.assign({}, message.meta, {
        status: 'streaming',
        reasoning: watch.reasoning,
        steps: watch.steps,
      });
    }
    scrollToBottom(false);
  }

  async function sendMessage(forcedText) {
    const input = LMR.byId('chatInput');
    const text = (forcedText !== undefined ? forcedText : input?.value || '').trim();
    const ready = S.pendingAttachments.filter((item) => !item.uploading && item.id);
    if (S.pendingAttachments.some((item) => item.uploading)) {
      LMR.toast('Wait for the attachments to finish uploading', 'warn');
      return;
    }
    if (!text && !ready.length) return;
    if (S.activeJob && (S.activeJob.status === 'running' || S.activeJob.status === 'queued')) {
      LMR.toast('A response is already generating in this chat. Pause or stop it first.', 'warn');
      return;
    }
    const modelRef = modelRefFromId(LMR.byId('chatModelSelect')?.value || S.selectedModel || currentChat()?.model || '');
    if (!modelRef) {
      LMR.toast('Choose a model first', 'warn');
      LMR.byId('chatModelSelect')?.focus();
      return;
    }
    S.selectedModel = modelRef;
    LMR.storeToggle('lmr_model', modelRef);
    const sentAttachments = ready.slice();
    const payload = {
      chat_id: S.currentChatId || null,
      project_id: S.currentProjectId || '',
      message: text,
      model: modelRef,
      attachment_ids: sentAttachments.map((item) => item.id),
      options: {
        agent: !!S.agent,
        web: !!S.web,
        rag: S.ragKbIds.length > 0,
        kb_ids: S.ragKbIds.slice(),
        skill_ids: S.skillIds.slice(),
      },
    };
    if (input) {
      input.value = '';
      autoSize();
    }
    const sendBtn = LMR.byId('sendBtn');
    if (sendBtn) sendBtn.disabled = true;
    try {
      const data = await LMR.post('/api/chat', payload);
      S.currentChatId = data.chat_id;
      if (S.currentChatId && !currentChat()) {
        // Chat list will fill in on refresh; keep a local placeholder for the header.
        S.currentChat = {
          id: data.chat_id,
          title: (text || (sentAttachments[0] && sentAttachments[0].name) || 'New chat').replace(/\n/g, ' ').slice(0, 60),
          model: modelRef,
          project_id: S.currentProjectId || '',
          settings: {},
        };
      } else {
        const chat = currentChat();
        if (chat) {
          chat.model = modelRef;
          chat.project_id = S.currentProjectId || '';
        }
      }
      const now = new Date().toISOString();
      const already = S.messages.some((m) => m.id === data.user_message_id);
      if (!already) {
        S.messages.push({
          id: data.user_message_id,
          chat_id: data.chat_id,
          role: 'user',
          content: text,
          meta: data.attachments && data.attachments.length ? { attachments: data.attachments } : {},
          created_at: now,
        });
        S.messages.push({
          id: data.assistant_message_id,
          chat_id: data.chat_id,
          role: 'assistant',
          content: '',
          meta: { status: 'queued', model: modelRef, job_id: data.job.id },
          created_at: now,
        });
      }
      S.pendingAttachments = [];
      renderAttachments();
      S.activeJob = data.job;
      chatState.watch = {
        jobId: data.job.id,
        chatId: data.chat_id,
        messageId: data.assistant_message_id,
        content: '',
        reasoning: '',
        steps: [],
        dirty: false,
      };
      chatHead();
      renderMessages();
      updateActiveJobUI(data.job);
      refreshChats();
      scrollToBottom(true);
    } catch (error) {
      if (input) {
        input.value = text;
        autoSize();
        input.focus();
      }
      LMR.toast(LMR.friendlyError(error), 'error');
    } finally {
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  async function pauseGeneration() {
    const job = S.activeJob;
    if (!job) return;
    setGenerationUI(Object.assign({}, job, { message: 'Pausing after the current tokens…' }), { pausing: true });
    try {
      const data = await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/pause');
      S.activeJob = data.job;
      setGenerationUI(data.job);
      LMR.toast('Pausing generation…', 'info');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
      setGenerationUI(job);
    }
  }

  async function resumeGeneration() {
    let job = S.activeJob;
    if (!job) {
      const chat = currentChat();
      if (!chat) return;
      try {
        const data = await LMR.post('/api/chats/' + encodeURIComponent(chat.id) + '/resume');
        job = data.job;
        S.activeJob = job;
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
        return;
      }
    } else {
      try {
        const data = await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/resume');
        job = data.job || job;
        S.activeJob = job;
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
        return;
      }
    }
    const message = S.messages.find((m) => m.id === (job.payload && job.payload.assistant_message_id));
    const seed = (job.result && job.result.content) || (message && message.content) || '';
    chatState.watch = {
      jobId: job.id,
      chatId: S.currentChatId,
      messageId: (job.payload && job.payload.assistant_message_id) || (message && message.id) || '',
      content: seed,
      reasoning: (job.result && job.result.reasoning) || (message && message.meta?.reasoning) || '',
      steps: (job.result && job.result.steps) || (message && message.meta?.steps) || [],
      dirty: false,
    };
    setGenerationUI(dataOr(job));
    LMR.toast('Resuming generation…', 'success');
    renderChatList();
  }

  function dataOr(job) { return job; }

  async function cancelGeneration() {
    const job = S.activeJob;
    if (!job) return;
    try {
      await LMR.post('/api/jobs/' + encodeURIComponent(job.id) + '/cancel');
      LMR.toast('Stopping generation…', 'info');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  // ------------------------------------------------------------- chat options
  function openChatOptions() {
    const settings = S.settings || {};
    const chat = currentChat() || {};
    const current = Object.assign({}, settings, chat.settings || {});
    const handle = LMR.openModal({
      title: 'Chat settings',
      subtitle: 'Saved to this chat and used for the next messages.',
      body:
        '<div class="form-grid two">' +
          '<label class="field"><span>Temperature</span><input id="optTemp" type="number" min="0" max="2" step="0.05" value="' + (current.temperature ?? 0.7) + '"></label>' +
          '<label class="field"><span>Top-p</span><input id="optTopP" type="number" min="0" max="1" step="0.01" value="' + (current.top_p ?? 0.95) + '"></label>' +
          '<label class="field"><span>Max tokens</span><input id="optMax" type="number" min="16" max="32768" step="16" value="' + (current.max_tokens ?? 1024) + '"></label>' +
          '<label class="field"><span>Repeat penalty</span><input id="optRepeat" type="number" min="0.8" max="2" step="0.01" value="' + (current.repeat_penalty ?? 1.05) + '"></label>' +
          '<label class="field"><span>Context length</span><input id="optContext" type="number" min="512" max="131072" step="512" value="' + (current.context ?? 4096) + '"></label>' +
          '<label class="field"><span>RAG top-k</span><input id="optTopK" type="number" min="1" max="20" value="' + (current.rag_top_k ?? 5) + '"></label>' +
        '</div>' +
        '<label class="field"><span>System prompt <small>optional</small></span><textarea id="optSystem" rows="4" placeholder="You are a helpful assistant…">' + LMR.esc(current.system_prompt || '') + '</textarea></label>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Context length and GPU-only mode are applied when the model loads. Changes take effect on the next load.</span></div>',
      footer: '<button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="save">' + LMR.icon('check') + 'Save</button>',
    });
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    handle.foot.querySelector('[data-act="save"]').addEventListener('click', async () => {
      const values = {
        temperature: Number(handle.body.querySelector('#optTemp').value || 0.7),
        top_p: Number(handle.body.querySelector('#optTopP').value || 0.95),
        max_tokens: Number(handle.body.querySelector('#optMax').value || 1024),
        repeat_penalty: Number(handle.body.querySelector('#optRepeat').value || 1.05),
        context: Number(handle.body.querySelector('#optContext').value || 4096),
        rag_top_k: Number(handle.body.querySelector('#optTopK').value || 5),
        system_prompt: handle.body.querySelector('#optSystem').value,
      };
      if (!S.currentChatId) {
        S.pendingChatSettings = values;
        handle.close();
        LMR.toast('Saved for the next chat', 'success');
        return;
      }
      try {
        await LMR.patch('/api/chats/' + encodeURIComponent(S.currentChatId), { settings: values });
        S.currentChat = Object.assign({}, S.currentChat, { settings: Object.assign({}, S.currentChat?.settings || {}, values) });
        const chat = S.chats.find((c) => c.id === S.currentChatId);
        if (chat) chat.settings = S.currentChat.settings;
        handle.close();
        LMR.toast('Chat settings saved', 'success');
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }

  function renameChat() {
    const chat = currentChat();
    if (!chat) {
      LMR.toast('This chat does not exist yet. Send a message first.', 'warn');
      return;
    }
    LMR.promptDialog({
      title: 'Rename chat',
      label: 'Title',
      value: chat.title || 'New chat',
      confirmText: 'Rename',
    }).then(async (title) => {
      if (!title) return;
      try {
        await LMR.patch('/api/chats/' + encodeURIComponent(chat.id), { title });
        chat.title = title;
        S.currentChat = chat;
        chatHead();
        await refreshChats();
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }

  // ------------------------------------------------------------------ events
  function handleJobEvent(job) {
    if (!job) return;
    if (job.type !== 'generation') return;
    const payload = job.payload || {};
    const chatId = payload.chat_id;
    if (chatId && chatId === S.currentChatId) {
      const messageId = payload.assistant_message_id;
      if (['queued', 'running'].includes(job.status)) {
        if (!chatState.watch || chatState.watch.jobId !== job.id) {
          const message = S.messages.find((m) => m.id === messageId);
          chatState.watch = {
            jobId: job.id,
            chatId,
            messageId,
            content: (message && message.content) || (job.result && job.result.content) || '',
            reasoning: (message && message.meta?.reasoning) || (job.result && job.result.reasoning) || '',
            steps: (message && message.meta?.steps) || (job.result && job.result.steps) || [],
            dirty: false,
          };
        }
        S.activeJob = job;
        setGenerationUI(job);
      } else if (job.status === 'paused' || job.status === 'interrupted') {
        S.activeJob = job;
        chatState.watch = null;
        setGenerationUI(job);
        openChat(chatId, { quiet: true });
        LMR.toast(job.status === 'paused' ? 'Generation paused — resume whenever you want.' : 'Generation interrupted — resume to continue.', 'warn', 6000);
      } else if (job.status === 'done') {
        S.activeJob = null;
        chatState.watch = null;
        setGenerationUI(null);
        const message = S.messages.find((m) => m.id === messageId);
        if (message && job.result && job.result.content) {
          message.content = job.result.content;
          message.meta = Object.assign({}, message.meta, {
            status: 'done',
            usage: job.result.usage,
            reasoning: job.result.reasoning,
            steps: job.result.steps,
            rag_sources: job.result.rag_sources,
            web_sources: job.result.web_sources,
          });
        }
        setTimeout(() => openChat(chatId, { quiet: true }).then(() => scrollToBottom(true)), 120);
        refreshChats();
        if (document.hidden) LMR.toast('A response finished in ' + ((currentChat() && currentChat().title) || 'your chat'), 'success', 6000);
      } else if (job.status === 'error' || job.status === 'canceled') {
        S.activeJob = null;
        chatState.watch = null;
        setGenerationUI(null);
        setTimeout(() => openChat(chatId, { quiet: true }), 100);
        refreshChats();
        if (job.status === 'error') LMR.toast(job.error || 'Generation failed', 'error', 9000);
        else LMR.toast('Generation stopped', 'info');
      }
    }
    if (job.status === 'done' || job.status === 'error' || job.status === 'canceled') {
      refreshChats();
    } else if (job.status === 'paused' || job.status === 'interrupted') {
      refreshChats();
    }
  }

  function handleToken(data) {
    const watch = chatState.watch;
    if (!watch || data.job_id !== watch.jobId) return;
    if (data.channel === 'reasoning') {
      watch.reasoning += data.delta || '';
    } else {
      watch.content += data.delta || '';
      const bubble = document.querySelector('.msg[data-message-id="' + CSS.escape(watch.messageId) + '"] .bubble .md');
      if (bubble && bubble.textContent === 'Thinking…') bubble.textContent = '';
    }
    scheduleStreamRender();
  }

  function handleReset(data) {
    const watch = chatState.watch;
    if (!watch || data.job_id !== watch.jobId) return;
    watch.content = '';
    watch.reasoning = '';
    const article = document.querySelector('.msg[data-message-id="' + CSS.escape(watch.messageId) + '"]');
    if (article) {
      const bubble = article.querySelector('.bubble .md');
      if (bubble) {
        bubble.textContent = '';
        bubble.innerHTML = '<span class="muted">Thinking…</span>';
      }
    }
  }

  function handleAgentStep(data) {
    const watch = chatState.watch;
    if (!watch || data.job_id !== watch.jobId || !data.step) return;
    const step = data.step;
    const idx = typeof step.index === 'number' ? step.index : watch.steps.length;
    if (watch.steps[idx]) watch.steps[idx] = Object.assign({}, watch.steps[idx], step);
    else watch.steps[idx] = step;
    chatState.watch.steps = watch.steps.filter(Boolean);
    scheduleStreamRender();
  }

  function autoSize() {
    const input = LMR.byId('chatInput');
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = Math.min(220, Math.max(44, input.scrollHeight)) + 'px';
  }

  async function refreshKbsAndSkills() {
    try {
      const [kbs, skills] = await Promise.all([LMR.get('/api/rag/kbs'), LMR.get('/api/skills')]);
      S.kbs = kbs.kbs || [];
      S.skills = skills.skills || [];
      S.ragKbIds = S.ragKbIds.filter((id) => S.kbs.some((kb) => kb.id === id));
      S.skillIds = S.skillIds.filter((id) => S.skills.some((skill) => skill.id === id));
      renderMenuCounts();
      chatHead();
    } catch (error) {
      console.warn('Knowledge/skill refresh failed', error);
    }
  }
  LMR.refreshKbsAndSkills = refreshKbsAndSkills;

  // -------------------------------------------------------------------- init
  function init() {
    LMR.byId('newChatBtn')?.addEventListener('click', newChat);
    LMR.byId('sideRefresh')?.addEventListener('click', () => { refreshChats(); refreshKbsAndSkills(); });
    LMR.byId('renameChatBtn')?.addEventListener('click', renameChat);
    LMR.byId('chatOptionsBtn')?.addEventListener('click', openChatOptions);
    LMR.byId('sendBtn')?.addEventListener('click', () => sendMessage());
    LMR.byId('attachBtn')?.addEventListener('click', () => LMR.byId('attachInput')?.click());
    LMR.byId('attachInput')?.addEventListener('change', (event) => uploadAttachments(event.target.files));
    LMR.byId('attachChips')?.addEventListener('click', (event) => {
      const button = event.target.closest('[data-attach-remove]');
      if (button) removeAttachment(button.dataset.attachRemove);
    });
    const composer = LMR.byId('composer');
    if (composer) {
      composer.addEventListener('dragover', (event) => {
        if (!event.dataTransfer || !Array.from(event.dataTransfer.types || []).includes('Files')) return;
        event.preventDefault();
        composer.classList.add('dragover');
      });
      composer.addEventListener('dragleave', (event) => {
        if (event.target === composer) composer.classList.remove('dragover');
      });
      composer.addEventListener('drop', (event) => {
        if (!event.dataTransfer || !event.dataTransfer.files || !event.dataTransfer.files.length) return;
        event.preventDefault();
        composer.classList.remove('dragover');
        uploadAttachments(event.dataTransfer.files);
      });
    }
    LMR.byId('genPauseBtn')?.addEventListener('click', pauseGeneration);
    LMR.byId('genResumeBtn')?.addEventListener('click', resumeGeneration);
    LMR.byId('genCancelBtn')?.addEventListener('click', cancelGeneration);
    LMR.byId('agentToggle')?.addEventListener('click', () => {
      S.agent = !S.agent;
      LMR.storeToggle('lmr_agent', S.agent ? '1' : '0');
      updateToggles();
      chatHead();
    });
    LMR.byId('webToggle')?.addEventListener('click', () => {
      S.web = !S.web;
      LMR.storeToggle('lmr_web', S.web ? '1' : '0');
      updateToggles();
      chatHead();
    });
    LMR.byId('chatSearch')?.addEventListener('input', (event) => {
      S.chatFilter = event.target.value;
      renderChatList();
    });
    const input = LMR.byId('chatInput');
    if (input) {
      input.addEventListener('input', autoSize);
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          sendMessage();
        }
      });
    }
    LMR.byId('chatModelSelect')?.addEventListener('change', (event) => {
      S.selectedModel = event.target.value;
      LMR.storeToggle('lmr_model', S.selectedModel);
      if (S.currentChatId) {
        LMR.patch('/api/chats/' + encodeURIComponent(S.currentChatId), { model: S.selectedModel }).catch(() => {});
      }
      chatHead();
    });
    LMR.onEvent('job', (data) => {
      if (data.job) handleJobEvent(data.job);
    });
    LMR.onEvent('token', handleToken);
    LMR.onEvent('content_reset', handleReset);
    LMR.onEvent('agent_step', handleAgentStep);
    const chatInput = LMR.byId('chatInput');
    if (chatInput) autoSize();
  }

  LMR.chat.init = init;
})();
