// Fork: pure render helpers for the Self-Improve UI. No DOM access, so they
// run under node:test (tests/selfimprove_render.test.mjs).

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

export function evalBadge(ev) {
  if (!ev) return '<span style="opacity:.6">not evaluated</span>';
  const s = ev.summary || {};
  const color = ev.passed ? 'var(--green)' : 'var(--red)';
  const detail = ev.passed
    ? `${s.cases ?? 0} cases, ${s.candidate_failed_checks ?? 0} failed checks`
    : (ev.reasons || []).join('; ');
  return `<span style="color:${color}">${ev.passed ? 'eval passed' : 'eval failed'}</span>`
    + `<span style="opacity:.7"> · ${esc(detail)}</span>`;
}

// Which action buttons a version row offers. Kept pure so the promotion rules
// shown in the UI can be tested against the backend's rules.
export function versionActions(v, running = false) {
  const acts = ['diff'];
  if (v.status === 'candidate') {
    if (!running) acts.push('evaluate');
    if (v.eval && v.eval.passed) acts.push('promote');
    else if (v.source === 'manual') acts.push('force');
    acts.push('reject');
  }
  if (v.status === 'retired') acts.push('rollback');
  return acts;
}

const ACTION_LABELS = {
  diff: 'Diff', evaluate: 'Evaluate', promote: 'Promote',
  force: 'Promote without eval', reject: 'Reject', rollback: 'Roll back to this',
};
const ACTION_CLASS = { promote: ' active', reject: ' danger' };

export function versionRow(v, running = false, diffOpen = false) {
  const when = v.created_at ? new Date(v.created_at + 'Z').toLocaleString() : '';
  const buttons = versionActions(v, running).map(a =>
    `<button class="memory-toolbar-btn${ACTION_CLASS[a] || ''}" data-act="${a}" data-id="${esc(v.id)}">${ACTION_LABELS[a]}</button>`);
  if (running && v.status === 'candidate') buttons.splice(1, 0, '<span style="opacity:.7">evaluating…</span>');
  const statusColor = v.is_live ? 'var(--green)' : (v.status === 'rejected' ? 'var(--red)' : 'var(--fg)');
  return `
    <div class="si-version" data-version="${esc(v.id)}" style="border:1px solid var(--border);border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px">
      <div style="display:flex;gap:8px;align-items:baseline;flex-wrap:wrap">
        <strong>v${Number(v.number) || 0}</strong>
        <span style="color:${statusColor}">${v.is_live ? 'live' : esc(v.status)}</span>
        <span style="opacity:.7">${esc(v.source)} · ${esc(when)}</span>
        <span style="flex:1"></span>${buttons.join('')}
      </div>
      ${v.rationale ? `<div style="opacity:.85">${esc(v.rationale)}</div>` : ''}
      ${v.status === 'candidate' || v.eval ? `<div>${evalBadge(v.eval)}</div>` : ''}
      <pre data-diff="${esc(v.id)}" style="display:${diffOpen ? 'block' : 'none'};margin:0;max-height:240px;overflow:auto;background:var(--hl-bg);color:var(--hl-fg);padding:6px;border-radius:4px;white-space:pre-wrap">${esc(v.diff || '(no change)')}</pre>
    </div>`;
}

// First-run prompt decision: show only to admins (endpoint list readable),
// when no endpoint exists and the user has not opted out.
export function shouldPromptConnect({ dismissed, status, rows }) {
  if (dismissed) return false;
  if (status !== 200) return false;
  return Array.isArray(rows) && rows.length === 0;
}

// Thumbs toggle: clicking the active thumb clears the rating (0).
export function nextRating(current, clicked) {
  return current === clicked ? 0 : clicked;
}

// Message ids in a rendered chat that can be rated: assistant messages that
// carry a database id and have an action bar.
export function rateableIds(nodes) {
  const out = [];
  for (const n of nodes) {
    const id = n?.dataset?.dbId;
    if (id && !out.includes(id)) out.push(id);
  }
  return out;
}

// Activity log colour by event outcome (the last dotted segment of the kind).
const KIND_COLOR = { promoted: 'var(--green)', merged: 'var(--green)', approved: 'var(--green)',
                     rejected: 'var(--red)', refused: 'var(--red)', error: 'var(--red)',
                     failed: 'var(--red)', blocked: 'var(--red)' };

export function kindColor(kind) {
  const tail = String(kind || '').split('.').pop();
  return KIND_COLOR[tail] || 'var(--fg)';
}
