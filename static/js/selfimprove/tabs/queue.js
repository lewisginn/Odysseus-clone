// Fork: Queue tab: approved items in run order. Reorder, hold, pause the
// whole queue, and see finished or failed runs.
import { api } from '../api.js';
import { integrationPanel, moveId, proposalCard, queueRow } from '../render.js';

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
  el.innerHTML = `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span>${data.paused ? '<strong style="color:var(--red)">Queue paused</strong>'
        : '<span title="Schedule the Self-Improve queue task in Tasks to run it unattended">Runs from the scheduled queue task, or one at a time here</span>'}</span>
      ${data.runner_busy ? '<span style="opacity:.7">working on an item…</span>' : ''}
      <span style="flex:1"></span>
      <button class="memory-toolbar-btn" data-act="q-run" ${data.runner_busy || data.paused || !items.length ? 'disabled' : ''} title="Run the next item now">Run next</button>
      <button class="memory-toolbar-btn ${data.paused ? 'active' : ''}" data-act="q-pause">${data.paused ? 'Resume' : 'Pause'}</button>
    </div>
    <div id="si-status" style="min-height:1.2em"></div>
    <div style="display:flex;flex-direction:column;gap:6px;overflow:auto;min-height:0;flex:1">
      ${integrationPanel(integ, diff)}
      ${items.length ? items.map((p, i) => queueRow(p, i, items.length)).join('') : '<div style="opacity:.6">Nothing queued. Approve proposals to add them.</div>'}
      ${data.history.length ? `<div style="margin-top:10px;opacity:.8"><strong>Finished</strong></div>${data.history.map(p => proposalCard(p, false)).join('')}` : ''}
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
