/* ============================================================ LM Runner UI */
/* core.js — state, helpers, API, SSE, modals, navigation, markdown. */
'use strict';

window.LMR = window.LMR || {};

(function () {
  const LMR = window.LMR;
  const S = (LMR.state = {
    apiKey: localStorage.getItem('lmr_api_key') || '',
    system: null,
    settings: null,
    models: [],
    chats: [],
    projects: [],
    jobs: [],
    kbs: [],
    skills: [],
    quantOptions: null,
    currentChatId: null,
    currentChat: null,
    currentProjectId: localStorage.getItem('lmr_project') || '',
    currentProject: null,
    messages: [],
    activeJob: null,
    pendingAttachments: [],
    selectedModel: localStorage.getItem('lmr_model') || '',
    view: 'chat',
    events: null,
    lastEventId: Number(sessionStorage.getItem('lmr_last_event') || 0),
    chatFilter: '',
    hfQuery: '',
    hfGgufOnly: false,
    modelFilter: 'all',
    jobFilter: { status: '', type: '' },
    quantType: 'Q3_K_M',
    quantSource: 'model',
    quantHfInfo: null,
    snippetLang: 'python',
    apiSnippet: '',
    currentKbId: null,
    currentKb: null,
    currentDocuments: [],
    loading: {},
    agent: localStorage.getItem('lmr_agent') === '1',
    web: localStorage.getItem('lmr_web') === '1',
    ragKbIds: JSON.parse(localStorage.getItem('lmr_rag_kbs') || '[]'),
    skillIds: JSON.parse(localStorage.getItem('lmr_skills') || '[]'),
    stream: null,
    finalized: new Set(),
    eventHandlers: {},
    connected: false,
    authRequired: false,
    lastHealth: null,
    hwDetectBusy: false,
    notifications: [],
    notifyPopup: localStorage.getItem('lmr_notify_popup') === '1',
    notifyFilter: 'all',
  });

  LMR.icons = {};
  LMR.onEvent = function (type, fn) {
    (S.eventHandlers[type] = S.eventHandlers[type] || []).push(fn);
  };

  // ------------------------------------------------------------- DOM helpers
  LMR.el = (sel, root) => (root || document).querySelector(sel);
  LMR.els = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  LMR.byId = (id) => document.getElementById(id);
  LMR.icon = function (name, cls) {
    return '<svg' + (cls ? ' class="' + cls + '"' : '') + ' aria-hidden="true"><use href="#i-' + name + '"></use></svg>';
  };
  LMR.esc = function (value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };
  LMR.attr = function (value) {
    return LMR.esc(value).replace(/`/g, '&#96;');
  };
  LMR.sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  LMR.debounce = function (fn, delay) {
    let timer = null;
    return function (...args) {
      clearTimeout(timer);
      timer = setTimeout(() => fn.apply(this, args), delay);
    };
  };
  LMR.clamp = (n, min, max) => Math.max(min, Math.min(max, n));

  // ------------------------------------------------------------- formatting
  LMR.fmtBytes = function (bytes) {
    const n = Number(bytes);
    if (!n || n < 0) return '—';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let value = n;
    let i = 0;
    while (value >= 1024 && i < units.length - 1) {
      value /= 1024;
      i += 1;
    }
    const digits = value >= 100 || i === 0 ? 0 : value >= 10 ? 1 : 2;
    return value.toFixed(digits) + ' ' + units[i];
  };
  LMR.fmtNum = function (n) {
    const v = Number(n || 0);
    if (v >= 1e9) return (v / 1e9).toFixed(1).replace(/\.0$/, '') + 'B';
    if (v >= 1e6) return (v / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
    if (v >= 1e3) return (v / 1e3).toFixed(1).replace(/\.0$/, '') + 'K';
    return String(v);
  };
  LMR.fmtDuration = function (seconds) {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
    const h = Math.floor(s / 3600);
    return h + 'h ' + Math.floor((s % 3600) / 60) + 'm';
  };
  LMR.fmtDate = function (value, relative) {
    if (!value) return '—';
    let d = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(d.getTime())) return LMR.esc(value);
    if (relative) {
      const diff = (Date.now() - d.getTime()) / 1000;
      if (diff < 60) return 'just now';
      if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
      if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
      if (diff < 604800) return Math.floor(diff / 86400) + 'd ago';
    }
    const now = new Date();
    const sameYear = d.getFullYear() === now.getFullYear();
    return d.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      year: sameYear ? undefined : 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };
  LMR.fmtTime = function (value) {
    const d = value ? new Date(value) : new Date();
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  };
  LMR.titleCase = function (value) {
    return String(value || '')
      .replace(/[-_]+/g, ' ')
      .replace(/\b\w/g, (c) => c.toUpperCase());
  };

  // ---------------------------------------------------------------- markdown
  LMR.md = function (source) {
    if (!source) return '';
    const blocks = [];
    const text = String(source).replace(/```([\w+.-]*)[ \t]*\r?\n?([\s\S]*?)```/g, function (_m, lang, code) {
      blocks.push({ lang: (lang || '').toLowerCase(), code: code.replace(/\n$/, '') });
      return '\u0000C' + (blocks.length - 1) + '\u0000';
    });
    const lines = text.split(/\r?\n/);
    let html = '';
    let i = 0;

    function inline(raw) {
      let value = LMR.esc(raw);
      const codes = [];
      value = value.replace(/`([^`\n]+)`/g, function (_m, code) {
        codes.push(code);
        return '\u0001' + (codes.length - 1) + '\u0001';
      });
      value = value.replace(/!\[([^\]]*)\]\((https?:\/\/[^\s)]+)\)/g, function (_m, alt, url) {
        return '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + alt + '</a>';
      });
      value = value.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/g, function (_m, label, url) {
        return '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
      });
      value = value.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      value = value.replace(/__([^_]+)__/g, '<strong>$1</strong>');
      value = value.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
      value = value.replace(/(^|[^_])_([^_\n]+)_/g, '$1<em>$2</em>');
      value = value.replace(/~~([^~]+)~~/g, '<del>$1</del>');
      value = value.replace(/\u0001(\d+)\u0001/g, function (_m, idx) {
        return '<code>' + codes[Number(idx)] + '</code>';
      });
      return value;
    }

    function isTableSep(line) {
      return /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
    }

    while (i < lines.length) {
      const line = lines[i];

      if (/^\u0000C\d+\u0000\s*$/.test(line.trim())) {
        const idx = Number(line.trim().replace(/\u0000C|\u0000/g, ''));
        const block = blocks[idx];
        const cls = block.lang ? ' class="language-' + LMR.attr(block.lang) + '"' : '';
        html += '<pre><code' + cls + '>' + LMR.esc(block.code) + '</code></pre>';
        i += 1;
        continue;
      }

      if (!line.trim()) {
        i += 1;
        continue;
      }

      let m = line.match(/^(#{1,4})\s+(.*)$/);
      if (m) {
        const level = m[1].length;
        html += '<h' + level + '>' + inline(m[2]) + '</h' + level + '>';
        i += 1;
        continue;
      }

      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
        html += '<hr>';
        i += 1;
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        html += '<blockquote>' + inline(quote.join('\n')).replace(/\n/g, '<br>') + '</blockquote>';
        continue;
      }

      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
          i += 1;
        }
        html += '<ul>' + items.map((item) => '<li>' + inline(item) + '</li>').join('') + '</ul>';
        continue;
      }

      if (/^\s*\d+[.)]\s+/.test(line)) {
        const items = [];
        let start = Number((line.match(/^\s*(\d+)/) || [])[1] || 1);
        while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ''));
          i += 1;
        }
        html += '<ol' + (start !== 1 ? ' start="' + start + '"' : '') + '>' +
          items.map((item) => '<li>' + inline(item) + '</li>').join('') + '</ol>';
        continue;
      }

      if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const headers = line.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim());
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          rows.push(lines[i].replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim()));
          i += 1;
        }
        html += '<table><thead><tr>' + headers.map((h) => '<th>' + inline(h) + '</th>').join('') +
          '</tr></thead><tbody>' + rows.map((row) => '<tr>' + row.map((c) => '<td>' + inline(c) + '</td>').join('') + '</tr>').join('') +
          '</tbody></table>';
        continue;
      }

      const para = [line];
      i += 1;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^\u0000C\d+\u0000\s*$/.test(lines[i].trim()) &&
        !/^(#{1,4})\s+/.test(lines[i]) &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+[.)]\s+/.test(lines[i]) &&
        !/^\s*>\s?/.test(lines[i]) &&
        !/^\s*([-*_])\1{2,}\s*$/.test(lines[i])
      ) {
        para.push(lines[i]);
        i += 1;
      }
      html += '<p>' + inline(para.join('\n')).replace(/\n/g, '<br>') + '</p>';
    }
    return html;
  };

  // ------------------------------------------------------------------ toasts
  LMR.toast = function (message, kind, timeout) {
    const root = LMR.byId('toasts');
    if (!root) return;
    const type = kind || 'info';
    const iconName = type === 'success' ? 'check' : type === 'error' ? 'warning' : type === 'warn' ? 'warning' : 'info';
    const el = document.createElement('div');
    el.className = 'toast ' + type;
    el.innerHTML = LMR.icon(iconName) + '<div class="toast-body">' + LMR.esc(message) + '</div>' +
      '<button class="toast-close" title="Dismiss">×</button>';
    root.appendChild(el);
    const remove = () => {
      el.style.opacity = '0';
      el.style.transform = 'translateX(8px)';
      setTimeout(() => el.remove(), 180);
    };
    el.querySelector('.toast-close').addEventListener('click', remove);
    setTimeout(remove, timeout || (type === 'error' ? 8000 : 4200));
  };

  // ------------------------------------------------------------ notifications
  const NOTIFY_KEY = 'lmr_notifications';
  const NOTIFY_LIMIT = 100;

  function loadNotifications() {
    try {
      const raw = JSON.parse(localStorage.getItem(NOTIFY_KEY) || '[]');
      return Array.isArray(raw) ? raw.filter((item) => item && item.id).slice(0, NOTIFY_LIMIT) : [];
    } catch (_err) {
      return [];
    }
  }
  S.notifications = loadNotifications();

  function saveNotifications() {
    try {
      localStorage.setItem(NOTIFY_KEY, JSON.stringify(S.notifications.slice(0, NOTIFY_LIMIT)));
    } catch (_err) { /* storage may be full or disabled */ }
  }

  function unreadCount() {
    return S.notifications.filter((item) => !item.read).length;
  }

  function updateNotifyBadges() {
    const count = unreadCount();
    const text = count > 99 ? '99+' : String(count);
    ['notifyBadge', 'topbarBellBadge'].forEach((id) => {
      const el = LMR.byId(id);
      if (!el) return;
      el.textContent = text;
      el.classList.toggle('hidden', count === 0);
    });
    const bell = LMR.byId('topbarBell');
    if (bell) {
      bell.title = count
        ? count + ' unread notification' + (count === 1 ? '' : 's')
        : 'Notifications';
    }
  }

  function notifyIcon(kind) {
    if (kind === 'success') return 'check';
    if (kind === 'error') return 'warning';
    if (kind === 'warn') return 'warning';
    return 'info';
  }

  const NOTIFY_CATEGORIES = {
    job: 'Jobs',
    chat: 'Chat',
    model: 'Models',
    system: 'App',
  };

  LMR.addNotification = function (options) {
    const opts = typeof options === 'string' ? { title: options } : (options || {});
    const item = {
      id: 'n_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 7),
      ts: new Date().toISOString(),
      kind: ['success', 'error', 'warn', 'info'].includes(opts.kind) ? opts.kind : 'info',
      category: opts.category || 'system',
      title: String(opts.title || opts.message || 'Notification').slice(0, 200),
      message: String(opts.message || '').slice(0, 4000),
      view: opts.view || '',
      jobId: opts.jobId || '',
      read: false,
    };
    S.notifications.unshift(item);
    if (S.notifications.length > NOTIFY_LIMIT) S.notifications.length = NOTIFY_LIMIT;
    saveNotifications();
    updateNotifyBadges();
    if (S.view === 'notifications') LMR.renderNotifications();
    return item;
  };

  LMR.notify = function (title, message, kind, opts) {
    const options = (typeof title === 'object' && title !== null)
      ? Object.assign({}, title)
      : Object.assign({}, opts || {}, { title: title, message: message, kind: kind });
    const item = LMR.addNotification(options);
    if (S.notifyPopup) {
      LMR.toast(options.message || options.title || 'Notification', item.kind, 7000);
    }
    return item;
  };

  function notifyMatches(item) {
    const filter = S.notifyFilter || 'all';
    if (filter === 'unread') return !item.read;
    if (filter === 'job') return item.category === 'job';
    if (filter === 'error') return item.kind === 'error';
    return true;
  }

  function notificationCard(item) {
    const unread = !item.read;
    const category = NOTIFY_CATEGORIES[item.category] || LMR.titleCase(item.category || 'system');
    return '<div class="notify-card ' + (unread ? 'unread ' : '') + LMR.attr(item.kind) + '" data-notify-id="' + LMR.attr(item.id) + '">' +
      '<span class="notify-ico">' + LMR.icon(notifyIcon(item.kind)) + '</span>' +
      '<div class="notify-main">' +
        '<div class="notify-title">' + (unread ? '<span class="notify-dot"></span>' : '') + LMR.esc(item.title) + '</div>' +
        (item.message ? '<div class="notify-msg">' + LMR.esc(item.message) + '</div>' : '') +
        '<div class="notify-meta"><span class="notify-tag">' + LMR.esc(category) + '</span> · ' + LMR.esc(LMR.fmtDate(item.ts, true)) + '</div>' +
      '</div>' +
      '<div class="notify-actions">' +
        '<button class="icon-btn" data-notify-action="toggle" data-id="' + LMR.attr(item.id) + '" title="' + (unread ? 'Mark read' : 'Mark unread') + '">' + LMR.icon(unread ? 'check' : 'bell') + '</button>' +
        '<button class="icon-btn danger" data-notify-action="delete" data-id="' + LMR.attr(item.id) + '" title="Remove notification">' + LMR.icon('trash') + '</button>' +
      '</div>' +
    '</div>';
  }

  LMR.renderNotifications = function () {
    const root = LMR.byId('notifyList');
    if (!root) return;
    const items = S.notifications.filter(notifyMatches);
    const counter = LMR.byId('notifyCount');
    if (counter) {
      counter.textContent = unreadCount() + ' unread · ' + S.notifications.length + ' total';
    }
    if (!items.length) {
      root.innerHTML = LMR.emptyState(
        'bell',
        S.notifications.length ? 'No notifications match this filter' : 'No notifications yet',
        S.notifications.length
          ? 'Try a different filter.'
          : 'Job results and important app events will be listed here. Enable “Show popups” when you also want a popup.'
      );
      return;
    }
    root.innerHTML = items.map(notificationCard).join('');
  };

  function setNotifyRead(id, read) {
    const item = S.notifications.find((entry) => entry.id === id);
    if (!item) return;
    item.read = read;
    saveNotifications();
    updateNotifyBadges();
    LMR.renderNotifications();
  }

  function openNotificationDetail(id) {
    const item = S.notifications.find((entry) => entry.id === id);
    if (!item) return;
    item.read = true;
    saveNotifications();
    updateNotifyBadges();
    LMR.renderNotifications();
    const category = NOTIFY_CATEGORIES[item.category] || LMR.titleCase(item.category || 'system');
    const footer = [];
    if (item.jobId && LMR.jobs?.openDetails) {
      footer.push('<button class="btn" data-act="open-job">' + LMR.icon('jobs') + 'View job details</button>');
    } else if (item.view) {
      footer.push('<button class="btn" data-act="open-view">' + LMR.icon(item.view === 'jobs' ? 'jobs' : 'external') + 'Open ' + LMR.esc(LMR.titleCase(item.view)) + '</button>');
    }
    footer.push('<button class="btn primary" data-act="close">Close</button>');
    const handle = LMR.openModal({
      title: item.title,
      subtitle: category + ' · ' + LMR.fmtDate(item.ts),
      body: (item.message
        ? '<p class="modal-text notify-detail-text">' + LMR.esc(item.message) + '</p>'
        : '<p class="modal-text muted">No further details.</p>') +
        '<div class="notice small">' + LMR.icon('info') + '<span>Popups can be enabled or disabled at the top of the Notifications page.</span></div>',
      footer: footer.join(''),
    });
    handle.foot.querySelector('[data-act="close"]').addEventListener('click', () => handle.close());
    handle.foot.querySelector('[data-act="open-job"]')?.addEventListener('click', () => {
      handle.close();
      LMR.showView('jobs');
      setTimeout(() => LMR.jobs.openDetails(item.jobId), 60);
    });
    handle.foot.querySelector('[data-act="open-view"]')?.addEventListener('click', () => {
      handle.close();
      LMR.showView(item.view);
    });
  }

  LMR.initNotifications = function () {
    const toggle = LMR.byId('notifyPopupToggle');
    if (toggle) {
      toggle.checked = !!S.notifyPopup;
      toggle.addEventListener('change', () => {
        S.notifyPopup = toggle.checked;
        try { localStorage.setItem('lmr_notify_popup', S.notifyPopup ? '1' : '0'); } catch (_err) { /* ignore */ }
        LMR.toast(S.notifyPopup ? 'Notification popups enabled' : 'Notification popups disabled', 'info', 2200);
      });
    }
    LMR.els('#notifyFilter button').forEach((btn) => {
      btn.addEventListener('click', () => {
        S.notifyFilter = btn.dataset.filter || 'all';
        LMR.els('#notifyFilter button').forEach((other) => other.classList.toggle('active', other === btn));
        LMR.renderNotifications();
      });
    });
    LMR.byId('notifyMarkAll')?.addEventListener('click', () => {
      S.notifications.forEach((item) => { item.read = true; });
      saveNotifications();
      updateNotifyBadges();
      LMR.renderNotifications();
    });
    LMR.byId('notifyClear')?.addEventListener('click', async () => {
      if (!S.notifications.length) return;
      const ok = await LMR.confirmDialog({
        title: 'Clear notifications?',
        message: 'This removes all ' + S.notifications.length + ' notifications from this device.',
        confirmText: 'Clear all',
        danger: true,
      });
      if (!ok) return;
      S.notifications = [];
      saveNotifications();
      updateNotifyBadges();
      LMR.renderNotifications();
    });
    LMR.byId('notifyList')?.addEventListener('click', (event) => {
      const actionBtn = event.target.closest('[data-notify-action]');
      if (actionBtn) {
        const id = actionBtn.dataset.id;
        if (actionBtn.dataset.notifyAction === 'delete') {
          S.notifications = S.notifications.filter((item) => item.id !== id);
          saveNotifications();
          updateNotifyBadges();
          LMR.renderNotifications();
        } else {
          const item = S.notifications.find((entry) => entry.id === id);
          if (item) setNotifyRead(id, !item.read);
        }
        return;
      }
      const card = event.target.closest('[data-notify-id]');
      if (card) openNotificationDetail(card.dataset.notifyId);
    });
    LMR.byId('topbarBell')?.addEventListener('click', () => LMR.showView('notifications'));
    updateNotifyBadges();
    LMR.renderNotifications();
  };

  LMR.views = LMR.views || {};
  LMR.views.notifications = { refresh: LMR.renderNotifications };

  // ------------------------------------------------------------------ modals
  const modalStack = [];
  LMR.openModal = function (options) {
    const opts = options || {};
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    const size = opts.size ? ' ' + opts.size : '';
    overlay.innerHTML =
      '<div class="modal' + size + '" role="dialog" aria-modal="true">' +
        '<div class="modal-head">' +
          '<div class="modal-head-text"><h3>' + LMR.esc(opts.title || '') + '</h3>' +
          (opts.subtitle ? '<p>' + LMR.esc(opts.subtitle) + '</p>' : '') + '</div>' +
          '<button class="icon-btn" data-modal-close title="Close">' + LMR.icon('close') + '</button>' +
        '</div>' +
        '<div class="modal-body"></div>' +
        '<div class="modal-foot"></div>' +
      '</div>';
    const modal = overlay.querySelector('.modal');
    const body = overlay.querySelector('.modal-body');
    const foot = overlay.querySelector('.modal-foot');
    if (typeof opts.body === 'string') body.innerHTML = opts.body;
    else if (opts.body instanceof Node) body.appendChild(opts.body);
    if (opts.footer) {
      if (typeof opts.footer === 'string') foot.innerHTML = opts.footer;
      else if (opts.footer instanceof Node) foot.appendChild(opts.footer);
    } else {
      foot.style.display = 'none';
    }
    const handle = {
      overlay: overlay,
      modal: modal,
      body: body,
      foot: foot,
      closed: false,
      close(value) {
        if (handle.closed) return;
        handle.closed = true;
        overlay.style.opacity = '0';
        setTimeout(() => overlay.remove(), 130);
        const idx = modalStack.indexOf(handle);
        if (idx >= 0) modalStack.splice(idx, 1);
        if (opts.onClose) opts.onClose(value);
      },
    };
    overlay.querySelector('[data-modal-close]').addEventListener('click', () => handle.close());
    overlay.addEventListener('mousedown', (event) => {
      if (event.target === overlay && opts.dismissable !== false) handle.close();
    });
    document.getElementById('modalRoot').appendChild(overlay);
    modalStack.push(handle);
    setTimeout(() => {
      const focusable = modal.querySelector('input, textarea, select, button.primary, button');
      if (focusable && opts.autofocus !== false) focusable.focus();
    }, 40);
    return handle;
  };
  LMR.closeModal = function () {
    const top = modalStack[modalStack.length - 1];
    if (top) top.close();
  };
  LMR.hasModal = () => modalStack.length > 0;

  LMR.confirmDialog = function (options) {
    const opts = options || {};
    return new Promise((resolve) => {
      let answered = false;
      const handle = LMR.openModal({
        title: opts.title || 'Are you sure?',
        subtitle: opts.subtitle || '',
        size: opts.size || '',
        body: '<p class="modal-text">' + LMR.esc(opts.message || '') + '</p>' +
          (opts.detail ? '<div class="notice ' + (opts.danger ? 'error' : 'info') + '">' + LMR.icon('info') +
            '<span>' + LMR.esc(opts.detail) + '</span></div>' : ''),
        footer:
          '<button class="btn" data-act="cancel">' + LMR.esc(opts.cancelText || 'Cancel') + '</button>' +
          '<button class="btn ' + (opts.danger ? 'danger' : 'primary') + '" data-act="ok">' +
          LMR.esc(opts.confirmText || 'Confirm') + '</button>',
        onClose() {
          if (!answered) {
            answered = true;
            resolve(false);
          }
        },
      });
      handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
      handle.foot.querySelector('[data-act="ok"]').addEventListener('click', () => {
        answered = true;
        handle.close();
        resolve(true);
      });
    });
  };

  LMR.promptDialog = function (options) {
    const opts = options || {};
    return new Promise((resolve) => {
      let answered = false;
      const handle = LMR.openModal({
        title: opts.title || 'Enter a value',
        subtitle: opts.subtitle || '',
        body:
          (opts.message ? '<p class="modal-text">' + LMR.esc(opts.message) + '</p>' : '') +
          '<label class="field"><span>' + LMR.esc(opts.label || 'Value') + '</span>' +
          '<input id="promptInput" type="' + (opts.password ? 'password' : 'text') + '" value="' +
          LMR.attr(opts.value || '') + '" placeholder="' + LMR.attr(opts.placeholder || '') + '"></label>',
        footer:
          '<button class="btn" data-act="cancel">Cancel</button>' +
          '<button class="btn primary" data-act="ok">' + LMR.esc(opts.confirmText || 'OK') + '</button>',
        onClose() {
          if (!answered) {
            answered = true;
            resolve(null);
          }
        },
      });
      const input = handle.body.querySelector('#promptInput');
      const submit = () => {
        const value = input.value.trim();
        if (!value && opts.required !== false) {
          input.focus();
          return;
        }
        answered = true;
        handle.close();
        resolve(value);
      };
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          submit();
        }
      });
      handle.foot.querySelector('[data-act="ok"]').addEventListener('click', submit);
      handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    });
  };

  // --------------------------------------------------------------------- API
  class ApiError extends Error {
    constructor(message, status, payload) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
      this.payload = payload;
    }
  }
  LMR.ApiError = ApiError;

  function detailText(payload, status) {
    if (payload && typeof payload === 'object') {
      if (typeof payload.detail === 'string') return payload.detail;
      if (Array.isArray(payload.detail)) {
        return payload.detail.map((item) => (item && item.msg) || JSON.stringify(item)).join('; ');
      }
      if (typeof payload.error === 'string') return payload.error;
      if (typeof payload.message === 'string') return payload.message;
    }
    return 'Request failed (' + status + ')';
  }

  let authPromise = null;
  async function requestApiKey() {
    if (authPromise) return authPromise;
    authPromise = (async () => {
      const key = await LMR.promptDialog({
        title: 'API key required',
        message: 'This LM Runner server is protected. Enter the API key configured in Settings.',
        label: 'API key',
        password: true,
        placeholder: 'Paste the key',
        confirmText: 'Unlock',
        required: true,
        dismissable: false,
      });
      if (key) {
        S.apiKey = key;
        localStorage.setItem('lmr_api_key', key);
        reconnectEvents();
        return key;
      }
      return '';
    })();
    try {
      return await authPromise;
    } finally {
      authPromise = null;
    }
  }
  LMR.requestApiKey = requestApiKey;

  LMR.api = async function (path, options) {
    const opts = options || {};
    const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    if (S.apiKey) headers['X-API-Key'] = S.apiKey;
    let body = opts.body;
    if (body !== undefined && body !== null && !(body instanceof FormData) && typeof body !== 'string') {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, {
        method: opts.method || (body !== undefined ? 'POST' : 'GET'),
        headers,
        body,
        signal: opts.signal,
        cache: 'no-store',
      });
    } catch (error) {
      if (error && error.name === 'AbortError') throw error;
      throw new ApiError('Cannot reach the LM Runner server. Is it running?', 0, null);
    }
    if (response.status === 401 && !opts._retried) {
      const key = await requestApiKey();
      if (key) {
        return LMR.api(path, Object.assign({}, opts, { _retried: true }));
      }
    }
    const type = response.headers.get('content-type') || '';
    let payload = null;
    if (type.includes('application/json')) {
      try {
        payload = await response.json();
      } catch (_err) {
        payload = null;
      }
    } else if (opts.raw) {
      payload = await response.text();
    } else {
      const text = await response.text();
      payload = text ? { detail: text.slice(0, 500) } : null;
    }
    if (!response.ok) {
      if (response.status === 401) {
        showOffline('API key required. Click Reconnect to enter a valid key.');
      }
      throw new ApiError(detailText(payload, response.status), response.status, payload);
    }
    return payload;
  };
  LMR.get = (path) => LMR.api(path);
  LMR.post = (path, body) => LMR.api(path, { method: 'POST', body: body === undefined ? {} : body });
  LMR.patch = (path, body) => LMR.api(path, { method: 'PATCH', body: body || {} });
  LMR.del = (path) => LMR.api(path, { method: 'DELETE' });

  LMR.friendlyError = function (error) {
    if (!error) return 'Something went wrong';
    if (error instanceof ApiError) {
      if (error.status === 409 && error.payload && error.payload.blocked) {
        return error.payload.detail || error.message;
      }
      return error.message;
    }
    return error.message || String(error);
  };

  // --------------------------------------------------------------------- SSE
  function showOffline(text) {
    const banner = LMR.byId('offlineBanner');
    const label = LMR.byId('offlineText');
    if (!banner) return;
    banner.classList.remove('hidden');
    if (label && text) label.textContent = text;
  }
  LMR.showOffline = showOffline;
  LMR.hideOffline = function () {
    const banner = LMR.byId('offlineBanner');
    if (banner) banner.classList.add('hidden');
  };

  function dispatch(type, data) {
    if (typeof data.seq === 'number' && data.seq > S.lastEventId) {
      S.lastEventId = data.seq;
      sessionStorage.setItem('lmr_last_event', String(data.seq));
    }
    (S.eventHandlers[type] || []).forEach((fn) => {
      try {
        fn(data);
      } catch (error) {
        console.error('Event handler failed', type, error);
      }
    });
    (S.eventHandlers['*'] || []).forEach((fn) => {
      try {
        fn(type, data);
      } catch (error) {
        console.error('Wildcard event handler failed', error);
      }
    });
  }

  function reconnectEvents() {
    if (S.events) {
      try { S.events.close(); } catch (_err) { /* ignore */ }
      S.events = null;
    }
    const params = new URLSearchParams();
    params.set('last_event_id', String(S.lastEventId || 0));
    if (S.apiKey) params.set('key', S.apiKey);
    const source = new EventSource('/api/events?' + params.toString());
    S.events = source;
    source.onopen = () => {
      S.connected = true;
      LMR.hideOffline();
    };
    source.onerror = () => {
      if (S.connected) {
        S.connected = false;
        showOffline('Connection to the LM Runner server was lost. Reconnecting…');
      } else {
        showOffline('Connecting to the LM Runner server…');
      }
    };
    const types = ['job', 'token', 'content_reset', 'agent_step', 'backend', 'log', 'settings', 'server'];
    types.forEach((type) => {
      source.addEventListener(type, (event) => {
        let data = {};
        try { data = JSON.parse(event.data); } catch (_err) { return; }
        if (type === 'server' && data.status === 'stopped') {
          S.connected = false;
          showOffline('The LM Runner server stopped. Start it again from the desktop shortcut.');
        }
        dispatch(type, data);
      });
    });
    return source;
  }
  LMR.reconnectEvents = reconnectEvents;
  LMR.connectEvents = reconnectEvents;

  // ------------------------------------------------------------------- views
  const viewNames = ['chat', 'models', 'quantize', 'knowledge', 'skills', 'jobs', 'notifications', 'api', 'settings'];
  const viewLabels = {
    chat: 'Chat',
    models: 'Models',
    quantize: 'Quantize',
    knowledge: 'Knowledge',
    skills: 'Skills',
    jobs: 'Jobs',
    notifications: 'Notifications',
    api: 'API',
    settings: 'Settings',
  };
  LMR.showView = function (name, skipHash) {
    const view = viewNames.includes(name) ? name : 'chat';
    S.view = view;
    LMR.els('.view').forEach((el) => el.classList.toggle('active', el.id === 'view-' + view));
    LMR.els('#mainNav .nav-btn').forEach((btn) => btn.classList.toggle('active', btn.dataset.view === view));
    const crumb = LMR.byId('topbarCrumb');
    if (crumb) crumb.textContent = viewLabels[view] || 'Chat';
    if (!skipHash) {
      const target = '#/' + view;
      if (location.hash !== target) {
        history.replaceState(null, '', target);
      }
    }
    const module = LMR.views && LMR.views[view];
    if (module && module.refresh) {
      setTimeout(() => module.refresh(), 20);
    }
    closeSidebar();
    if (view === 'chat') {
      setTimeout(() => LMR.byId('chatInput')?.focus(), 80);
    }
  };

  LMR.initNavigation = function () {
    LMR.els('#mainNav .nav-btn').forEach((btn) => {
      btn.addEventListener('click', () => LMR.showView(btn.dataset.view));
    });
    window.addEventListener('hashchange', () => {
      const name = (location.hash || '').replace(/^#\/?/, '') || 'chat';
      if (viewNames.includes(name) && name !== S.view) LMR.showView(name, true);
    });
    LMR.byId('brandHome')?.addEventListener('click', (event) => {
      event.preventDefault();
      LMR.showView('chat');
    });
    LMR.byId('reconnectBtn')?.addEventListener('click', async () => {
      LMR.hideOffline();
      try {
        const health = await LMR.get('/api/health');
        S.lastHealth = health;
        S.authRequired = !!health.auth_required;
        if (health.auth_required) {
          const key = await requestApiKey();
          if (!key) return;
        }
        reconnectEvents();
        LMR.boot.refreshAll();
      } catch (error) {
        showOffline(LMR.friendlyError(error));
      }
    });
    LMR.byId('sidebarOpen')?.addEventListener('click', openSidebar);
    LMR.byId('sidebarClose')?.addEventListener('click', closeSidebar);
    LMR.byId('sidebarCollapse')?.addEventListener('click', () => applySidebarCollapsed(true));
    LMR.byId('sidebarExpandBtn')?.addEventListener('click', () => applySidebarCollapsed(false));
    applySidebarCollapsed(localStorage.getItem('lmr_sidebar_collapsed') === '1');
    LMR.byId('chatSideToggle2')?.addEventListener('click', openSidebar);
    LMR.byId('quickThemeBtn')?.addEventListener('click', () => LMR.toggleTheme());
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if ((S.settings && S.settings.theme) === 'system') LMR.applyTheme(S.settings);
    });
  };

  function openSidebar() {
    LMR.byId('appSidebar')?.classList.add('open');
  }
  function closeSidebar() {
    LMR.byId('appSidebar')?.classList.remove('open');
  }
  function applySidebarCollapsed(collapsed) {
    const shell = LMR.el('.app-shell');
    if (shell) shell.classList.toggle('sidebar-collapsed', !!collapsed);
    try { localStorage.setItem('lmr_sidebar_collapsed', collapsed ? '1' : '0'); } catch (_err) { /* ignore */ }
  }
  LMR.setSidebarCollapsed = applySidebarCollapsed;
  LMR.openSidebar = openSidebar;
  LMR.closeSidebar = closeSidebar;
  LMR.toggleChatSide = openSidebar;

  // ------------------------------------------------------------------- theme
  const THEME_PRESETS = ['#24d4ee', '#8b7cff', '#34d399', '#f59e0b', '#fb7185', '#60a5fa'];
  LMR.THEME_PRESETS = THEME_PRESETS;
  LMR.applyTheme = function (settings) {
    const prefs = settings || S.settings || {};
    const mode = ['dark', 'light', 'system'].includes(prefs.theme) ? prefs.theme : (localStorage.getItem('lmr_theme') || 'system');
    const resolved = mode === 'system'
      ? (window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark')
      : mode;
    const root = document.documentElement;
    root.dataset.theme = resolved;
    root.dataset.themeMode = mode;
    root.dataset.density = prefs.ui_density === 'compact' ? 'compact' : 'comfortable';
    const style = root.style;
    if (/^#[0-9a-f]{6}$/i.test(String(prefs.accent || ''))) style.setProperty('--accent', prefs.accent);
    style.setProperty('--font-scale', String(Number(prefs.font_scale) || 1));
    style.setProperty('--chat-width', String(Number(prefs.chat_width) || 900) + 'px');
    const icon = LMR.byId('quickThemeIcon');
    if (icon) icon.innerHTML = '<use href="#i-' + (resolved === 'light' ? 'moon' : 'sun') + '"/>';
    try { localStorage.setItem('lmr_theme', mode); } catch (_err) { /* ignore */ }
    return resolved;
  };
  LMR.resolvedTheme = function () {
    return document.documentElement.dataset.theme || 'dark';
  };
  LMR.toggleTheme = async function () {
    const next = LMR.resolvedTheme() === 'light' ? 'dark' : 'light';
    S.settings = Object.assign({}, S.settings || {}, { theme: next });
    LMR.applyTheme(S.settings);
    if (S.view === 'settings' && LMR.settings?.render) LMR.settings.render();
    try {
      const data = await LMR.patch('/api/settings', { theme: next });
      if (data.settings) S.settings = data.settings;
      LMR.toast(next === 'light' ? 'Light mode on' : 'Dark mode on', 'success', 1800);
    } catch (error) {
      LMR.toast('Theme saved locally only: ' + LMR.friendlyError(error), 'warn');
    }
  };

  // --------------------------------------------------------------- utilities
  LMR.copyText = async function (text) {
    try {
      await navigator.clipboard.writeText(text);
      LMR.toast('Copied to clipboard', 'success', 1800);
    } catch (_err) {
      const area = document.createElement('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand('copy');
        LMR.toast('Copied to clipboard', 'success', 1800);
      } catch (error) {
        LMR.toast('Could not copy', 'error');
      }
      area.remove();
    }
  };

  LMR.initGlobalHandlers = function () {
    document.addEventListener('click', (event) => {
      const copyBtn = event.target.closest('[data-copy-target]');
      if (copyBtn) {
        event.preventDefault();
        const target = LMR.byId(copyBtn.dataset.copyTarget);
        if (target) LMR.copyText(target.value || target.textContent || '');
        return;
      }
      const copyTextBtn = event.target.closest('[data-copy]');
      if (copyTextBtn) {
        event.preventDefault();
        LMR.copyText(copyTextBtn.dataset.copy || '');
      }
      const menuTrigger = event.target.closest('.menu-trigger');
      if (menuTrigger) {
        const menu = menuTrigger.closest('.menu');
        LMR.els('.menu.open').forEach((other) => {
          if (other !== menu) other.classList.remove('open');
        });
        menu?.classList.toggle('open');
        event.stopPropagation();
      } else if (!event.target.closest('.menu-panel')) {
        LMR.els('.menu.open').forEach((menu) => menu.classList.remove('open'));
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        if (LMR.hasModal()) {
          LMR.closeModal();
        } else {
          LMR.els('.menu.open').forEach((menu) => menu.classList.remove('open'));
        }
      }
      if (event.key === '/' && event.target.matches('body')) {
        event.preventDefault();
        LMR.showView('chat');
        LMR.byId('chatInput')?.focus();
      }
    });
    LMR.byId('backendChip')?.addEventListener('click', () => {
      if (LMR.models?.showBackendStatus) LMR.models.showBackendStatus();
      else LMR.showView('models');
    });
    LMR.byId('hwChip')?.addEventListener('click', () => {
      if (LMR.models?.showHardwareModal) LMR.models.showHardwareModal();
      else LMR.showView('models');
    });
  };

  // ------------------------------------------------------------- UI fragments
  LMR.emptyState = function (iconName, title, text, actionHtml) {
    return '<div class="empty-state">' + LMR.icon(iconName || 'info') +
      '<h3>' + LMR.esc(title || 'Nothing here') + '</h3>' +
      '<p>' + LMR.esc(text || '') + '</p>' +
      (actionHtml || '') + '</div>';
  };
  LMR.statusClass = function (status) {
    if (status === 'done') return 'done';
    if (status === 'running') return 'running';
    if (status === 'paused' || status === 'interrupted') return 'paused';
    if (status === 'error' || status === 'canceled') return 'error';
    return '';
  };
  LMR.statusLabel = function (status) {
    const map = {
      queued: 'Queued', running: 'Running', done: 'Done', paused: 'Paused',
      interrupted: 'Interrupted', error: 'Failed', canceled: 'Stopped',
    };
    return map[status] || status || 'Unknown';
  };
  LMR.jobIcon = function (type) {
    if (type === 'download') return 'download';
    if (type === 'generation') return 'chat';
    if (type === 'quantize') return 'quant';
    if (type === 'import') return 'upload';
    if (type === 'backend_install') return 'cpu';
    if (type === 'toolchain_install') return 'settings';
    return 'jobs';
  };
  LMR.progressHtml = function (value, cls) {
    const indeterminate = value === null || value === undefined;
    if (indeterminate) {
      return '<div class="bar indeterminate ' + (cls || '') + '"><div class="bar-fill"></div></div>';
    }
    const pct = LMR.clamp(Number(value || 0), 0, 100);
    return '<div class="bar ' + (cls || '') + '"><div class="bar-fill" style="width:' + pct.toFixed(1) + '%"></div></div>';
  };
  LMR.storeToggle = function (key, value) {
    try { localStorage.setItem(key, value); } catch (_err) { /* ignore */ }
  };

  LMR.QUANTS_FALLBACK = [
    { id: 'Q2_K', bits: 2, bpw: 2.63, label: '2-bit · tiny', note: 'Smallest usable. Imatrix helps a lot.' },
    { id: 'Q3_K_S', bits: 3, bpw: 3.0, label: '3-bit small', note: 'Very small, some quality loss.' },
    { id: 'Q3_K_M', bits: 3, bpw: 3.35, label: '3-bit balanced', note: 'Recommended for low-VRAM laptops.' },
    { id: 'Q3_K_L', bits: 3, bpw: 3.6, label: '3-bit large', note: 'Better quality, slightly larger.' },
    { id: 'IQ2_XXS', bits: 2, bpw: 2.06, label: 'IQ 2-bit', note: 'Extreme compression. Use imatrix.' },
    { id: 'IQ2_XS', bits: 2, bpw: 2.31, label: 'IQ 2-bit', note: 'Imatrix recommended.' },
    { id: 'IQ2_S', bits: 2, bpw: 2.5, label: 'IQ 2-bit', note: 'Imatrix recommended.' },
    { id: 'IQ3_XXS', bits: 3, bpw: 3.06, label: 'IQ 3-bit', note: 'Imatrix recommended.' },
    { id: 'IQ3_S', bits: 3, bpw: 3.44, label: 'IQ 3-bit', note: 'Imatrix recommended.' },
    { id: 'IQ3_M', bits: 3, bpw: 3.66, label: 'IQ 3-bit balanced', note: 'Imatrix recommended.' },
    { id: 'IQ4_XS', bits: 4, bpw: 4.25, label: 'IQ 4-bit', note: 'Great size/quality balance.' },
    { id: 'Q4_K_M', bits: 4, bpw: 4.85, label: '4-bit balanced', note: 'The usual default.' },
    { id: 'Q5_K_M', bits: 5, bpw: 5.67, label: '5-bit', note: 'Higher quality, larger.' },
    { id: 'Q6_K', bits: 6, bpw: 6.56, label: '6-bit', note: 'Near-original quality.' },
    { id: 'Q8_0', bits: 8, bpw: 8.5, label: '8-bit', note: 'Almost lossless, large.' },
  ];
  LMR.L = {};
})();
