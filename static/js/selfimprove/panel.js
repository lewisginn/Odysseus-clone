// Fork: Self-Improve panel (FORK_NOTES.md). Instructions tab: version history,
// diffs, eval-gated promotion, one-click rollback and pinning. Proposals,
// Queue and Activity tabs are added in later milestones.
// Self-wiring: binds #rail-selfimprove itself, so upstream app.js is untouched.

import { makeWindowDraggable } from '../windowDrag.js';

const API = `${window.location.origin}/api/selfimprove`;
const MODAL_ID = 'selfimprove-modal';
let _pollTimer = null;
let _escHandler = null;
const _openDiffs = new Set();

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

async function api(path, opts = {}) {
  const res = await fetch(`${API}${path}`, {
    credentials: 'same-origin',
    headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
  return data;
}

function body() { return document.querySelector(`#${MODAL_ID} .modal-body`); }

function setStatus(msg, isError = false) {
  const el = document.getElementById('si-status');
  if (!el) return;
  el.textContent = msg || '';
  el.style.color = isError ? 'var(--red)' : 'var(--fg)';
}

function evalBadge(ev) {
  if (!ev) return '<span style="opacity:.6">not evaluated</span>';
  const s = ev.summary || {};
  const color = ev.passed ? 'var(--green)' : 'var(--red)';
  const detail = ev.passed
    ? `${s.cases ?? 0} cases, ${s.candidate_failed_checks ?? 0} failed checks`
    : (ev.reasons || []).join('; ');
  return `<span style="color:${color}">${ev.passed ? 'eval passed' : 'eval failed'}</span>`
    + `<span style="opacity:.7"> · ${esc(detail)}</span>`;
}

function versionRow(v, running) {
  const when = v.created_at ? new Date(v.created_at + 'Z').toLocaleString() : '';
  const actions = [];
  actions.push(`<button class="memory-toolbar-btn" data-act="diff" data-id="${v.id}">Diff</button>`);
  if (v.status === 'candidate') {
    actions.push(running
      ? '<span style="opacity:.7">evaluating…</span>'
      : `<button class="memory-toolbar-btn" data-act="evaluate" data-id="${v.id}">Evaluate</button>`);
    if (v.eval && v.eval.passed) {
      actions.push(`<button class="memory-toolbar-btn active" data-act="promote" data-id="${v.id}">Promote</button>`);
    } else if (v.source === 'manual') {
      actions.push(`<button class="memory-toolbar-btn" data-act="force" data-id="${v.id}">Promote without eval</button>`);
    }
    actions.push(`<button class="memory-toolbar-btn danger" data-act="reject" data-id="${v.id}">Reject</button>`);
  }
  if (v.status === 'retired') {
    actions.push(`<button class="memory-toolbar-btn" data-act="rollback" data-id="${v.id}">Roll back to this</button>`);
  }
  const statusColor = v.is_live ? 'var(--green)' : (v.status === 'rejected' ? 'var(--red)' : 'var(--fg)');
  const diffOpen = _openDiffs.has(v.id);
  return `
    <div style="border:1px solid var(--border);border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px">
      <div style="display:flex;gap:8px;align-items:baseline;flex-wrap:wrap">
        <strong>v${v.number}</strong>
        <span style="color:${statusColor}">${v.is_live ? 'live' : esc(v.status)}</span>
        <span style="opacity:.7">${esc(v.source)} · ${esc(when)}</span>
        <span style="flex:1"></span>${actions.join('')}
      </div>
      ${v.rationale ? `<div style="opacity:.85">${esc(v.rationale)}</div>` : ''}
      ${v.status === 'candidate' || v.eval ? `<div>${evalBadge(v.eval)}</div>` : ''}
      <pre data-diff="${v.id}" style="display:${diffOpen ? 'block' : 'none'};margin:0;max-height:240px;overflow:auto;background:var(--hl-bg);color:var(--hl-fg);padding:6px;border-radius:4px;white-space:pre-wrap">${esc(v.diff || '(no change)')}</pre>
    </div>`;
}

async function render() {
  const el = body();
  if (!el) return;
  let data;
  try {
    data = await api('/instructions');
  } catch (e) {
    el.innerHTML = `<div style="color:var(--red)">${esc(e.message)}</div>`;
    return;
  }
  const { track, versions, evals_running: running } = data;
  const live = versions.find(v => v.is_live);
  const draft = document.getElementById('si-text');
  const keepDraft = draft && document.activeElement === draft ? draft.value : null;
  el.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span>Live: <strong>${live ? `v${live.number}` : 'none (upstream baseline)'}</strong></span>
      <span style="flex:1"></span>
      <button class="memory-toolbar-btn ${track.pinned ? 'active' : ''}" data-act="pin"
        title="Pinned: automatic rewrites are blocked">${track.pinned ? 'Pinned' : 'Pin'}</button>
      <button class="memory-toolbar-btn ${track.enabled ? '' : 'danger'}" data-act="enable">${track.enabled ? 'Layer on' : 'Layer off'}</button>
      ${live ? '<button class="memory-toolbar-btn danger" data-act="baseline">Roll back to baseline</button>' : ''}
    </div>
    <textarea id="si-text" rows="7" spellcheck="false" placeholder="Instructions injected ahead of every chat and agent turn"
      style="width:100%;box-sizing:border-box;resize:vertical;background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:6px;font:inherit"></textarea>
    <div style="display:flex;gap:8px">
      <input id="si-rationale" placeholder="Why this change?" maxlength="4000"
        style="flex:1;background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:4px 6px;font:inherit">
      <button class="memory-toolbar-btn" data-act="candidate">Save as candidate</button>
    </div>
    <div id="si-status" style="min-height:1.2em"></div>
    <div style="display:flex;flex-direction:column;gap:8px;overflow:auto;min-height:0;flex:1">
      ${versions.length ? versions.map(v => versionRow(v, running.includes(v.id))).join('') : '<div style="opacity:.6">No versions yet.</div>'}
    </div>`;
  document.getElementById('si-text').value = keepDraft ?? (live ? live.text : '');
  clearTimeout(_pollTimer);
  if (running.length) _pollTimer = setTimeout(render, 3000);
}

async function onAction(act, id) {
  try {
    if (act === 'diff') {
      const pre = document.querySelector(`#${MODAL_ID} pre[data-diff="${id}"]`);
      const show = pre.style.display === 'none';
      pre.style.display = show ? 'block' : 'none';
      show ? _openDiffs.add(id) : _openDiffs.delete(id);
      return;
    }
    if (act === 'candidate') {
      await api('/instructions/candidates', { method: 'POST', body: {
        text: document.getElementById('si-text').value,
        rationale: document.getElementById('si-rationale').value,
      } });
      setStatus('Candidate saved. Evaluate it before promoting.');
    } else if (act === 'evaluate') {
      await api(`/instructions/versions/${id}/evaluate`, { method: 'POST' });
    } else if (act === 'promote') {
      await api(`/instructions/versions/${id}/promote`, { method: 'POST', body: { force: false } });
    } else if (act === 'force') {
      if (!confirm('Promote this manual version without running evals?')) return;
      await api(`/instructions/versions/${id}/promote`, { method: 'POST', body: { force: true } });
    } else if (act === 'reject') {
      await api(`/instructions/versions/${id}/reject`, { method: 'POST' });
    } else if (act === 'rollback') {
      await api(`/instructions/versions/${id}/rollback`, { method: 'POST' });
    } else if (act === 'baseline') {
      if (!confirm('Turn off the instruction layer and go back to the upstream baseline?')) return;
      await api('/instructions/disable', { method: 'POST' });
    } else if (act === 'pin' || act === 'enable') {
      const { track } = await api('/instructions');
      await api('/instructions/flags', { method: 'POST', body: act === 'pin'
        ? { pinned: !track.pinned } : { enabled: !track.enabled } });
    }
    await render();
  } catch (e) {
    setStatus(e.message, true);
  }
}

export function isOpen() { return !!document.getElementById(MODAL_ID); }

export function close() {
  clearTimeout(_pollTimer);
  document.getElementById(MODAL_ID)?.remove();
  if (_escHandler) document.removeEventListener('keydown', _escHandler);
  _escHandler = null;
  document.getElementById('rail-selfimprove')?.classList.remove('active');
}

export function open() {
  if (isOpen()) return;
  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.id = MODAL_ID;
  modal.innerHTML = `
    <div class="modal-content" style="font-family:var(--font-family, 'Fira Code', monospace);width:min(760px,95vw);height:min(80vh,820px);display:flex;flex-direction:column">
      <div class="modal-header">
        <h4>Self-Improve</h4>
        <span style="flex:1"></span>
        <button class="close-btn" id="selfimprove-close" aria-label="Close">✖</button>
      </div>
      <div class="memory-tabs" role="tablist">
        <button class="memory-tab active" data-tab="instructions" role="tab" aria-selected="true">Instructions</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:8px;overflow:hidden;flex:1;min-height:0"></div>
    </div>`;
  document.body.appendChild(modal);
  const content = modal.querySelector('.modal-content');
  const header = modal.querySelector('.modal-header');
  makeWindowDraggable(modal, { content, header });
  document.getElementById('selfimprove-close').addEventListener('click', close);
  modal.addEventListener('click', (e) => {
    if (e.target === modal) { close(); return; }
    const btn = e.target.closest('button[data-act]');
    if (btn) onAction(btn.dataset.act, btn.dataset.id);
  });
  _escHandler = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', _escHandler);
  document.getElementById('rail-selfimprove')?.classList.add('active');
  render();
}

function wire() {
  for (const id of ['rail-selfimprove', 'tool-selfimprove-btn']) {
    const btn = document.getElementById(id);
    if (btn && !btn.dataset.siWired) {
      btn.dataset.siWired = '1';
      btn.addEventListener('click', () => (isOpen() ? close() : open()));
    }
  }
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
else wire();

export default { open, close, isOpen };
