// Fork: Self-Improve panel (FORK_NOTES.md). A tab shell; each tab lives in
// ./tabs/ and exports { id, label, render(el, ctx), onAction(act, id, el, ctx) }.
// Self-wiring: binds #rail-selfimprove and #tool-selfimprove-btn itself, so
// upstream app.js is untouched.

import { makeWindowDraggable } from '../windowDrag.js';
import { esc } from './render.js';
import * as instructionsTab from './tabs/instructions.js';
import * as evalsTab from './tabs/evals.js';
import * as proposalsTab from './tabs/proposals.js';
import * as queueTab from './tabs/queue.js';
import * as activityTab from './tabs/activity.js';
import * as settingsTab from './tabs/settings.js';
import * as appearance from './appearance.js';

// Saved look for the Self-Improve UI (Settings > Appearance), applied on every load.
try { appearance.apply(appearance.load()); } catch (_) { /* storage blocked */ }

const MODAL_ID = 'selfimprove-modal';
const TABS = [proposalsTab, queueTab, instructionsTab, evalsTab, activityTab, settingsTab];
let current = TABS[0];
let pollTimer = null;
let lastStatus = null;   // survives the re-render that follows an action
let escHandler = null;

function body() { return document.querySelector(`#${MODAL_ID} .modal-body`); }

const ctx = {
  setStatus(msg, isError = false) {
    lastStatus = msg ? { msg, isError } : null;
    const el = document.getElementById('si-status');
    if (!el) return;
    el.textContent = msg || '';
    el.style.color = isError ? 'var(--red)' : 'var(--fg)';
  },
  pollSoon(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(render, ms);
  },
};

export function registerTab(tab) {
  if (!TABS.some(t => t.id === tab.id)) TABS.splice(TABS.length - 2, 0, tab); // before Activity and Settings
}

async function render() {
  const el = body();
  if (!el) return;
  clearTimeout(pollTimer);
  try {
    await current.render(el, ctx);
    if (lastStatus) ctx.setStatus(lastStatus.msg, lastStatus.isError);
  } catch (e) {
    el.innerHTML = `<div class="si-bad">${esc(e.message)}</div>`;
  }
}

async function runAction(control) {
  lastStatus = null;
  try {
    const rerender = await current.onAction(control.dataset.act, control.dataset.id, body(), ctx);
    if (rerender) await render();
  } catch (err) {
    ctx.setStatus(err.message, true);
  }
}

function renderTabs(modal) {
  modal.querySelector('.memory-tabs').innerHTML = TABS.map(t =>
    `<button class="memory-tab ${t === current ? 'active' : ''}" data-tab="${t.id}" role="tab" aria-selected="${t === current}">${esc(t.label)}</button>`).join('');
}

function switchTab(tabId) {
  const tab = TABS.find(t => t.id === tabId);
  if (!tab) return;
  current = tab;
  lastStatus = null;
  renderTabs(document.getElementById(MODAL_ID));
  render();
}

export function isOpen() { return !!document.getElementById(MODAL_ID); }

export function close() {
  clearTimeout(pollTimer);
  document.getElementById(MODAL_ID)?.remove();
  if (escHandler) document.removeEventListener('keydown', escHandler);
  escHandler = null;
  document.getElementById('rail-selfimprove')?.classList.remove('active');
}

export function open(tabId) {
  if (isOpen()) { if (tabId) switchTab(tabId); return; }
  if (tabId) current = TABS.find(t => t.id === tabId) || current;
  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.id = MODAL_ID;
  modal.innerHTML = `
    <div class="modal-content" style="font-family:var(--font-family, 'Fira Code', monospace);width:min(820px,95vw);height:min(82vh,860px);display:flex;flex-direction:column">
      <div class="modal-header">
        <h4>Self-Improve</h4>
        <span class="si-spacer"></span>
        <button class="close-btn" id="selfimprove-close" aria-label="Close">✖</button>
      </div>
      <div class="memory-tabs" role="tablist"></div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:8px;overflow:hidden;flex:1;min-height:0"></div>
    </div>`;
  document.body.appendChild(modal);
  renderTabs(modal);
  makeWindowDraggable(modal, { content: modal.querySelector('.modal-content'),
                                header: modal.querySelector('.modal-header') });
  document.getElementById('selfimprove-close').addEventListener('click', close);
  // Forms in the panel never navigate (CSP forbids inline handlers, so do it here).
  modal.addEventListener('submit', (e) => e.preventDefault());
  modal.addEventListener('click', async (e) => {
    if (e.target === modal) { close(); return; }
    const tabBtn = e.target.closest('button[data-tab]');
    if (tabBtn) { switchTab(tabBtn.dataset.tab); return; }
    const btn = e.target.closest('button[data-act], input[type="checkbox"][data-act]');
    if (btn) await runAction(btn);
  });
  // Selects act on change, not click (a click only opens the list).
  modal.addEventListener('change', async (e) => {
    const sel = e.target.closest('select[data-act]');
    if (sel) await runAction(sel);
  });
  escHandler = (e) => {
    if (e.key !== 'Escape') return;
    if (e.target && e.target.closest && e.target.closest(`#${MODAL_ID} input, #${MODAL_ID} textarea`)) {
      e.target.blur();
      return;
    }
    close();
  };
  document.addEventListener('keydown', escHandler);
  document.getElementById('rail-selfimprove')?.classList.add('active');
  render();
}

function wire() {
  for (const id of ['rail-selfimprove', 'tool-selfimprove-btn']) {
    const btn = document.getElementById(id);
    if (btn && !btn.dataset.siWired) {
      btn.dataset.siWired = '1';
      btn.addEventListener('click', () => (isOpen() ? close() : open()));
    }
  }
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
else wire();

export default { open, close, isOpen, registerTab };
