/* knowledge.js — local RAG knowledge bases, uploads and BM25 search. */
'use strict';

(function () {
  const LMR = window.LMR;
  const S = LMR.state;

  function renderKbList() {
    const root = LMR.byId('kbList');
    if (!root) return;
    if (!S.kbs.length) {
      root.innerHTML = '<div class="side-empty">No knowledge bases.<br>Create one to add documents.</div>';
      return;
    }
    root.innerHTML = S.kbs.map((kb) =>
      '<div class="kb-item' + (kb.id === S.currentKbId ? ' active' : '') + '" data-kb-id="' + LMR.attr(kb.id) + '">' +
        '<div class="kb-name"><span>' + LMR.esc(kb.name) + '</span></div>' +
        '<div class="kb-meta">' + (kb.documents || 0) + ' docs · ' + (kb.chunks || 0) + ' chunks</div>' +
      '</div>'
    ).join('');
    root.querySelectorAll('[data-kb-id]').forEach((item) => {
      item.addEventListener('click', () => selectKb(item.dataset.kbId));
    });
  }

  function renderEmptyDetail() {
    const root = LMR.byId('kbDetail');
    if (!root) return;
    root.innerHTML = '<div class="empty-state">' + LMR.icon('book') +
      '<h3>Select a knowledge base</h3><p>Create one, upload files, then enable it in chat.</p></div>';
  }

  function docTable(docs) {
    if (!docs.length) {
      return '<div class="empty-state" style="padding:24px 10px">' + LMR.icon('folder') +
        '<h3>No documents yet</h3><p>Upload text, Markdown, code, PDF or DOCX files.</p></div>';
    }
    return '<table class="doc-table"><thead><tr><th>Document</th><th>Size</th><th>Chunks</th><th>Added</th><th></th></tr></thead><tbody>' +
      docs.map((doc) =>
        '<tr><td title="' + LMR.attr(doc.path || '') + '">' + LMR.esc(doc.name) + '</td>' +
        '<td>' + LMR.fmtBytes(doc.size_bytes) + '</td>' +
        '<td>' + (doc.chunks || 0) + '</td>' +
        '<td>' + LMR.esc(LMR.fmtDate(doc.created_at, true)) + '</td>' +
        '<td style="text-align:right"><button class="icon-btn danger" title="Delete document" data-doc-delete="' + LMR.attr(doc.id) + '">' + LMR.icon('trash') + '</button></td></tr>'
      ).join('') + '</tbody></table>';
  }

  function renderDetail() {
    const root = LMR.byId('kbDetail');
    if (!root) return;
    const kb = S.currentKb;
    if (!kb) {
      renderEmptyDetail();
      return;
    }
    root.innerHTML =
      '<div class="kb-head-row">' +
        '<div><h1 style="font-size:20px;margin:0 0 3px">' + LMR.esc(kb.name) + '</h1>' +
          '<p class="muted small-text">' + LMR.esc(kb.description || 'No description') + '</p></div>' +
        '<div class="page-actions">' +
          '<button class="btn tiny" id="kbUploadBtn">' + LMR.icon('upload') + 'Upload files</button>' +
          '<button class="btn tiny danger-ghost" id="kbDeleteBtn">' + LMR.icon('trash') + 'Delete base</button>' +
        '</div>' +
      '</div>' +
      '<div class="verdict-grid" style="margin:0 0 14px">' +
        '<div class="verdict-stat"><div class="vs-label">Documents</div><div class="vs-value">' + (S.currentDocuments.length || 0) + '</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">Chunks</div><div class="vs-value">' + (kb.chunks || 0) + '</div></div>' +
        '<div class="verdict-stat"><div class="vs-label">Search</div><div class="vs-value">BM25 · local</div></div>' +
      '</div>' +
      '<div class="dropzone" id="kbDropzone">' + LMR.icon('upload') +
        '<div><b>Drop files here</b> or click to upload</div>' +
        '<div class="hint">Text, Markdown, code, CSV, HTML, PDF, DOCX · max 200 MB each</div>' +
      '</div>' +
      '<div class="upload-row">' +
        '<input id="kbPathInput" placeholder="…or ingest a file or folder path (PDF/DOCX/TXT supported)" style="flex:1">' +
        '<button class="btn" id="kbIngestBtn">' + LMR.icon('plus') + 'Add path</button>' +
      '</div>' +
      '<div id="kbDocs">' + docTable(S.currentDocuments) + '</div>' +
      '<hr class="sep">' +
      '<h2>Test retrieval</h2>' +
      '<div class="search-row" style="margin-top:8px">' +
        '<div class="input-icon">' + LMR.icon('search') + '<input id="kbSearchInput" placeholder="Ask a question to see matching chunks…"></div>' +
        '<button class="btn" id="kbSearchBtn">Search</button>' +
      '</div>' +
      '<div id="kbSearchResults" class="rag-results"></div>';

    root.querySelector('#kbUploadBtn')?.addEventListener('click', () => openFilePicker(kb.id));
    root.querySelector('#kbDropzone')?.addEventListener('click', () => openFilePicker(kb.id));
    const drop = root.querySelector('#kbDropzone');
    ['dragenter', 'dragover'].forEach((type) => drop?.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.add('drag');
    }));
    ['dragleave', 'drop'].forEach((type) => drop?.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.remove('drag');
    }));
    drop?.addEventListener('drop', (event) => {
      const files = event.dataTransfer?.files;
      if (files && files.length) uploadFiles(kb.id, files);
    });
    root.querySelector('#kbDeleteBtn')?.addEventListener('click', () => deleteKb(kb.id));
    root.querySelector('#kbIngestBtn')?.addEventListener('click', () => ingestPath(kb.id));
    root.querySelector('#kbPathInput')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); ingestPath(kb.id); }
    });
    root.querySelector('#kbSearchBtn')?.addEventListener('click', () => searchKb(kb.id));
    root.querySelector('#kbSearchInput')?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); searchKb(kb.id); }
    });
    root.querySelectorAll('[data-doc-delete]').forEach((btn) => {
      btn.addEventListener('click', () => deleteDocument(btn.dataset.docDelete));
    });
  }

  async function refresh() {
    try {
      const data = await LMR.get('/api/rag/kbs');
      S.kbs = data.kbs || [];
    } catch (error) {
      S.kbs = [];
      LMR.toast(LMR.friendlyError(error), 'error');
    }
    renderKbList();
    if (S.currentKbId) {
      const exists = S.kbs.some((kb) => kb.id === S.currentKbId);
      if (exists) await loadKb(S.currentKbId, true);
      else {
        S.currentKbId = null;
        S.currentKb = null;
        S.currentDocuments = [];
        renderEmptyDetail();
      }
    } else if (S.kbs.length) {
      await loadKb(S.kbs[0].id, true);
    } else {
      renderEmptyDetail();
    }
    renderKbList();
  }

  async function loadKb(id, quiet) {
    try {
      const data = await LMR.get('/api/rag/kbs/' + encodeURIComponent(id));
      S.currentKbId = id;
      S.currentKb = data.kb;
      S.currentDocuments = data.documents || [];
      renderKbList();
      renderDetail();
      if (!quiet) LMR.showView('knowledge');
    } catch (error) {
      if (!quiet) LMR.toast(LMR.friendlyError(error), 'error');
    }
  }
  LMR.loadKb = loadKb;

  function selectKb(id) {
    loadKb(id);
  }

  function newKb() {
    const handle = LMR.openModal({
      title: 'New knowledge base',
      subtitle: 'A private, local collection of documents for retrieval-augmented answers.',
      body:
        '<label class="field"><span>Name</span><input id="kbName" placeholder="e.g. Product docs, Tamil corpus, API notes"></label>' +
        '<label class="field"><span>Description <small>optional</small></span><textarea id="kbDescription" rows="3" placeholder="What is inside?"></textarea></label>',
      footer: '<button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="create">' + LMR.icon('plus') + 'Create</button>',
    });
    const nameInput = handle.body.querySelector('#kbName');
    handle.foot.querySelector('[data-act="cancel"]').addEventListener('click', () => handle.close());
    const submit = async () => {
      const name = nameInput.value.trim();
      if (!name) { nameInput.focus(); return; }
      try {
        const data = await LMR.post('/api/rag/kbs', {
          name,
          description: handle.body.querySelector('#kbDescription').value.trim(),
        });
        handle.close();
        await refresh();
        await loadKb(data.kb.id, true);
        LMR.toast('Knowledge base created', 'success');
      } catch (error) {
        LMR.toast(LMR.friendlyError(error), 'error');
      }
    };
    handle.foot.querySelector('[data-act="create"]').addEventListener('click', submit);
    nameInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); submit(); }
    });
  }

  async function deleteKb(id) {
    const kb = S.kbs.find((item) => item.id === id) || S.currentKb;
    const ok = await LMR.confirmDialog({
      title: 'Delete knowledge base',
      message: 'Delete “' + ((kb && kb.name) || 'this knowledge base') + '” and all of its documents and chunks?',
      detail: 'Uploaded copies in the LM Runner knowledge folder are removed. This cannot be undone.',
      confirmText: 'Delete base',
      danger: true,
    });
    if (!ok) return;
    try {
      await LMR.del('/api/rag/kbs/' + encodeURIComponent(id));
      if (S.currentKbId === id) {
        S.currentKbId = null;
        S.currentKb = null;
        S.currentDocuments = [];
      }
      S.ragKbIds = S.ragKbIds.filter((value) => value !== id);
      LMR.storeToggle('lmr_rag_kbs', JSON.stringify(S.ragKbIds));
      await refresh();
      LMR.toast('Knowledge base deleted', 'success');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  function openFilePicker(kbId) {
    const input = LMR.byId('kbFileInput');
    if (!input) return;
    input.dataset.kbId = kbId;
    input.value = '';
    input.click();
  }

  async function uploadFiles(kbId, files) {
    if (!files || !files.length) return;
    const form = new FormData();
    Array.from(files).forEach((file) => form.append('files', file));
    LMR.toast('Uploading ' + files.length + ' file' + (files.length === 1 ? '' : 's') + '…', 'info');
    try {
      const data = await LMR.api('/api/rag/kbs/' + encodeURIComponent(kbId) + '/upload', { method: 'POST', body: form });
      const count = (data.documents || []).length;
      if (count) LMR.toast(count + ' document' + (count === 1 ? '' : 's') + ' added', 'success');
      (data.errors || []).forEach((err) => LMR.toast((err.file || 'File') + ': ' + err.error, 'error', 8000));
      await refresh();
      if (S.currentKbId === kbId) await loadKb(kbId, true);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function ingestPath(kbId) {
    const input = LMR.byId('kbPathInput');
    const path = (input?.value || '').trim();
    if (!path) { input?.focus(); return; }
    try {
      await LMR.post('/api/rag/kbs/' + encodeURIComponent(kbId) + '/ingest', { path, copy: true });
      input.value = '';
      LMR.toast('Document added to knowledge base', 'success');
      await refresh();
      if (S.currentKbId === kbId) await loadKb(kbId, true);
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function deleteDocument(docId) {
    const ok = await LMR.confirmDialog({
      title: 'Delete document',
      message: 'Remove this document and its chunks from the knowledge base?',
      confirmText: 'Delete',
      danger: true,
    });
    if (!ok) return;
    try {
      await LMR.del('/api/rag/documents/' + encodeURIComponent(docId));
      await refresh();
      if (S.currentKbId) await loadKb(S.currentKbId, true);
      LMR.toast('Document deleted', 'success');
    } catch (error) {
      LMR.toast(LMR.friendlyError(error), 'error');
    }
  }

  async function searchKb(kbId) {
    const input = LMR.byId('kbSearchInput');
    const query = (input?.value || '').trim();
    const results = LMR.byId('kbSearchResults');
    if (!results) return;
    if (!query) { input?.focus(); return; }
    results.innerHTML = '<div class="search-loading"><span class="spinner"></span>Searching chunks…</div>';
    try {
      const data = await LMR.post('/api/rag/search', { kb_ids: [kbId], query, top_k: 5 });
      if (!data.results.length) {
        results.innerHTML = '<div class="hf-empty">No matching chunks. Try different keywords.</div>';
        return;
      }
      results.innerHTML = data.results.map((hit) =>
        '<div class="rag-hit"><div class="rh-top"><span>' + LMR.esc(hit.document) + ' · chunk ' + (Number(hit.chunk || 0) + 1) + '</span>' +
          '<span class="rh-score">' + Number(hit.score || 0).toFixed(3) + '</span></div>' +
          '<div class="rh-text">' + LMR.esc(hit.text || '') + '</div></div>'
      ).join('');
    } catch (error) {
      results.innerHTML = '<div class="notice error">' + LMR.icon('warning') + '<span>' + LMR.esc(LMR.friendlyError(error)) + '</span></div>';
    }
  }

  LMR.knowledge = { refresh, uploadFiles };

  function init() {
    LMR.byId('newKbBtn')?.addEventListener('click', newKb);
    LMR.byId('kbFileInput')?.addEventListener('change', (event) => {
      const kbId = event.target.dataset.kbId || S.currentKbId;
      if (kbId && event.target.files?.length) uploadFiles(kbId, event.target.files);
    });
  }

  LMR.views = LMR.views || {};
  LMR.views.knowledge = { refresh };
  LMR.initKnowledge = init;
})();
