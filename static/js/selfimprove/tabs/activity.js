// Fork: Activity tab: everything the self-improvement system did, newest first.
import { api } from '../api.js';
import { SEEN_KEY, esc, kindColor, tone } from '../render.js';

export const id = 'activity';
export const label = 'Activity';

export async function render(el) {
  const { events } = await api('/activity?limit=200');
  // Reading the log counts as catching up: the Proposals digest starts over.
  if (events.length) {
    try { localStorage.setItem(SEEN_KEY, String(events[0].id)); } catch (_) { /* storage blocked */ }
  }
  el.innerHTML = `
    <div class="si-row">
      <span>${events.length ? `${events.length} most recent events` : ''}</span>
      <span class="si-spacer"></span>
      <button class="memory-toolbar-btn" data-act="refresh">Refresh</button>
    </div>
    <div id="si-status" class="si-status"></div>
    <div class="si-scroll si-gap-2">
      ${events.length ? events.map(ev => `
        <div class="si-event">
          <span class="si-faint si-nowrap">${esc(new Date(ev.created_at + 'Z').toLocaleString())}</span>
          <span class="si-nowrap ${tone(kindColor(ev.kind, ev.summary))}">${esc(ev.kind)}</span>
          <span>${esc(ev.summary)}</span>
        </div>`).join('') : '<div class="si-faint">Nothing has happened yet.</div>'}
    </div>`;
}

export async function onAction(act) {
  return act === 'refresh';
}
