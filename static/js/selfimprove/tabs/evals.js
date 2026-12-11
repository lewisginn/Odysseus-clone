// Fork: Evals tab. The fixed prompts and checks every instruction rewrite and
// skill must pass. Bundled cases ship with the fork; yours live in
// <data>/selfimprove/evals/editor.json and override bundled ones by id.
import { api } from '../api.js';
import { esc, evalCaseForm, evalCaseRow, parseChecks } from '../render.js';

export const id = 'evals';
export const label = 'Evals';

let cases = [];
let editing = null;     // null: no form; {}: new case; a case: edit it

export async function render(el) {
  const data = await api('/evals/editor');
  cases = data.cases || [];
  const on = cases.filter(c => c.enabled).length;
  el.innerHTML = `
    <div class="si-row">
      <span>${on} active case(s). A rewrite or skill goes live only if it doesn't do worse on these.</span>
      <span class="si-spacer"></span>
      <button type="button" class="memory-toolbar-btn" data-act="ev-new">New case</button>
    </div>
    <div id="si-status" class="si-status"></div>
    <div class="si-col si-scroll">
      ${editing ? evalCaseForm(editing) : ''}
      ${cases.map(evalCaseRow).join('') || '<div class="si-muted">No eval cases.</div>'}
      <div class="si-faint">Stored in <code>${esc(data.file || '')}</code>.</div>
    </div>`;
}

export async function onAction(act, caseId, el, ctx) {
  if (act === 'ev-new') { editing = {}; return true; }
  if (act === 'ev-edit') { editing = cases.find(c => c.id === caseId) || null; return true; }
  if (act === 'ev-cancel') { editing = null; return true; }
  if (act === 'ev-save') {
    const f = el.querySelector('#si-eval-form');
    const { checks, errors } = parseChecks(f.checks.value);
    if (errors.length) { ctx.setStatus(errors.join('; '), true); return false; }
    const cid = f.case_id.value.trim();
    if (!cid) { ctx.setStatus('Give the case an id.', true); return false; }
    await api(`/evals/editor/${encodeURIComponent(cid)}`, {
      method: 'PUT', body: { prompt: f.prompt.value.trim(), checks, rubric: f.rubric.value.trim() } });
    editing = null;
    ctx.setStatus(`Saved ${cid}.`);
    return true;
  }
  if (act === 'ev-delete') {
    if (!confirm(`Remove your case ${caseId}?`)) return false;
    await api(`/evals/editor/${encodeURIComponent(caseId)}`, { method: 'DELETE' });
    ctx.setStatus(`Removed ${caseId}.`);
    return true;
  }
  if (act === 'ev-off' || act === 'ev-on') {
    await api(`/evals/editor/${encodeURIComponent(caseId)}/enabled`, { method: 'POST', body: { enabled: act === 'ev-on' } });
    ctx.setStatus(`${caseId} switched ${act === 'ev-on' ? 'on' : 'off'}.`);
    return true;
  }
  return false;
}
