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
                     done: 'var(--green)', rejected: 'var(--red)', refused: 'var(--red)',
                     error: 'var(--red)', failed: 'var(--red)', blocked: 'var(--red)' };

// Colour an activity event by the last word of its kind (queue.item_failed ->
// failed); gate events say passed/FAILED only in their summary.
export function kindColor(kind, summary = '') {
  const tail = String(kind || '').split(/[._]/).pop();
  if (KIND_COLOR[tail]) return KIND_COLOR[tail];
  if (/\bFAILED\b/.test(String(summary))) return 'var(--red)';
  return 'var(--fg)';
}

// ---- proposals / queue -----------------------------------------------------

const STATUS_COLOR = { pending: 'var(--fg)', approved: 'var(--green)', running: 'var(--warn)',
                       done: 'var(--green)', failed: 'var(--red)', rejected: 'var(--red)' };

export function proposalActions(p) {
  switch (p.status) {
    case 'pending': return ['approve', 'edit', 'reject'];
    case 'approved': return ['edit', 'reject'];
    case 'failed': return ['retry', 'delete'];
    case 'rejected': return ['edit', 'delete'];
    default: return [];
  }
}

const P_LABELS = { approve: 'Approve', edit: 'Edit', reject: 'Reject', retry: 'Review again', delete: 'Delete' };
const P_CLASS = { approve: ' active', reject: ' danger', delete: ' danger' };

export function filesFromText(text) {
  return String(text || '').split(/[\n,]/).map(s => s.trim()).filter(Boolean);
}

export function proposalCard(p, expanded = false) {
  const buttons = proposalActions(p).map(a =>
    `<button class="memory-toolbar-btn${P_CLASS[a] || ''}" data-act="p-${a}" data-id="${esc(p.id)}">${P_LABELS[a]}</button>`).join('');
  const sources = (p.sources || []).map(s => {
    const url = typeof s === 'string' ? s : (s && s.url) || '';
    const title = typeof s === 'string' ? s : (s && (s.title || s.url)) || '';
    return /^https?:\/\//i.test(url)
      ? `<li><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a></li>`
      : `<li>${esc(title)}</li>`;
  }).join('');
  const result = p.result ? `<div style="color:${p.result.ok ? 'var(--green)' : 'var(--red)'}">`
    + (p.result.ok ? `Merged${p.result.commit ? ` as <code>${esc(String(p.result.commit).slice(0, 10))}</code>` : ''}`
      : `Failed: ${esc(p.result.reason || p.result.summary || '')}`) + '</div>' : '';
  return `
    <div class="si-proposal" data-proposal="${esc(p.id)}" style="border:1px solid var(--border);border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px">
      <div style="display:flex;gap:8px;align-items:baseline;flex-wrap:wrap">
        <strong>${esc(p.title)}</strong>
        <span style="color:${STATUS_COLOR[p.status] || 'var(--fg)'}">${esc(p.status)}</span>
        <span style="opacity:.7">${esc(p.kind)} · effort ${esc(p.effort)} · ${esc(p.source)}</span>
        <span style="flex:1"></span>
        <button class="memory-toolbar-btn" data-act="p-toggle" data-id="${esc(p.id)}">${expanded ? 'Hide plan' : 'Plan'}</button>
        ${buttons}
      </div>
      ${p.summary ? `<div style="opacity:.9;white-space:pre-wrap">${esc(p.summary)}</div>` : ''}
      ${result}
      <div class="si-proposal-detail" style="display:${expanded ? 'flex' : 'none'};flex-direction:column;gap:6px">
        <div><strong>Plan</strong><pre style="margin:2px 0 0;white-space:pre-wrap;background:var(--hl-bg);color:var(--hl-fg);padding:6px;border-radius:4px">${esc(p.plan || '(none)')}</pre></div>
        <div><strong>Files</strong><ul style="margin:2px 0 0 1em;padding:0">${(p.files || []).map(f => `<li><code>${esc(f)}</code></li>`).join('') || '<li>(none)</li>'}</ul></div>
        ${p.risks ? `<div><strong>Risks</strong><div style="white-space:pre-wrap">${esc(p.risks)}</div></div>` : ''}
        ${sources ? `<div><strong>Sources</strong><ul style="margin:2px 0 0 1em;padding:0">${sources}</ul></div>` : ''}
        ${p.branch ? `<div style="opacity:.8">Branch: <code>${esc(p.branch)}</code></div>` : ''}
        ${gateList(p.result)}
      </div>
    </div>`;
}

const FIELD_STYLE = 'width:100%;box-sizing:border-box;background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:4px 6px;font:inherit';

export function proposalForm(p = {}, kinds = ['skill', 'mcp', 'config', 'core']) {
  const opt = (vals, cur) => vals.map(v => `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(v)}</option>`).join('');
  return `
    <form class="si-proposal-form" data-id="${esc(p.id || '')}" style="border:1px solid var(--border);border-radius:6px;padding:8px;display:grid;gap:6px">
      <input name="title" placeholder="Title" maxlength="200" value="${esc(p.title || '')}" style="${FIELD_STYLE}">
      <textarea name="summary" rows="2" placeholder="What it does and why" style="${FIELD_STYLE}">${esc(p.summary || '')}</textarea>
      <textarea name="plan" rows="6" placeholder="Implementation plan" style="${FIELD_STYLE}">${esc(p.plan || '')}</textarea>
      <textarea name="files" rows="2" placeholder="Files, one per line (e.g. resources/fork_skills/dev/my-skill/SKILL.md)" style="${FIELD_STYLE}">${esc((p.files || []).join('\n'))}</textarea>
      <textarea name="risks" rows="2" placeholder="Risks" style="${FIELD_STYLE}">${esc(p.risks || '')}</textarea>
      <div style="display:flex;gap:8px;align-items:center">
        <label>Kind <select name="kind" style="${FIELD_STYLE};width:auto">${opt(kinds, p.kind || 'skill')}</select></label>
        <label>Effort <select name="effort" style="${FIELD_STYLE};width:auto">${opt(['S', 'M', 'L'], p.effort || 'M')}</select></label>
        <span style="flex:1"></span>
        <button type="button" class="memory-toolbar-btn" data-act="p-cancel">Cancel</button>
        <button type="button" class="memory-toolbar-btn active" data-act="p-save" data-id="${esc(p.id || '')}">${p.id ? 'Save' : 'Create'}</button>
      </div>
      ${p.id && p.status && p.status !== 'pending' ? '<div style="opacity:.75">Saving sends this back to pending: it must be approved again.</div>' : ''}
    </form>`;
}

export function queueRow(p, index, total) {
  const running = p.status === 'running';
  return `
    <div class="si-queue-item" data-proposal="${esc(p.id)}" style="border:1px solid var(--border);border-radius:6px;padding:6px 8px;display:flex;gap:8px;align-items:center">
      <span style="opacity:.6;width:2em">${index + 1}.</span>
      <strong style="flex:1">${esc(p.title)}</strong>
      <span style="color:${running ? 'var(--warn)' : (p.held ? 'var(--red)' : 'var(--fg)')}">${running ? 'running' : (p.held ? 'held' : 'queued')}</span>
      ${running ? '' : `
        <button class="memory-toolbar-btn" data-act="q-up" data-id="${esc(p.id)}" ${index === 0 ? 'disabled' : ''} aria-label="Move up">Up</button>
        <button class="memory-toolbar-btn" data-act="q-down" data-id="${esc(p.id)}" ${index === total - 1 ? 'disabled' : ''} aria-label="Move down">Down</button>
        <button class="memory-toolbar-btn" data-act="q-hold" data-id="${esc(p.id)}">${p.held ? 'Release' : 'Hold'}</button>`}
    </div>`;
}

export function moveId(ids, id, delta) {
  const i = ids.indexOf(id);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= ids.length) return ids.slice();
  const out = ids.slice();
  [out[i], out[j]] = [out[j], out[i]];
  return out;
}

// Per-gate report of a queue run (policy, syntax, tests, evals).
export function gateList(result) {
  const gates = (result && Array.isArray(result.gates)) ? result.gates : [];
  if (!gates.length) return '';
  const detail = d => {
    if (d == null || d === '' || d === 'ok') return '';
    if (Array.isArray(d)) return `<ul style="margin:2px 0 0 1em;padding:0">${d.map(x => `<li style="white-space:pre-wrap">${esc(x)}</li>`).join('')}</ul>`;
    if (typeof d === 'object') {
      const head = d.targets ? `<div style="opacity:.8">${esc(d.targets.length)} test file(s)</div>` : '';
      const body = d.output || (d.reasons && d.reasons.join('\n')) || d.summary;
      return head + (body ? `<pre style="margin:2px 0 0;white-space:pre-wrap;max-height:12em;overflow:auto;background:var(--hl-bg);color:var(--hl-fg);padding:6px;border-radius:4px">${esc(typeof body === 'string' ? body : JSON.stringify(body))}</pre>` : '');
    }
    return `<div style="opacity:.8">${esc(d)}</div>`;
  };
  return `<div class="si-gates"><strong>Gates</strong>${gates.map(g => `
    <div class="si-gate" data-gate="${esc(g.name)}" style="margin-top:4px">
      <span style="color:${g.ok ? 'var(--green)' : 'var(--red)'}">${g.ok ? '✓' : '✗'}</span> ${esc(g.name)}${detail(g.detail)}
    </div>`).join('')}${result.seconds != null ? `<div style="opacity:.6;margin-top:4px">${esc(result.seconds)}s</div>` : ''}</div>`;
}

// Automation presets for Settings: which scheduled tasks to offer. Times are
// the browser's local time as upstream's Tasks page stores them.
export const AUTOMATIONS = [
  { action: 'selfimprove_research', name: 'Self-Improve: research', label: 'Research new improvements',
    note: 'Read-only web search; drafts proposals for you to review.',
    task: { schedule: 'daily', scheduled_time: '03:00' }, describe: 'daily at 03:00' },
  { action: 'selfimprove_queue', name: 'Self-Improve: run queue', label: 'Work through the approved queue',
    note: 'Runs approved items one at a time when you are idle.',
    task: { schedule: 'cron', cron_expression: '0 * * * *' }, describe: 'every hour' },
  { action: 'selfimprove_rewrite', name: 'Self-Improve: refine instructions', label: 'Refine instructions from your feedback',
    note: 'Only when there is new thumbs up/down feedback; evaluated before going live.',
    task: { schedule: 'daily', scheduled_time: '04:00' }, describe: 'daily at 04:00' },
];

export function automationTaskBody(a) {
  return { name: a.name, task_type: 'action', action: a.action, trigger_type: 'schedule', ...a.task };
}

export function scheduleText(t) {
  if (!t) return 'Not scheduled';
  const when = t.schedule === 'cron' ? `cron ${t.cron_expression}` : `${t.schedule} at ${t.scheduled_time}`;
  const state = t.status === 'paused' ? ' (paused)' : '';
  return `Scheduled ${when}${state}`;
}

export function automationRow(a, t) {
  const btns = t
    ? `<button class="memory-toolbar-btn" data-act="auto-${t.status === 'paused' ? 'resume' : 'pause'}" data-id="${esc(t.id)}">${t.status === 'paused' ? 'Resume' : 'Pause'}</button>
       <button class="memory-toolbar-btn" data-act="auto-remove" data-id="${esc(t.id)}">Remove</button>`
    : `<button class="memory-toolbar-btn" data-act="auto-add" data-id="${esc(a.action)}" title="Schedule ${esc(a.describe)}">Schedule ${esc(a.describe)}</button>`;
  return `
    <div class="si-automation" data-action="${esc(a.action)}" style="border:1px solid var(--border);border-radius:6px;padding:6px 8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <div style="flex:1;min-width:220px"><strong>${esc(a.label)}</strong><div style="opacity:.75">${esc(a.note)}</div></div>
      <span class="si-automation-state" style="opacity:.85">${esc(scheduleText(t))}</span>
      ${btns}
    </div>`;
}

// Queue tab: work the queue merged into the integration branch, waiting for
// you to review and merge into the branch you run.
export function integrationPanel(st, diff = null) {
  if (!st || !st.available || !st.exists || !(st.commits || []).length) return '';
  const commits = st.commits.map(c =>
    `<li><code>${esc(c.sha.slice(0, 10))}</code> ${esc(c.subject)}</li>`).join('');
  const reason = st.can_merge ? '' : `<div style="color:var(--warn)">${esc(st.reason || '')}</div>`;
  const diffHtml = diff === null ? '' : `<pre class="si-integration-diff" style="margin:4px 0 0;white-space:pre;overflow:auto;max-height:24em;background:var(--hl-bg);color:var(--hl-fg);padding:6px;border-radius:4px">${esc(diff.diff || '(empty)')}${diff.truncated ? '\n… (truncated)' : ''}</pre>`;
  return `
    <div class="si-integration" style="border:1px solid var(--green);border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px">
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <strong>Ready to merge into ${esc(st.current || 'your branch')}</strong>
        <span style="opacity:.75">${esc(st.commits.length)} commit(s) on <code>${esc(st.branch)}</code></span>
        <span style="flex:1"></span>
        <button type="button" class="memory-toolbar-btn" data-act="ig-diff">${diff === null ? 'Review diff' : 'Hide diff'}</button>
        <button type="button" class="memory-toolbar-btn active" data-act="ig-merge" data-id="${esc(st.head || '')}" ${st.can_merge ? '' : 'disabled'}>Merge</button>
      </div>
      <ul style="margin:0 0 0 1em;padding:0">${commits}</ul>
      ${reason}
      ${diffHtml}
    </div>`;
}
