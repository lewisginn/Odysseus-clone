// Fork: Activity tab: everything the self-improvement system did, newest first.
import { api } from '../api.js';
import { esc, kindColor } from '../render.js';

export const id = 'activity';
export const label = 'Activity';

export async function render(el) {
  const { events } = await api('/activity?limit=200');
  el.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center">
      <span>${events.length ? `${events.length} most recent events` : ''}</span>
      <span style="flex:1"></span>
      <button class="memory-toolbar-btn" data-act="refresh">Refresh</button>
    </div>
    <div id="si-status" style="min-height:1.2em"></div>
    <div style="display:flex;flex-direction:column;gap:4px;overflow:auto;min-height:0;flex:1">
      ${events.length ? events.map(ev => `
        <div class="si-event" style="display:flex;gap:8px;border-bottom:1px solid var(--border);padding:4px 0">
          <span style="opacity:.6;white-space:nowrap">${esc(new Date(ev.created_at + 'Z').toLocaleString())}</span>
          <span style="color:${kindColor(ev.kind, ev.summary)};white-space:nowrap">${esc(ev.kind)}</span>
          <span>${esc(ev.summary)}</span>
        </div>`).join('') : '<div style="opacity:.6">Nothing has happened yet.</div>'}
    </div>`;
}

export async function onAction(act) {
  return act === 'refresh';
}
