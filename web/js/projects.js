/* projects.js — project folders with instructions, default model and knowledge. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  function projectById(id) {
    return S.projects.find((project) => project.id === id) || null;
  }

  function refreshListRoot() {
    const root = LMR.byId('projectList');
    if (root && !S.projects.length) {
      root.innerHTML = '<div class="project-empty">Projects keep instructions, a default model and knowledge bases together.</div>';
      return false;
    }
    return true;
  }

  function render() {
    const root = LMR.byId('projectList');
    if (!root) return;
    if (!S.projects.length) {
      root.innerHTML = '<div class="project-empty">Projects keep instructions, a default model and knowledge bases together.</div>';
    } else {
      const allChats = '<button class="project-item' + (S.currentProjectId ? '' : ' active') + '" data-project-id="">' +
        '<span class="pi-ico">' + LMR.icon('chat') + '</span>' +
        '<span class="pi-body"><span class="pi-name">All chats</span><span class="pi-meta">' + S.chats.length + ' total</span></span>' +
      '</button>';
      root.innerHTML = allChats + S.projects.map((project) => {
        const active = project.id === S.currentProjectId;
        return '<button class="project-item' + (active ? ' active' : '') + '" data-project-id="' + LMR.attr(project.id) + '">' +
          '<span class="pi-ico">' + LMR.icon('folder') + '</span>' +
          '<span class="pi-body">' +
            '<span class="pi-name">' + LMR.esc(project.name) + '</span>' +
            '<span class="pi-meta">' + (project.chat_count || 0) + ' chat' + (project.chat_count === 1 ? '' : 's') + '</span>' +
          '</span>' +
          '<span class="icon-btn pi-edit" data-project-edit="' + LMR.attr(project.id) + '" title="Edit project">' + LMR.icon('edit') + '</span>' +
        '</button>';
      }).join('');
    }
    const label = LMR.byId('chatListLabel');
    if (label) label.textContent = S.currentProject ? S.currentProject.name : 'Chats';
    renderChatBadge();
  }

  function renderChatBadge() {
    const badge = LMR.byId('chatProjectBadge');
    if (!badge) return;
    const project = S.currentProject;
    if (!project) {
      badge.classList.add('hidden');
      badge.textContent = '';
      return;
    }
    badge.classList.remove('hidden');
    badge.innerHTML = LMR.icon('folder') + '<span>' + LMR.esc(project.name) + '</span>';
    badge.title = 'Project: ' + project.name + ' — click to edit';
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/projects');
      S.projects = data.projects || [];
    } catch (error) {
      console.warn('Project refresh failed', error);
      return;
    }
    if (S.currentProjectId && !projectById(S.currentProjectId)) {
      S.currentProjectId = '';
      localStorage.removeItem('lmr_project');
    }
    S.currentProject = projectById(S.currentProjectId);
    render();
  }

  function setActiveProject(project) {
    S.currentProjectId = project ? project.id : '';
    S.currentProject = project || null;
    try {
      if (S.currentProjectId) localStorage.setItem('lmr_project', S.currentProjectId);
      else localStorage.removeItem('lmr_project');
    } catch (_err) { /* ignore */ }
    if (project && project.model) {
      S.selectedModel = project.model;
      LMR.storeToggle('lmr_model', project.model);
    }
    render();
    if (LMR.chat?.refresh) LMR.chat.refresh();
  }

  function openProject(projectId) {
    const project = projectById(projectId);
    if (!project) {
      clearProject();
      return;
    }
    const changed = projectId !== S.currentProjectId;
    setActiveProject(project);
    if (changed) LMR.newChat?.();
    LMR.showView('chat');
  }

  function clearProject() {
    setActiveProject(null);
    LMR.newChat?.();
    LMR.showView('chat');
  }

  LMR.projects = { refresh, render, openProject, clearProject, openDialog: null };

  // ---------------------------------------------------------------- dialog
  function modelOptions(selected) {
    const options = ['<option value="">Use the chat model</option>'];
    let found = !selected;
    const locals = S.models.filter((model) => model.format === 'gguf');
    if (locals.length) {
      options.push('<optgroup label="Local GGUF">' + locals.map((model) => {
        const ref = 'local:' + model.id;
        if (ref === selected) found = true;
        return '<option value="' + LMR.attr(ref) + '"' + (ref === selected ? ' selected' : '') + '>' +
          LMR.esc(model.name) + (model.quant ? ' · ' + LMR.esc(model.quant) : '') + '</option>';
      }).join('') + '</optgroup>');
    }
    const providers = (S.settings && S.settings.providers) || [];
    providers.forEach((provider) => {
      const models = Array.isArray(provider.models) ? provider.models : [];
      if (!models.length) return;
      options.push('<optgroup label="' + LMR.attr(provider.name || provider.id) + '">' + models.map((model) => {
        const name = typeof model === 'string' ? model : model.id || model.name || '';
        const ref = 'ext:' + provider.id + ':' + name;
        if (ref === selected) found = true;
        return '<option value="' + LMR.attr(ref) + '"' + (ref === selected ? ' selected' : '') + '>' + LMR.esc(name) + '</option>';
      }).join('') + '</optgroup>');
    });
    if (!found && selected) {
      options.push('<option value="' + LMR.attr(selected) + '" selected>' + LMR.esc(selected) + '</option>');
    }
    return options.join('');
  }

  function knowledgeOptions(selectedIds) {
    if (!S.kbs.length) {
      return '<div class="notice small">' + LMR.icon('book') + '<span>No knowledge bases yet. Create one from the Knowledge page and it will appear here.</span></div>';
    }
    return '<div class="kb-checks">' + S.kbs.map((kb) =>
      '<label class="menu-item"><input type="checkbox" value="' + LMR.attr(kb.id) + '"' +
        (selectedIds.includes(kb.id) ? ' checked' : '') + '>' +
        '<span>' + LMR.esc(kb.name) + '<small>' + (kb.documents || 0) + ' docs · ' + (kb.chunks || 0) + ' chunks</small></span></label>'
    ).join('') + '</div>';
  }

  function openDialog(project) {
    const editing = !!project;
    const current = project || { name: '', description: '', instructions: '', model: '', kb_ids: [] };
    const handle = LMR.openModal({
      title: editing ? 'Edit project' : 'New project',
      subtitle: 'Project instructions and defaults are applied to every new chat inside it.',
      size: 'wide',
      body:
        '<div class="form-grid two">' +
          '<label class="field"><span>Project name</span><input id="projName" maxlength="120" placeholder="e.g. LM Runner app" value="' + LMR.attr(current.name) + '"></label>' +
          '<label class="field"><span>Default model <small>optional</small></span><select id="projModel" class="select">' + modelOptions(current.model || '') + '</select></label>' +
        '</div>' +
        '<label class="field"><span>Description <small>optional</small></span><input id="projDesc" placeholder="What this project is about" value="' + LMR.attr(current.description) + '"></label>' +
        '<label class="field"><span>Project instructions <small>sent as the system prompt</small></span><textarea id="projInstructions" rows="5" placeholder="e.g. You are helping build a local LLM app. Prefer TypeScript. Answer in Tamil unless code is requested.">' + LMR.esc(current.instructions) + '</textarea></label>' +
        '<div class="field"><span>Knowledge bases <small>used by default</small></span>' + knowledgeOptions(current.kb_ids || []) + '</div>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Chats in a project stay grouped in the sidebar. You can move an existing chat into this project from its chat settings later.</span></div>',
      footer:
        (editing ? '<button class="btn danger" data-act="delete" style="margin-right:auto">' + LMR.icon('trash') + 'Delete</button>' : '') +
        '<button class="btn" data-act="cancel">Cancel</button>' +
        '<button class="btn primary" data-act="save">' + LMR.icon('check') + (editing ? 'Save project' : 'Create project') + '</button>',
    });
    const saveBtn = handle.foot.querySelector('[data-act="save"]');
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());

    const values = () => ({
      name: handle.body.querySelector('#projName').value.trim(),
      description: handle.body.querySelector('#projDesc').value.trim(),
      instructions: handle.body.querySelector('#projInstructions').value,
      model: handle.body.querySelector('#projModel').value,
      kb_ids: Array.from(handle.body.querySelectorAll('.kb-checks input:checked')).map((input) => input.value),
    });

    saveBtn.addEventListener('click', async () => {
      const payload = values();
      if (!payload.name) {
        LMR.toast('Give the project a name', 'warn');
        handle.body.querySelector('#projName').focus();
        return;
      }
      saveBtn.disabled = true;
      saveBtn.innerHTML = '<span class="spinner"></span>Saving…';
      try {
        const data = editing
          ? await LMR.patch('/api/projects/' + encodeURIComponent(project.id), payload)
          : await LMR.post('/api/projects', payload);
        handle.close();
        await refresh();
        const created = data.project;
        if (created) {
          setActiveProject(created);
          if (!editing) LMR.newChat?.();
          render();
          LMR.toast(editing ? 'Project saved' : 'Project created', 'success');
        }
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
        saveBtn.disabled = false;
        saveBtn.innerHTML = LMR.icon('check') + (editing ? 'Save project' : 'Create project');
      }
    });

    const deleteBtn = handle.foot.querySelector('[data-act="delete"]');
    deleteBtn?.addEventListener('click', async () => {
      const ok = await LMR.confirmDialog({
        title: 'Delete project',
        message: 'Delete “' + project.name + '”?',
        detail: 'Chats inside it are kept and move back to the normal chat list. Knowledge bases, models and files are not deleted.',
        confirmText: 'Delete project',
        danger: true,
      });
      if (!ok) return;
      try {
        await LMR.del('/api/projects/' + encodeURIComponent(project.id));
        handle.close();
        if (S.currentProjectId === project.id) setActiveProject(null);
        await refresh();
        LMR.toast('Project deleted', 'success');
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }
  LMR.projects.openDialog = openDialog;

  // -------------------------------------------------------------------- init
  function init() {
    LMR.byId('newProjectBtn')?.addEventListener('click', () => openDialog(null));
    LMR.byId('newChatSideBtn')?.addEventListener('click', () => {
      LMR.newChat?.();
      LMR.showView('chat');
    });
    LMR.byId('chatProjectBadge')?.addEventListener('click', () => {
      if (S.currentProject) openDialog(S.currentProject);
    });
    LMR.byId('projectList')?.addEventListener('click', (event) => {
      const edit = event.target.closest('[data-project-edit]');
      if (edit) {
        event.stopPropagation();
        openDialog(projectById(edit.dataset.projectEdit));
        return;
      }
      const item = event.target.closest('[data-project-id]');
      if (item) openProject(item.dataset.projectId);
    });
  }

  LMR.initProjects = init;
  LMR.views = LMR.views || {};
  LMR.views.projects = { refresh };
})();
