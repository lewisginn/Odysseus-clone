// Fork: Instructions tab: version history, diffs, eval-gated promotion,
// one-click rollback, pinning, and the feedback-driven rewrite trigger.
import { api } from '../api.js';
import { esc, versionRow } from '../render.js';

const openDiffs = new Set();

export const id = 'instructions';
export const label = 'Instructions';

export async function render(el, ctx) {
  const data = await api('/instructions');
  const { track, versions, evals_running: running, rewrite_running: rewriting, feedback } = data;
  const live = versions.find(v => v.is_live);
  const draft = el.querySelector('#si-text');
  const keepDraft = draft && document.activeElement === draft ? draft.value : null;
  const fb = feedback || { pending_up: 0, pending_down: 0 };
  el.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span>Live: <strong>${live ? `v${live.number}` : 'none (upstream baseline)'}</strong></span>
      <span style="flex:1"></span>
      <button class="memory-toolbar-btn ${track.pinned ? 'active' : ''}" data-act="pin"
        title="Pinned: automatic rewrites are blocked">${track.pinned ? 'Pinned' : 'Pin'}</button>
      <button class="memory-toolbar-btn ${track.enabled ? '' : 'danger'}" data-act="enable">${track.enabled ? 'Layer on' : 'Layer off'}</button>
      ${live ? '<button class="memory-toolbar-btn danger" data-act="baseline">Roll back to baseline</button>' : ''}
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span id="si-feedback-counts" style="opacity:.85">New feedback: ${Number(fb.pending_down) || 0} down, ${Number(fb.pending_up) || 0} up</span>
      <span style="flex:1"></span>
      ${rewriting ? '<span style="opacity:.7">rewriting…</span>'
        : '<button class="memory-toolbar-btn" data-act="rewrite" title="Draft a revision from new feedback, evaluate it, and promote only if it passes">Rewrite from feedback now</button>'}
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
      ${versions.length ? versions.map(v => versionRow(v, running.includes(v.id), openDiffs.has(v.id))).join('') : '<div style="opacity:.6">No versions yet.</div>'}
    </div>`;
  el.querySelector('#si-text').value = keepDraft ?? (live ? live.text : '');
  if (running.length || rewriting) ctx.pollSoon(3000);
}

export async function onAction(act, vid, el, ctx) {
  if (act === 'diff') {
    const pre = el.querySelector(`pre[data-diff="${CSS.escape(vid)}"]`);
    const show = pre.style.display === 'none';
    pre.style.display = show ? 'block' : 'none';
    show ? openDiffs.add(vid) : openDiffs.delete(vid);
    return false;
  }
  if (act === 'candidate') {
    await api('/instructions/candidates', { method: 'POST', body: {
      text: el.querySelector('#si-text').value,
      rationale: el.querySelector('#si-rationale').value,
    } });
    ctx.setStatus('Candidate saved. Evaluate it before promoting.');
  } else if (act === 'evaluate') {
    await api(`/instructions/versions/${vid}/evaluate`, { method: 'POST' });
  } else if (act === 'promote') {
    await api(`/instructions/versions/${vid}/promote`, { method: 'POST', body: { force: false } });
  } else if (act === 'force') {
    if (!confirm('Promote this manual version without running evals?')) return false;
    await api(`/instructions/versions/${vid}/promote`, { method: 'POST', body: { force: true } });
  } else if (act === 'reject') {
    await api(`/instructions/versions/${vid}/reject`, { method: 'POST' });
  } else if (act === 'rollback') {
    await api(`/instructions/versions/${vid}/rollback`, { method: 'POST' });
  } else if (act === 'baseline') {
    if (!confirm('Turn off the instruction layer and go back to the upstream baseline?')) return false;
    await api('/instructions/disable', { method: 'POST' });
  } else if (act === 'rewrite') {
    await api('/instructions/rewrite', { method: 'POST' });
    ctx.setStatus('Rewrite started. Results appear here and in Activity.');
  } else if (act === 'pin' || act === 'enable') {
    const { track } = await api('/instructions');
    await api('/instructions/flags', { method: 'POST', body: act === 'pin'
      ? { pinned: !track.pinned } : { enabled: !track.enabled } });
  } else {
    return false;
  }
  return true;
}
