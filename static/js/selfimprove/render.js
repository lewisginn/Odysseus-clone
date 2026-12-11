// Fork: pure render helpers for the Self-Improve UI. No DOM access, so they
// run under node:test (tests/selfimprove_render.test.mjs).

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

// The class for a colour token, so markup carries classes and the theme
// (static/css/selfimprove.css) decides what they look like.
export function tone(color) {
  return { 'var(--green)': 'si-ok', 'var(--red)': 'si-bad', 'var(--warn)': 'si-warn' }[color] || '';
}

export function evalBadge(ev) {
  if (!ev) return '<span class="si-faint">not evaluated</span>';
  const s = ev.summary || {};
  const color = ev.passed ? 'var(--green)' : 'var(--red)';
  const detail = ev.passed
    ? `${s.cases ?? 0} cases, ${s.candidate_failed_checks ?? 0} failed checks`
    : (ev.reasons || []).join('; ');
  const warn = (ev.warnings || []).length ? `<span class="si-warn"> · ${esc(ev.warnings.join('; '))}</span>` : '';
  return `<span class="${tone(color)}">${ev.passed ? 'eval passed' : 'eval failed'}</span>`
    + `<span class="si-muted"> · ${esc(detail)}</span>${warn}`;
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
  if (running && v.status === 'candidate') buttons.splice(1, 0, '<span class="si-muted">evaluating…</span>');
  const statusColor = v.is_live ? 'var(--green)' : (v.status === 'rejected' ? 'var(--red)' : 'var(--fg)');
  return `
    <div class="si-version si-card" data-version="${esc(v.id)}">
      <div class="si-row-baseline">
        <strong>v${Number(v.number) || 0}</strong>
        <span class="${tone(statusColor)}">${v.is_live ? 'live' : esc(v.status)}</span>
        <span class="si-muted">${esc(v.source)} · ${esc(when)}</span>
        <span class="si-spacer"></span>${buttons.join('')}
      </div>
      ${v.rationale ? `<div class="si-soft">${esc(v.rationale)}</div>` : ''}
      ${v.status === 'candidate' || v.eval ? `<div>${evalBadge(v.eval)}</div>` : ''}
      <pre data-diff="${esc(v.id)}" class="si-pre si-pre-diff" style="display:${diffOpen ? 'block' : 'none'}">${esc(v.diff || '(no change)')}</pre>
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
  const result = p.result ? `<div class="${p.result.ok ? 'si-ok' : 'si-bad'}">`
    + (p.result.ok ? `Merged${p.result.commit ? ` as <code>${esc(String(p.result.commit).slice(0, 10))}</code>` : ''}`
      : `Failed: ${esc(p.result.reason || p.result.summary || '')}`) + '</div>' : '';
  return `
    <div class="si-proposal si-card" data-proposal="${esc(p.id)}">
      <div class="si-row-baseline">
        <strong>${esc(p.title)}</strong>
        <span class="${tone(STATUS_COLOR[p.status])}">${esc(p.status)}</span>
        <span class="si-muted">${esc(p.kind)} · effort ${esc(p.effort)} · ${esc(p.source)}</span>
        <span class="si-spacer"></span>
        <button class="memory-toolbar-btn" data-act="p-toggle" data-id="${esc(p.id)}">${expanded ? 'Hide plan' : 'Plan'}</button>
        ${buttons}
      </div>
      ${p.summary ? `<div class="si-prewrap">${esc(p.summary)}</div>` : ''}
      ${result}
      <div class="si-proposal-detail" style="display:${expanded ? 'flex' : 'none'}">
        <div><strong>Plan</strong><pre class="si-pre">${esc(p.plan || '(none)')}</pre></div>
        <div><strong>Files</strong><ul class="si-list">${(p.files || []).map(f => `<li><code>${esc(f)}</code></li>`).join('') || '<li>(none)</li>'}</ul></div>
        ${p.risks ? `<div><strong>Risks</strong><div class="si-prewrap">${esc(p.risks)}</div></div>` : ''}
        ${sources ? `<div><strong>Sources</strong><ul class="si-list">${sources}</ul></div>` : ''}
        ${p.branch ? `<div class="si-subtle">Branch: <code>${esc(p.branch)}</code></div>` : ''}
        ${gateList(p.result)}
      </div>
    </div>`;
}


export function proposalForm(p = {}, kinds = ['skill', 'mcp', 'config', 'core']) {
  const opt = (vals, cur) => vals.map(v => `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(v)}</option>`).join('');
  return `
    <form class="si-proposal-form si-card si-card-grid" data-id="${esc(p.id || '')}">
      <input name="title" placeholder="Title" maxlength="200" value="${esc(p.title || '')}" class="si-field">
      <textarea name="summary" rows="2" placeholder="What it does and why" class="si-field">${esc(p.summary || '')}</textarea>
      <textarea name="plan" rows="6" placeholder="Implementation plan" class="si-field">${esc(p.plan || '')}</textarea>
      <div class="si-field-note si-muted">Optional: end the plan with a <code>\`\`\`checks</code> block (JSON list) to say how to
        tell it works. Skills: <code>{"id", "prompt", "checks"}</code>. MCP servers: <code>{"id", "tool", "arguments", "checks"}</code>.
        The queue fails the item if any check fails.</div>
      <textarea name="files" rows="2" placeholder="Files, one per line (e.g. resources/fork_skills/dev/my-skill/SKILL.md)" class="si-field">${esc((p.files || []).join('\n'))}</textarea>
      <textarea name="risks" rows="2" placeholder="Risks" class="si-field">${esc(p.risks || '')}</textarea>
      <div class="si-row">
        <label>Kind <select name="kind" class="si-field si-field-auto">${opt(kinds, p.kind || 'skill')}</select></label>
        <label>Effort <select name="effort" class="si-field si-field-auto">${opt(['S', 'M', 'L'], p.effort || 'M')}</select></label>
        <span class="si-spacer"></span>
        <button type="button" class="memory-toolbar-btn" data-act="p-cancel">Cancel</button>
        <button type="button" class="memory-toolbar-btn active" data-act="p-save" data-id="${esc(p.id || '')}">${p.id ? 'Save' : 'Create'}</button>
      </div>
      ${p.id && p.status && p.status !== 'pending' ? '<div class="si-dim">Saving sends this back to pending: it must be approved again.</div>' : ''}
    </form>`;
}

export function queueRow(p, index, total) {
  const running = p.status === 'running';
  return `
    <div class="si-queue-item si-card si-card-row" data-proposal="${esc(p.id)}">
      <span class="si-faint si-index">${index + 1}.</span>
      <strong class="si-spacer">${esc(p.title)}</strong>
      <span class="${running ? 'si-warn' : (p.held ? 'si-bad' : '')}">${running ? 'running' : (p.held ? 'held' : 'queued')}</span>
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
    if (Array.isArray(d)) return `<ul class="si-list">${d.map(x => `<li class="si-prewrap">${esc(x)}</li>`).join('')}</ul>`;
    if (typeof d === 'object') {
      const head = d.targets ? `<div class="si-subtle">${esc(d.targets.length)} test file(s)</div>` : '';
      const body = d.output || (d.reasons && d.reasons.join('\n')) || d.summary;
      return head + (body ? `<pre class="si-pre si-pre-scroll">${esc(typeof body === 'string' ? body : JSON.stringify(body))}</pre>` : '');
    }
    return `<div class="si-subtle">${esc(d)}</div>`;
  };
  return `<div class="si-gates"><strong>Gates</strong>${gates.map(g => `
    <div class="si-gate" data-gate="${esc(g.name)}">
      <span class="${g.ok ? 'si-ok' : 'si-bad'}">${g.ok ? '✓' : '✗'}</span> ${esc(g.name)}${detail(g.detail)}
    </div>`).join('')}${result.seconds != null ? `<div class="si-faint si-gate">${esc(result.seconds)}s</div>` : ''}</div>`;
}

// Automation presets for Settings: which scheduled tasks to offer. Times are
// the browser's local time as upstream's Tasks page stores them.
export const AUTOMATIONS = [
  { action: 'selfimprove_research', name: 'Self-Improve: research', label: 'Research new improvements',
    note: 'Read-only web search; drafts proposals for you to review.',
    task: { schedule: 'daily', scheduled_time: '03:00' }, describe: 'daily at 03:00' },
  { action: 'selfimprove_deep_dive', name: 'Self-Improve: weekly deep dive', label: 'Deep research once a week',
    note: 'Several rounds of read-only research (up to 15 min); drafts proposals from the report.',
    task: { schedule: 'weekly', scheduled_day: 6, scheduled_time: '02:30' }, describe: 'Sundays at 02:30' },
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
  const days = ['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays'];
  const when = t.schedule === 'cron' ? `cron ${t.cron_expression}`
    : t.schedule === 'weekly' && days[t.scheduled_day] ? `${days[t.scheduled_day]} at ${t.scheduled_time}`
    : `${t.schedule} at ${t.scheduled_time}`;
  const state = t.status === 'paused' ? ' (paused)' : '';
  return `Scheduled ${when}${state}`;
}

export function automationRow(a, t) {
  const btns = t
    ? `<button class="memory-toolbar-btn" data-act="auto-${t.status === 'paused' ? 'resume' : 'pause'}" data-id="${esc(t.id)}">${t.status === 'paused' ? 'Resume' : 'Pause'}</button>
       <button class="memory-toolbar-btn" data-act="auto-remove" data-id="${esc(t.id)}">Remove</button>`
    : `<button class="memory-toolbar-btn" data-act="auto-add" data-id="${esc(a.action)}" title="Schedule ${esc(a.describe)}">Schedule ${esc(a.describe)}</button>`;
  return `
    <div class="si-automation si-card si-card-row" data-action="${esc(a.action)}">
      <div class="si-grow"><strong>${esc(a.label)}</strong><div class="si-dim">${esc(a.note)}</div></div>
      <span class="si-automation-state si-soft">${esc(scheduleText(t))}</span>
      ${btns}
    </div>`;
}

// Queue tab: work the queue merged into the integration branch, waiting for
// you to review and merge into the branch you run.
export function integrationPanel(st, diff = null) {
  if (!st || !st.available || !st.exists || !(st.commits || []).length) return '';
  const commits = st.commits.map(c =>
    `<li><code>${esc(c.sha.slice(0, 10))}</code> ${esc(c.subject)}</li>`).join('');
  // With the diff open, Merge takes the commit that diff showed; if the queue
  // has merged more since, make the owner look again rather than merge blind.
  const moved = diff !== null && diff.head && diff.head !== st.head;
  const head = diff !== null && diff.head ? diff.head : st.head;
  const canMerge = st.can_merge && !moved;
  const reason = moved ? '<div class="si-warn">The queue merged more since you opened this diff. Hide it and review again.</div>'
    : st.can_merge ? '' : `<div class="si-warn">${esc(st.reason || '')}</div>`;
  const diffHtml = diff === null ? '' : `<pre class="si-integration-diff si-pre si-pre-code">${esc(diff.diff || '(empty)')}${diff.truncated ? '\n… (truncated)' : ''}</pre>`;
  return `
    <div class="si-integration si-card si-card-ok">
      <div class="si-row">
        <strong>Ready to merge into ${esc(st.current || 'your branch')}</strong>
        <span class="si-dim">${esc(st.commits.length)} commit(s) on <code>${esc(st.branch)}</code></span>
        <span class="si-spacer"></span>
        <button type="button" class="memory-toolbar-btn" data-act="ig-diff">${diff === null ? 'Review diff' : 'Hide diff'}</button>
        <button type="button" class="memory-toolbar-btn active" data-act="ig-merge" data-id="${esc(head || '')}" ${canMerge ? '' : 'disabled'}>Merge</button>
      </div>
      <ul class="si-list">${commits}</ul>
      ${reason}
      ${diffHtml}
    </div>`;
}

function agoText(at, nowSec) {
  const ago = Math.max(0, Math.round(nowSec - (at || 0)));
  return ago < 90 ? `${ago}s ago` : ago < 5400 ? `${Math.round(ago / 60)} min ago`
    : ago < 172800 ? `${Math.round(ago / 3600)} h ago` : `${Math.round(ago / 86400)} days ago`;
}

// Settings tab: how a job's last real model call went (the chain may have
// fallen back, so this is the job's outcome, not one model's health).
export function lastCallText(c, nowSec = Date.now() / 1000) {
  if (!c) return { cls: 'si-muted', text: 'No calls yet.' };
  const when = agoText(c.at, nowSec);
  return c.ok ? { cls: 'si-ok', text: `Last call ${when}: answered.` }
    : { cls: 'si-bad', text: `Last call ${when} failed: ${c.error || 'no reply'}` };
}

// Settings tab: last connection test of the saved background model.
export function healthText(h, nowSec = Date.now() / 1000) {
  if (!h) return { cls: 'si-muted', text: 'Not tested yet. Use Test after saving to record its health.' };
  const when = agoText(h.at, nowSec);
  if (h.stale) return { cls: 'si-muted', text: `Last test (${when}) was for a different model; test again.` };
  return h.ok
    ? { cls: 'si-ok', text: `Healthy: answered in ${h.seconds}s, ${when}.` }
    : { cls: 'si-bad', text: `Unreachable ${when}: ${h.error || 'no reply'}. Background work falls back to your normal models.` };
}

// Settings tab: one background job and the model it runs on.
export function jobRow(job, cfg) {
  const own = cfg.source === 'job';
  const failed = cfg.last_call && !cfg.last_call.ok;
  const call = lastCallText(cfg.last_call);
  const uses = own ? `<code>${esc(cfg.model)}</code> at <code>${esc(cfg.endpoint_url)}</code>`
    : cfg.source === 'default' ? 'your normal background chain' : `the background model (<code>${esc(cfg.model)}</code>)`;
  return `
    <details class="si-job si-card" data-job="${esc(job)}"${own || failed ? ' open' : ''}>
      <summary><strong>${esc(cfg.label || job)}</strong> <span class="si-muted">uses ${uses}</span>${failed ? ' <span class="si-bad">last call failed</span>' : ''}</summary>
      <div class="si-grid-form">
        <div class="${call.cls}">${esc(call.text)}</div>
        <label>Endpoint URL <input name="endpoint_url" class="si-field" placeholder="blank = background model" value="${esc(own ? cfg.endpoint_url : '')}"></label>
        <label>Model <input name="model" class="si-field" value="${esc(own ? cfg.model : '')}"></label>
        <div class="si-row">
          <button type="button" class="memory-toolbar-btn" data-act="job-save" data-id="${esc(job)}">Save</button>
          ${own ? `<button type="button" class="memory-toolbar-btn" data-act="job-clear" data-id="${esc(job)}">Use background model</button>` : ''}
        </div>
      </div>
    </details>`;
}

// Queue tab: where the gates that run model-written code execute.
export function sandboxLine(box) {
  if (!box) return '';
  if (box.backend === 'docker' && box.ready) {
    return `<div class="si-sandbox si-muted">Gates run sandboxed in Docker (<code>${esc(box.image)}</code>): no network, read-only checkout.</div>`;
  }
  if (box.backend === 'docker' || box.backend === 'invalid') {
    return `<div class="si-sandbox si-bad">Sandbox not ready: ${esc(box.problem)}. Items fail until it is fixed.</div>`;
  }
  return '<div class="si-sandbox si-warn">Gates run tests on this machine, not in a sandbox. Set '
    + '<code>ODYSSEUS_SELFIMPROVE_SANDBOX=docker</code> after building the image (FORK_NOTES: Docker sandbox).</div>';
}

// Evals tab: checks are edited as one "type: value" per line.
export const CHECK_TYPES = ['contains', 'not_contains', 'regex', 'not_regex', 'max_chars', 'min_chars'];

export function formatChecks(checks = []) {
  return checks.map(c => `${c.type}: ${c.value ?? ''}`).join('\n');
}

export function parseChecks(text) {
  const checks = [];
  const errors = [];
  String(text || '').split('\n').forEach((line, i) => {
    if (!line.trim()) return;
    const at = line.indexOf(':');
    const type = (at < 0 ? line : line.slice(0, at)).trim();
    const value = at < 0 ? '' : line.slice(at + 1).trim();
    if (!CHECK_TYPES.includes(type)) { errors.push(`line ${i + 1}: unknown check "${type}"`); return; }
    if (type.endsWith('_chars')) {
      const n = Number(value);
      if (!Number.isInteger(n) || n < 0) { errors.push(`line ${i + 1}: ${type} needs a whole number`); return; }
      checks.push({ type, value: n });
      return;
    }
    if (!value) { errors.push(`line ${i + 1}: ${type} needs a value`); return; }
    if (type.endsWith('regex')) {
      try { new RegExp(value); } catch (_) { errors.push(`line ${i + 1}: bad regex`); return; }
    }
    checks.push({ type, value });
  });
  return { checks, errors };
}

export function evalCaseRow(c) {
  const badge = c.source === 'editor' ? (c.overrides_bundled ? 'yours (overrides bundled)' : 'yours')
    : c.source === 'bundled' ? 'bundled' : `file: ${c.file}`;
  const btns = [`<button type="button" class="memory-toolbar-btn" data-act="ev-edit" data-id="${esc(c.id)}">Edit</button>`];
  if (c.source === 'editor') btns.push(`<button type="button" class="memory-toolbar-btn" data-act="ev-delete" data-id="${esc(c.id)}">${c.overrides_bundled ? 'Revert' : 'Delete'}</button>`);
  if (c.source === 'bundled') btns.push(`<button type="button" class="memory-toolbar-btn" data-act="${c.enabled ? 'ev-off' : 'ev-on'}" data-id="${esc(c.id)}">${c.enabled ? 'Switch off' : 'Switch on'}</button>`);
  return `
    <div class="si-eval-case si-card${c.enabled ? '' : ' si-faint'}" data-case="${esc(c.id)}">
      <div class="si-row si-row-baseline"><strong>${esc(c.id)}</strong> <span class="si-muted">${esc(badge)}${c.enabled ? '' : ', off'}</span>
        <span class="si-spacer"></span>${btns.join('')}</div>
      <div class="si-prewrap">${esc(c.prompt)}</div>
      ${(c.checks || []).length ? `<div class="si-muted"><code>${esc(formatChecks(c.checks)).replace(/\n/g, '</code> · <code>')}</code></div>` : ''}
      ${c.rubric ? `<div class="si-muted">Judge: ${esc(c.rubric)}</div>` : ''}
    </div>`;
}

export function evalCaseForm(c = {}) {
  const editing = Boolean(c.id);
  return `
    <form id="si-eval-form" class="si-card si-card-grid" data-id="${esc(c.id || '')}">
      <input name="case_id" class="si-field" placeholder="id, e.g. verilog-answer" maxlength="80" value="${esc(c.id || '')}"${editing ? ' readonly' : ''}>
      <textarea name="prompt" rows="3" class="si-field" placeholder="The prompt the assistant answers">${esc(c.prompt || '')}</textarea>
      <textarea name="checks" rows="3" class="si-field" placeholder="One check per line: contains: Canberra / max_chars: 400 / not_regex: ^Sure">${esc(formatChecks(c.checks || []))}</textarea>
      <input name="rubric" class="si-field" placeholder="Judge rubric (optional if there are checks)" value="${esc(c.rubric || '')}">
      <div class="si-muted">Checks: ${CHECK_TYPES.join(', ')}. ${c.source === 'bundled' ? 'Saving creates your own copy that overrides the bundled case.' : ''}</div>
      <div class="si-row"><span class="si-spacer"></span>
        <button type="button" class="memory-toolbar-btn" data-act="ev-cancel">Cancel</button>
        <button type="button" class="memory-toolbar-btn active" data-act="ev-save">${editing ? 'Save' : 'Add case'}</button></div>
    </form>`;
}

// Proposals tab: "while you were away" digest of the activity log.
export const SEEN_KEY = 'odysseus-fork-seen-activity';

export function digestBanner(d) {
  if (!d || !d.since_id || !d.events) return '';
  const c = d.counts || {};
  const parts = [];
  const add = (n, one, many) => { if (n) parts.push(`${n} ${n === 1 ? one : many}`); };
  add(c.drafted, 'research proposal drafted', 'research proposals drafted');
  add(c.merged, 'item merged', 'items merged');
  add(c.failed, 'item failed', 'items failed');
  add(c.promoted, 'instruction rewrite went live', 'instruction rewrites went live');
  add(c.rewrite_candidates, 'rewrite candidate to review', 'rewrite candidates to review');
  if (d.ready_to_merge) parts.push(`${d.ready_to_merge} commit${d.ready_to_merge === 1 ? '' : 's'} ready to merge (Queue tab)`);
  const attention = (d.attention || []).map(a => `<li class="si-bad">${esc(a.summary)}</li>`).join('');
  if (!parts.length && !attention) return '';
  return `
    <div class="si-digest si-card">
      <div class="si-row si-row-baseline"><strong>While you were away</strong>
        <span class="si-muted">${d.events} event${d.events === 1 ? '' : 's'}</span><span class="si-spacer"></span>
        <button type="button" class="memory-toolbar-btn" data-act="digest-seen" data-id="${esc(String(d.latest_id))}">Got it</button></div>
      ${parts.length ? `<div>${esc(parts.join(' · '))}</div>` : ''}
      ${attention ? `<ul class="si-list">${attention}</ul>` : ''}
    </div>`;
}
