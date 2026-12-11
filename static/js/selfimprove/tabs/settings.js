// Fork: Settings tab: which model and host the background work runs on
// (evals, rewrites, research, the queue). Nothing is picked for you: unset
// means upstream's background-task chain (utility model, then default model).
import { api } from '../api.js';
import * as appearance from '../appearance.js';
import { AUTOMATIONS, automationRow, automationTaskBody, esc, healthText, jobRow } from '../render.js';

export const id = 'settings';
export const label = 'Settings';

let lastPresets = [];


export function sourceText(bg) {
  if (bg.source === 'settings') return `Set here: <code>${esc(bg.model)}</code> at <code>${esc(bg.endpoint_url)}</code>`;
  if (bg.source === 'env') return `From ODYSSEUS_BG_ENDPOINT / ODYSSEUS_BG_MODEL: <code>${esc(bg.model)}</code> at <code>${esc(bg.endpoint_url)}</code>`;
  return 'Not set: background work uses your Background Tasks model, then your default chat model.'
    + (bg.partial_env ? ' <span class="si-warn">Only one of ODYSSEUS_BG_ENDPOINT / ODYSSEUS_BG_MODEL is set, so both are ignored.</span>' : '');
}

export async function render(el) {
  const [settings, tasks, presets] = await Promise.all([
    api('/settings'),
    api('/api/tasks').then(r => r.tasks || []).catch(() => null),
    appearance.loadPresets(),
  ]);
  lastPresets = presets;
  const bg = settings.bg_model;
  const jobs = settings.jobs || {};
  const health = bg.source === 'default' ? null : healthText(settings.health);
  const byAction = {};
  for (const t of tasks || []) if (t.action && !byAction[t.action]) byAction[t.action] = t;
  const mine = bg.source === 'settings';
  const look = appearance.load();
  el.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;overflow:auto;min-height:0;flex:1">
      <div><strong>Background model</strong></div>
      <div style="opacity:.9">Evals, instruction rewrites, research and the queue run on this model. Point it at a
        lighter model or a second machine to keep your chat model free. If it is unreachable, background work
        falls back to your normal models.</div>
      <div id="si-bg-current">${sourceText(bg)}</div>
      ${health ? `<div id="si-bg-health" class="${health.cls}">${esc(health.text)}</div>` : ''}
      <form id="si-bg-form" class="si-grid-form" data-saved="${esc(mine ? `${bg.endpoint_url}\n${bg.model}` : '')}">
        <label>Endpoint URL
          <input name="endpoint_url" placeholder="http://192.168.1.50:11434/v1" class="si-field" value="${esc(mine ? bg.endpoint_url : '')}"></label>
        <label>Model
          <input name="model" placeholder="the model name as that server lists it" class="si-field" value="${esc(mine ? bg.model : '')}"></label>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="memory-toolbar-btn" data-act="bg-test">Test</button>
          <button type="button" class="memory-toolbar-btn" data-act="bg-save">Save</button>
          ${mine ? '<button type="button" class="memory-toolbar-btn" data-act="bg-clear">Clear</button>' : ''}
        </div>
      </form>
      <div id="si-status" class="si-status"></div>
      ${Object.keys(jobs).length ? `<div class="si-muted">Per job (optional): give one job its own model, e.g. a stronger
        coder for the queue implementer and a small fast model for research.</div>
      <div id="si-jobs" class="si-col">${Object.entries(jobs).map(([j, c]) => jobRow(j, c)).join('')}</div>` : ''}
      <div style="margin-top:6px"><strong>Research</strong></div>
      <label class="si-row"><input type="checkbox" data-act="research-fetch"${(settings.research || {}).fetch_pages ? ' checked' : ''}>
        Read the top result pages, not only search snippets</label>
      <div class="si-muted">Better proposals, at the cost of up to 6 page downloads per run. Pages are fetched read-only from
        public addresses, size-capped, and given to the model as untrusted text.</div>
      <div style="margin-top:6px"><strong>Automation</strong></div>
      <div style="opacity:.9">Scheduled tasks that run self-improvement while you are away. They appear in Tasks
        like any other, and nothing they do changes the app without your approval.</div>
      ${tasks === null ? '<div class="si-warn">Could not load Tasks.</div>'
        : AUTOMATIONS.map(a => automationRow(a, byAction[a.action])).join('')}
      <div style="margin-top:6px"><strong>Appearance</strong></div>
      <div class="si-muted">Shape and spacing of the Self-Improve UI. Colours follow your Odysseus theme.</div>
      <form id="si-look-form" class="si-grid-form">
        ${presets.length ? `<label>Preset
          <select name="preset" class="si-field" data-act="look-preset">
            <option value="">Custom</option>${presets.map(p =>
              `<option value="${esc(p.id)}"${p.id === appearance.matchPreset(look, presets) ? ' selected' : ''}>${esc(p.label)}</option>`).join('')}
          </select></label>` : ''}
        <label>Corner radius <span id="si-look-radius-val">${look.radius}px</span>
          <input name="radius" type="range" min="0" max="16" step="1" value="${look.radius}"></label>
        <label>Density
          <select name="density" class="si-field">${Object.keys(appearance.DENSITY).map(d =>
            `<option value="${d}"${d === look.density ? ' selected' : ''}>${d}</option>`).join('')}</select></label>
        <label>Font (CSS font-family, blank = theme font)
          <input name="font" class="si-field" placeholder="'JetBrains Mono', monospace" value="${esc(look.font)}"></label>
        <div class="si-row">
          <button type="button" class="memory-toolbar-btn" data-act="look-save">Apply</button>
          <button type="button" class="memory-toolbar-btn" data-act="look-reset">Reset</button>
        </div>
      </form>
      <div class="si-muted">For Ollama on another machine, start it with <code>OLLAMA_HOST=0.0.0.0</code> and use
        <code>http://&lt;that-machine&gt;:11434/v1</code>. If the endpoint needs an API key, add it under Settings → Add Models
        with the same URL; the key is reused from there.</div>
    </div>`;
  const range = el.querySelector('#si-look-form [name="radius"]');
  range?.addEventListener('input', () => {
    el.querySelector('#si-look-radius-val').textContent = `${range.value}px`;
  });
}

function formValues(el) {
  const f = el.querySelector('#si-bg-form');
  return { endpoint_url: f.endpoint_url.value.trim(), model: f.model.value.trim() };
}

export async function onAction(act, _id, el, ctx) {
  if (act === 'bg-test') {
    ctx.setStatus('Testing…');
    const body = formValues(el);
    const res = await api('/settings/bg-model/test', { method: 'POST', body });
    ctx.setStatus(res.ok ? `Reachable: replied "${res.reply}" in ${res.seconds}s.` : `Failed: ${res.error}`, !res.ok);
    // Testing the saved model records its health; re-render to show it. A
    // draft that is not saved yet stays in the form.
    const f = el.querySelector('#si-bg-form');
    return f.dataset.saved === `${body.endpoint_url}\n${body.model}`;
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
  if (act === 'look-preset') {
    const f = el.querySelector('#si-look-form');
    const p = lastPresets.find(x => x.id === f.preset.value);
    if (!p) return false;
    f.radius.value = p.radius;
    f.density.value = p.density;
    f.font.value = p.font;
    el.querySelector('#si-look-radius-val').textContent = `${p.radius}px`;
    appearance.apply(p);   // preview; Apply saves it
    ctx.setStatus(`Previewing ${p.label}. Apply to keep it.`);
    return false;
  }
  if (act === 'look-save') {
    const f = el.querySelector('#si-look-form');
    const saved = appearance.save({ radius: f.radius.value, density: f.density.value, font: f.font.value });
    ctx.setStatus(saved.font || !f.font.value.trim() ? 'Appearance saved.' : 'Appearance saved; that font name was not accepted.');
    return true;
  }
  if (act === 'look-reset') {
    appearance.reset();
    ctx.setStatus('Appearance reset.');
    return true;
  }
  if (act === 'research-fetch') {
    const box = el.querySelector('[data-act="research-fetch"]');
    const res = await api('/settings/research', { method: 'PUT', body: { fetch_pages: box.checked } });
    ctx.setStatus(res.research.fetch_pages ? 'Research will read result pages.' : 'Research will use snippets only.');
    return true;
  }
  if (act === 'job-save' || act === 'job-clear') {
    const row = el.querySelector(`.si-job[data-job="${CSS.escape(_id)}"]`);
    const body = act === 'job-clear' ? { endpoint_url: '', model: '' }
      : { endpoint_url: row.querySelector('[name="endpoint_url"]').value.trim(), model: row.querySelector('[name="model"]').value.trim() };
    await api(`/settings/bg-model/jobs/${encodeURIComponent(_id)}`, { method: 'PUT', body });
    ctx.setStatus(act === 'job-clear' ? 'That job uses the background model again.' : 'Saved.');
    return true;
  }
  if (act === 'bg-clear') {
    await api('/settings/bg-model', { method: 'PUT', body: { endpoint_url: '', model: '' } });
    ctx.setStatus('Cleared.');
    return true;
  }
  return false;
}
