// Fork: Queue tab: approved items in run order. Reorder, hold, pause the
// whole queue, and see finished or failed runs.
import { api } from '../api.js';
import { integrationPanel, moveId, proposalCard, queueRow, sandboxLine } from '../render.js';

export const id = 'queue';
export const label = 'Queue';

let lastIds = [];
let diff = null;   // integration diff while open

export async function render(el, ctx) {
  const [data, integ] = await Promise.all([
    api('/queue'),
    api('/integration').catch(() => null),
  ]);
  const items = data.items;
  lastIds = items.filter(p => p.status === 'approved').map(p => p.id);
  const runnable = items.some(p => p.status === 'approved' && !p.held);
  el.innerHTML = `
    <div class="si-row">
      <span>${data.paused ? '<strong class="si-bad">Queue paused</strong>'
        : '<span title="Schedule the Self-Improve queue task in Tasks to run it unattended">Runs from the scheduled queue task, or one at a time here</span>'}</span>
      ${data.runner_busy ? '<span class="si-muted">working on an item…</span>' : ''}
      <span class="si-spacer"></span>
      <button class="memory-toolbar-btn" data-act="q-run" ${data.runner_busy || data.paused || !runnable ? 'disabled' : ''} title="${runnable ? 'Run the next item now' : 'Nothing runnable: every queued item is on hold'}">Run next</button>
      <button class="memory-toolbar-btn ${data.paused ? 'active' : ''}" data-act="q-pause">${data.paused ? 'Resume' : 'Pause'}</button>
    </div>
    ${sandboxLine(data.sandbox)}
    <div id="si-status" class="si-status"></div>
    <div class="si-scroll si-gap-3">
      ${integrationPanel(integ, diff)}
      ${items.length ? items.map((p, i) => queueRow(p, i, items.length)).join('') : '<div class="si-faint">Nothing queued. Approve proposals to add them.</div>'}
      ${data.history.length ? `<div class="si-heading si-subtle"><strong>Finished</strong></div>${data.history.map(p => proposalCard(p, false)).join('')}` : ''}
    </div>`;
  if (items.some(p => p.status === 'running') || data.runner_busy) ctx.pollSoon(4000);
}

export async function onAction(act, pid, el, ctx) {
  if (act === 'q-up' || act === 'q-down') {
    const ids = moveId(lastIds, pid, act === 'q-up' ? -1 : 1);
    await api('/queue/reorder', { method: 'POST', body: { ids } });
    return true;
  }
  if (act === 'q-hold') {
    const held = el.querySelector(`[data-proposal="${CSS.escape(pid)}"] [data-act="q-hold"]`).textContent === 'Hold';
    await api(`/queue/${pid}/hold`, { method: 'POST', body: { held } });
    return true;
  }
  if (act === 'q-pause') {
    const paused = el.querySelector('[data-act="q-pause"]').textContent === 'Pause';
    await api('/queue/pause', { method: 'POST', body: { paused } });
    return true;
  }
  if (act === 'q-run') {
    const res = await api('/queue/run', { method: 'POST', body: { max_items: 1 } });
    ctx.setStatus(res.status === 'started' ? 'Running the next item.' : res.message || res.status);
    return true;
  }
  if (act === 'ig-diff') {
    diff = diff === null ? await api('/integration/diff') : null;
    return true;
  }
  if (act === 'ig-merge') {
    if (!confirm('Fast-forward your running branch to the reviewed queue work? Restart Odysseus afterwards to load Python changes.')) return false;
    const res = await api('/integration/merge', { method: 'POST', body: { head: pid } });
    diff = null;
    ctx.setStatus(`Merged ${res.merged} commit(s) into ${res.branch}. Restart Odysseus to load them.`);
    return true;
  }
  if (act === 'p-toggle') {
    const card = el.querySelector(`.si-proposal[data-proposal="${CSS.escape(pid)}"] .si-proposal-detail`);
    if (card) card.style.display = card.style.display === 'none' ? 'flex' : 'none';
    return false;
  }
  return false;
}
