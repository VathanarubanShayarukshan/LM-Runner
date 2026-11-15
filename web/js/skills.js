/* skills.js — markdown skills and slash commands. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  function skillCard(skill) {
    const active = S.skillIds.includes(skill.id);
    return '<div class="skill-card' + (skill.enabled === false ? ' disabled' : '') + '" data-skill-card="' + LMR.attr(skill.id) + '">' +
      '<div class="skill-top">' +
        '<div class="skill-ico">' + LMR.icon('spark') + '</div>' +
        '<div style="flex:1;min-width:0"><div class="skill-name">' + LMR.esc(skill.name) + '</div>' +
          '<div class="skill-id">/' + LMR.esc(skill.id) + '</div></div>' +
        '<button class="icon-btn danger" title="Delete skill" data-skill-delete="' + LMR.attr(skill.id) + '">' + LMR.icon('trash') + '</button>' +
      '</div>' +
      '<div class="skill-desc">' + LMR.esc(skill.description || 'No description') + '</div>' +
      '<div class="skill-foot">' +
        '<div class="left">' +
          '<button class="btn tiny' + (active ? ' primary' : '') + '" data-skill-use="' + LMR.attr(skill.id) + '">' +
            LMR.icon('chat') + (active ? 'Selected' : 'Use in chat') + '</button>' +
          '<button class="btn tiny ghost" data-skill-edit="' + LMR.attr(skill.id) + '">' + LMR.icon('edit') + 'Edit</button>' +
        '</div>' +
        '<label class="switch-row small" title="Enable or disable this skill"><input type="checkbox" data-skill-toggle="' + LMR.attr(skill.id) + '"' +
          (skill.enabled !== false ? ' checked' : '') + '><span>' + (skill.enabled !== false ? 'On' : 'Off') + '</span></label>' +
      '</div>' +
    '</div>';
  }

  function render() {
    const root = LMR.byId('skillsGrid');
    if (!root) return;
    if (!S.skills.length) {
      root.innerHTML = LMR.emptyState('spark', 'No skills yet', 'Create a Markdown skill and call it with a slash command in chat.',
        '<button class="btn primary" id="skillEmptyNew">' + LMR.icon('plus') + 'New skill</button>');
      root.querySelector('#skillEmptyNew')?.addEventListener('click', () => editSkill(null));
      return;
    }
    root.innerHTML = S.skills.map(skillCard).join('');
    root.querySelectorAll('[data-skill-edit]').forEach((btn) => {
      btn.addEventListener('click', () => editSkill(btn.dataset.skillEdit));
    });
    root.querySelectorAll('[data-skill-delete]').forEach((btn) => {
      btn.addEventListener('click', () => deleteSkill(btn.dataset.skillDelete));
    });
    root.querySelectorAll('[data-skill-use]').forEach((btn) => {
      btn.addEventListener('click', () => useSkill(btn.dataset.skillUse));
    });
    root.querySelectorAll('[data-skill-toggle]').forEach((input) => {
      input.addEventListener('change', () => toggleSkill(input.dataset.skillToggle, input.checked));
    });
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/skills');
      S.skills = data.skills || [];
      S.skillIds = S.skillIds.filter((id) => S.skills.some((skill) => skill.id === id));
      render();
      if (LMR.refreshKbsAndSkills) LMR.refreshKbsAndSkills();
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  function editSkill(skillId) {
    const existing = skillId ? S.skills.find((skill) => skill.id === skillId) : null;
    const handle = LMR.openModal({
      title: existing ? 'Edit skill' : 'New skill',
      subtitle: 'Skills are Markdown files in the skills folder. Invoke with /skill-id in a chat message.',
      size: 'wide',
      body:
        '<div class="form-grid two">' +
          '<label class="field"><span>Skill id <small>used as /slash-command</small></span><input id="skillId" ' + (existing ? 'readonly' : '') + ' placeholder="e.g. tamil-writer" value="' + LMR.attr(existing ? existing.id : '') + '"></label>' +
          '<label class="field"><span>Display name</span><input id="skillName" placeholder="Tamil Writer" value="' + LMR.attr(existing ? existing.name : '') + '"></label>' +
        '</div>' +
        '<label class="field"><span>Description</span><input id="skillDescription" placeholder="What this skill should make the model do" value="' + LMR.attr(existing ? existing.description : '') + '"></label>' +
        '<label class="field"><span>Instructions (Markdown)</span><textarea id="skillBody" rows="12" placeholder="# Role&#10;&#10;When this skill is active…">' + LMR.esc(existing ? existing.body : '') + '</textarea></label>' +
        '<div class="notice small">' + LMR.icon('info') + '<span>Keep skills focused. The entire body is injected into the model context when selected.</span></div>',
      footer: '<button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="save">' + LMR.icon('check') + 'Save skill</button>',
    });
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    handle.foot.querySelector('[data-act="save"]').addEventListener('click', async () => {
      const id = handle.body.querySelector('#skillId').value.trim();
      const name = handle.body.querySelector('#skillName').value.trim();
      const description = handle.body.querySelector('#skillDescription').value.trim();
      const bodyText = handle.body.querySelector('#skillBody').value.trim();
      if (!id) { handle.body.querySelector('#skillId').focus(); return; }
      if (!bodyText) { handle.body.querySelector('#skillBody').focus(); return; }
      let body = bodyText;
      if (!body.startsWith('---')) {
        body = '---\nname: ' + (name || LMR.titleCase(id)) + '\ndescription: ' + (description || '') + '\n---\n\n' + bodyText;
      }
      try {
        if (existing) {
          await LMR.api('/api/skills/' + encodeURIComponent(existing.id), { method: 'PUT', body: { body, name, description } });
        } else {
          await LMR.post('/api/skills', { id, name, description, body });
        }
        handle.close();
        await refresh();
        LMR.toast(existing ? 'Skill saved' : 'Skill created', 'success');
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    });
  }

  async function deleteSkill(skillId) {
    const skill = S.skills.find((item) => item.id === skillId);
    const ok = await LMR.confirmDialog({
      title: 'Delete skill',
      message: 'Delete the skill “' + ((skill && skill.name) || skillId) + '”?',
      detail: 'The Markdown file is removed from the skills folder.',
      confirmText: 'Delete skill',
      danger: true,
    });
    if (!ok) return;
    try {
      await LMR.del('/api/skills/' + encodeURIComponent(skillId));
      S.skillIds = S.skillIds.filter((id) => id !== skillId);
      LMR.storeToggle('lmr_skills', JSON.stringify(S.skillIds));
      await refresh();
      LMR.toast('Skill deleted', 'success');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function toggleSkill(skillId, enabled) {
    try {
      await LMR.api('/api/skills/' + encodeURIComponent(skillId), { method: 'PATCH', body: { enabled } });
      const skill = S.skills.find((item) => item.id === skillId);
      if (skill) skill.enabled = enabled;
      if (!enabled) {
        S.skillIds = S.skillIds.filter((id) => id !== skillId);
        LMR.storeToggle('lmr_skills', JSON.stringify(S.skillIds));
      }
      render();
      if (LMR.refreshKbsAndSkills) LMR.refreshKbsAndSkills();
      LMR.toast(enabled ? 'Skill enabled' : 'Skill disabled', 'success', 1800);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
      await refresh();
    }
  }

  function useSkill(skillId) {
    const skill = S.skills.find((item) => item.id === skillId);
    if (!skill) return;
    if (skill.enabled === false) {
      LMR.toast('Enable this skill first', 'warn');
      return;
    }
    if (!S.skillIds.includes(skillId)) {
      S.skillIds.push(skillId);
      LMR.storeToggle('lmr_skills', JSON.stringify(S.skillIds));
    }
    LMR.showView('chat');
    const input = LMR.byId('chatInput');
    if (input && !input.value.trim()) {
      input.value = '/' + skillId + ' ';
      input.dispatchEvent(new Event('input'));
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
    LMR.toast('Skill “' + skill.name + '” selected', 'success', 2000);
  }

  function importSkills() {
    const input = LMR.byId('skillFileInput');
    if (input) {
      input.value = '';
      input.click();
    }
  }

  async function importFiles(files) {
    if (!files || !files.length) return;
    let imported = 0;
    for (const file of Array.from(files)) {
      try {
        const body = await file.text();
        const id = file.name.replace(/\.md$/i, '');
        await LMR.post('/api/skills', { id, name: LMR.titleCase(id), description: '', body });
        imported += 1;
      } catch (error) {
        LMR.toast(file.name + ': ' + LMR.friendlyError(error), 'error', 7000);
      }
    }
    if (imported) {
      await refresh();
      LMR.toast(imported + ' skill' + (imported === 1 ? '' : 's') + ' imported', 'success');
    }
  }

  LMR.skills = { refresh };

  function init() {
    LMR.byId('newSkillBtn')?.addEventListener('click', () => editSkill(null));
    const actions = LMR.byId('newSkillBtn')?.parentElement;
    if (actions) {
      const btn = document.createElement('button');
      btn.className = 'btn';
      btn.id = 'importSkillBtn';
      btn.innerHTML = LMR.icon('upload') + 'Import .md';
      btn.addEventListener('click', importSkills);
      actions.insertBefore(btn, LMR.byId('newSkillBtn'));
    }
    LMR.byId('skillFileInput')?.addEventListener('change', (event) => importFiles(event.target.files));
  }

  LMR.views = LMR.views || {};
  LMR.views.skills = { refresh };
  LMR.initSkills = init;
})();
