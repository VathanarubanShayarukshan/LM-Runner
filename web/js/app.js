/* app.js — boot sequence, module wiring and connection supervision. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;
  let booting = false;
  let heartbeatTimer = null;
  let offline = false;

  const viewNames = ['chat', 'models', 'quantize', 'knowledge', 'skills', 'jobs', 'notifications', 'api', 'settings'];

  function initialView() {
    const name = (location.hash || '').replace(/^#\/?/, '');
    return viewNames.includes(name) ? name : 'chat';
  }

  function initModules() {
    const initializers = [
      ['global', LMR.initGlobalHandlers],
      ['navigation', LMR.initNavigation],
      ['projects', LMR.initProjects],
      ['chat', LMR.chat && LMR.chat.init],
      ['models', LMR.initModels],
      ['quantize', LMR.initQuantize],
      ['knowledge', LMR.initKnowledge],
      ['skills', LMR.initSkills],
      ['jobs', LMR.initJobs],
      ['notifications', LMR.initNotifications],
      ['settings', LMR.initSettings],
    ];
    initializers.forEach(([name, fn]) => {
      if (typeof fn !== 'function') {
        console.warn('Missing initializer:', name);
        return;
      }
      try {
        fn();
      } catch (error) {
        console.error('Failed to initialize ' + name, error);
      }
    });
  }

  async function checkHealth() {
    const health = await LMR.get('/api/health');
    S.lastHealth = health;
    S.authRequired = !!health.auth_required;
    return health;
  }

  async function loadEverything() {
    await LMR.settings.refresh();
    if (!S.settings) {
      throw new Error('Could not load settings from the server.');
    }
    if (LMR.applyTheme) LMR.applyTheme(S.settings);
    if (LMR.projects?.refresh) await LMR.projects.refresh();
    await Promise.allSettled([
      LMR.models.refresh(),
      LMR.chat.refresh(),
      LMR.jobs.refresh(),
      LMR.refreshKbsAndSkills(),
      LMR.settings.refreshApiView(),
    ]);
  }

  async function restoreChat() {
    const lastId = (S.settings && S.settings.last_chat_id) || '';
    if (lastId && S.chats.some((chat) => chat.id === lastId)) {
      await LMR.chat.openChat(lastId, { quiet: true });
      return;
    }
    if (S.chats.length) {
      await LMR.chat.openChat(S.chats[0].id, { quiet: true });
      return;
    }
    LMR.newChat();
  }

  async function boot() {
    if (booting) return;
    booting = true;
    const view = initialView();
    try {
      let health;
      try {
        health = await checkHealth();
      } catch (error) {
        offline = true;
        LMR.showOffline('Cannot reach the LM Runner server. Start it from the desktop shortcut, then press Reconnect.');
        return;
      }
      if (health.auth_required && !S.apiKey) {
        const key = await LMR.requestApiKey();
        if (!key) {
          LMR.showOffline('This server requires an API key. Press Reconnect to enter it.');
          return;
        }
      }
      LMR.hideOffline();
      offline = false;
      LMR.connectEvents();
      await loadEverything();
      LMR.showView(view, true);
      if (view === 'chat') await restoreChat();
      else if (LMR.chat) {
        // Keep a chat ready in the background without switching views.
        const lastId = (S.settings && S.settings.last_chat_id) || '';
        if (lastId && S.chats.some((chat) => chat.id === lastId)) {
          LMR.chat.openChat(lastId, { quiet: true });
        }
      }
      document.documentElement.dataset.lmrReady = '1';
      if (S.view === 'chat') setTimeout(() => LMR.byId('chatInput')?.focus(), 180);
    } catch (error) {
      console.error('Boot failed', error);
      offline = true;
      LMR.showOffline(LMR.friendlyError(error) + ' Press Reconnect to try again.');
    } finally {
      booting = false;
    }
  }

  async function refreshAll() {
    try {
      const health = await checkHealth();
      if (health.auth_required && !S.apiKey) {
        const key = await LMR.requestApiKey();
        if (!key) return;
      }
      LMR.hideOffline();
      offline = false;
      LMR.connectEvents();
      await loadEverything();
      LMR.showView(S.view || 'chat', true);
    } catch (error) {
      offline = true;
      LMR.showOffline(LMR.friendlyError(error));
    }
  }

  async function heartbeat() {
    if (booting || document.hidden) return;
    try {
      const health = await checkHealth();
      if (offline) {
        offline = false;
        LMR.hideOffline();
        LMR.connectEvents();
        await loadEverything();
      }
      S.lastHealth = health;
    } catch (_error) {
      if (!offline) {
        offline = true;
        LMR.showOffline('Connection lost. Waiting for the LM Runner server…');
      }
    }
  }

  LMR.boot = { boot, refreshAll, checkHealth };

  function wireEvents() {
    LMR.onEvent('server', (data) => {
      if (data.status === 'stopped') {
        offline = true;
        LMR.showOffline('The LM Runner server is stopping. Start it again from the desktop shortcut.');
      } else if (data.status === 'started') {
        LMR.hideOffline();
        offline = false;
        if (!booting) loadEverything();
      }
    });
    window.addEventListener('online', () => heartbeat());
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && offline) heartbeat();
    });
    // If the server restarts, EventSource reconnects and onopen clears the banner.
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    heartbeatTimer = setInterval(heartbeat, 15000);
  }

  function start() {
    if (LMR.applyTheme) LMR.applyTheme(S.settings);
    initModules();
    wireEvents();
    boot();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
