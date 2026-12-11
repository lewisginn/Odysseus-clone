// Fork: Proposals tab: pending suggestions with drafted plans. Approve sends an
// item to the queue; edit or reject; manual proposals can be written here.
import { api } from '../api.js';
import { esc, filesFromText, proposalCard, proposalForm } from '../render.js';

export const id = 'proposals';
export const label = 'Proposals';

const expanded = new Set();
let filter = 'pending';
let editing = null;     // proposal id, or 'new'
let kinds = ['skill', 'mcp', 'config', 'core'];

export async function render(el, ctx) {
  const statuses = filter === 'all' ? '' : `?status=${filter}`;
  const data = await api(`/proposals${statuses}`);
  kinds = data.kinds || kinds;
  const items = data.proposals;
  const filters = ['pending', 'approved', 'rejected', 'all'].map(f =>
    `<button class="memory-toolbar-btn ${f === filter ? 'active' : ''}" data-act="p-filter" data-id="${f}">${f}</button>`).join('');
  el.innerHTML = `
    <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
      ${filters}
      <span style="flex:1"></span>
      <input id="si-research-focus" placeholder="Research focus (optional)" maxlength="300" aria-label="Research focus" style="width:220px;background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:2px 6px;font:inherit;font-size:12px;line-height:1.6" value="${esc(el.querySelector('#si-research-focus')?.value || '')}">
      <button class="memory-toolbar-btn" data-act="p-research" ${data.research_running ? 'disabled' : ''}
        title="Search the web (read-only) for tools and features to add, and draft proposals">${data.research_running ? 'Researching…' : 'Research now'}</button>
      <button class="memory-toolbar-btn" data-act="p-new">New proposal</button>
    </div>
    <div id="si-status" style="min-height:1.2em"></div>
    <div style="display:flex;flex-direction:column;gap:8px;overflow:auto;min-height:0;flex:1">
      ${editing === 'new' ? proposalForm({}, kinds) : ''}
      ${items.length ? items.map(p => editing === p.id ? proposalForm(p, kinds) : proposalCard(p, expanded.has(p.id))).join('')
        : `<div style="opacity:.6">No ${filter === 'all' ? '' : filter + ' '}proposals.</div>`}
    </div>`;
  if (data.research_running) ctx.pollSoon(4000);
}

function readForm(el, pid) {
  const form = el.querySelector(`form.si-proposal-form[data-id="${CSS.escape(pid || '')}"]`);
  const v = name => form.querySelector(`[name="${name}"]`).value;
  return { title: v('title'), summary: v('summary'), plan: v('plan'), files: filesFromText(v('files')),
           risks: v('risks'), kind: v('kind'), effort: v('effort') };
}

export async function onAction(act, pid, el, ctx) {
  switch (act) {
    case 'p-filter': filter = pid; editing = null; return true;
    case 'p-toggle': expanded.has(pid) ? expanded.delete(pid) : expanded.add(pid); return true;
    case 'p-new': editing = 'new'; return true;
    case 'p-edit': editing = pid; return true;
    case 'p-cancel': editing = null; return true;
    case 'p-save': {
      const body = readForm(el, pid);
      if (pid) await api(`/proposals/${pid}`, { method: 'PATCH', body });
      else await api('/proposals', { method: 'POST', body });
      editing = null;
      return true;
    }
    case 'p-approve':
      await api(`/proposals/${pid}/approve`, { method: 'POST' });
      ctx.setStatus('Approved and added to the queue.');
      return true;
    case 'p-reject': await api(`/proposals/${pid}/reject`, { method: 'POST' }); return true;
    case 'p-retry': await api(`/proposals/${pid}/retry`, { method: 'POST' }); return true;
    case 'p-delete':
      if (!confirm('Delete this proposal?')) return false;
      await api(`/proposals/${pid}`, { method: 'DELETE' });
      return true;
    case 'p-research':
      await api('/research/run', { method: 'POST',
        body: { focus: el.querySelector('#si-research-focus')?.value.trim() || null } });
      ctx.setStatus('Research started. New proposals appear here when it finishes.');
      return true;
    default: return false;
  }
}
