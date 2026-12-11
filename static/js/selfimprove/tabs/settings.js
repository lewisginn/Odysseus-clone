// Fork: Settings tab: which model and host the background work runs on
// (evals, rewrites, research, the queue). Nothing is picked for you: unset
// means upstream's background-task chain (utility model, then default model).
import { api } from '../api.js';
import { AUTOMATIONS, automationRow, automationTaskBody, esc } from '../render.js';

export const id = 'settings';
export const label = 'Settings';

const FIELD = 'background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:4px 6px;font:inherit;width:100%;box-sizing:border-box';

export function sourceText(bg) {
  if (bg.source === 'settings') return `Set here: <code>${esc(bg.model)}</code> at <code>${esc(bg.endpoint_url)}</code>`;
  if (bg.source === 'env') return `From ODYSSEUS_BG_ENDPOINT / ODYSSEUS_BG_MODEL: <code>${esc(bg.model)}</code> at <code>${esc(bg.endpoint_url)}</code>`;
  return 'Not set: background work uses your Background Tasks model, then your default chat model.'
    + (bg.partial_env ? ' <span style="color:var(--warn)">Only one of ODYSSEUS_BG_ENDPOINT / ODYSSEUS_BG_MODEL is set, so both are ignored.</span>' : '');
}

export async function render(el) {
  const [{ bg_model: bg }, tasks] = await Promise.all([
    api('/settings'),
    api('/api/tasks').then(r => r.tasks || []).catch(() => null),
  ]);
  const byAction = {};
  for (const t of tasks || []) if (t.action && !byAction[t.action]) byAction[t.action] = t;
  const mine = bg.source === 'settings';
  el.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;overflow:auto;min-height:0;flex:1">
      <div><strong>Background model</strong></div>
      <div style="opacity:.9">Evals, instruction rewrites, research and the queue run on this model. Point it at a
        lighter model or a second machine to keep your chat model free. If it is unreachable, background work
        falls back to your normal models.</div>
      <div id="si-bg-current">${sourceText(bg)}</div>
      <form id="si-bg-form" style="display:grid;gap:6px;max-width:560px">
        <label>Endpoint URL
          <input name="endpoint_url" placeholder="http://192.168.1.50:11434/v1" style="${FIELD}" value="${esc(mine ? bg.endpoint_url : '')}"></label>
        <label>Model
          <input name="model" placeholder="the model name as that server lists it" style="${FIELD}" value="${esc(mine ? bg.model : '')}"></label>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="memory-toolbar-btn" data-act="bg-test">Test</button>
          <button type="button" class="memory-toolbar-btn" data-act="bg-save">Save</button>
          ${mine ? '<button type="button" class="memory-toolbar-btn" data-act="bg-clear">Clear</button>' : ''}
        </div>
      </form>
      <div id="si-status" style="min-height:1.2em"></div>
      <div style="margin-top:6px"><strong>Automation</strong></div>
      <div style="opacity:.9">Scheduled tasks that run self-improvement while you are away. They appear in Tasks
        like any other, and nothing they do changes the app without your approval.</div>
      ${tasks === null ? '<div style="color:var(--warn)">Could not load Tasks.</div>'
        : AUTOMATIONS.map(a => automationRow(a, byAction[a.action])).join('')}
      <div style="opacity:.7">For Ollama on another machine, start it with <code>OLLAMA_HOST=0.0.0.0</code> and use
        <code>http://&lt;that-machine&gt;:11434/v1</code>. If the endpoint needs an API key, add it under Settings → Add Models
        with the same URL; the key is reused from there.</div>
    </div>`;
}

function formValues(el) {
  const f = el.querySelector('#si-bg-form');
  return { endpoint_url: f.endpoint_url.value.trim(), model: f.model.value.trim() };
}

export async function onAction(act, _id, el, ctx) {
  if (act === 'bg-test') {
    ctx.setStatus('Testing…');
    const res = await api('/settings/bg-model/test', { method: 'POST', body: formValues(el) });
    ctx.setStatus(res.ok ? `Reachable: replied "${res.reply}" in ${res.seconds}s.` : `Failed: ${res.error}`, !res.ok);
    return false;
  }
  if (act === 'bg-save') {
    await api('/settings/bg-model', { method: 'PUT', body: formValues(el) });
    ctx.setStatus('Saved.');
    return true;
  }
  if (act === 'auto-add') {
    const a = AUTOMATIONS.find(x => x.action === _id);
    if (!a) return false;
    await api('/api/tasks', { method: 'POST', body: automationTaskBody(a) });
    ctx.setStatus(`Scheduled: ${a.label.toLowerCase()}, ${a.describe}.`);
    return true;
  }
  if (act === 'auto-pause' || act === 'auto-resume') {
    await api(`/api/tasks/${encodeURIComponent(_id)}/${act === 'auto-pause' ? 'pause' : 'resume'}`, { method: 'POST' });
    return true;
  }
  if (act === 'auto-remove') {
    if (!confirm('Remove this scheduled task?')) return false;
    await api(`/api/tasks/${encodeURIComponent(_id)}`, { method: 'DELETE' });
    ctx.setStatus('Removed.');
    return true;
  }
  if (act === 'bg-clear') {
    await api('/settings/bg-model', { method: 'PUT', body: { endpoint_url: '', model: '' } });
    ctx.setStatus('Cleared.');
    return true;
  }
  return false;
}
