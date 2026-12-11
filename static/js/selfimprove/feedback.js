// Fork: thumbs up/down on assistant replies (FORK_NOTES.md, milestone 3).
// Ratings feed the instruction rewrite cycle. A thumbs down can carry a
// short note ("too long", "wrong language"), which matters most to the
// rewrite. Injected into each reply's action bar, the same way the TTS
// button is, so upstream's renderer stays untouched.

import { nextRating, rateableIds } from './render.js';

const API = `${window.location.origin}/api/selfimprove/feedback`;
const UP = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 10v11H3V10z"/><path d="M7 10l4-8a3 3 0 0 1 3 3v4h6a2 2 0 0 1 2 2l-2 8a2 2 0 0 1-2 2H7"/></svg>';
const DOWN = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 14V3h4v11z"/><path d="M17 14l-4 8a3 3 0 0 1-3-3v-4H4a2 2 0 0 1-2-2l2-8a2 2 0 0 1 2-2h11"/></svg>';
const ratings = new Map();   // message id -> -1 | 0 | 1
let disabled = false;        // set when the API is unavailable (e.g. 404)

async function post(path, body) {
  const res = await fetch(`${API}${path}`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (res.status === 404) disabled = true;
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function paint(wrap) {
  const id = wrap.dataset.dbId;
  const r = ratings.get(id) || 0;
  wrap.querySelectorAll('.si-fb').forEach(btn => {
    const on = Number(btn.dataset.rating) === r;
    btn.classList.toggle('active', on);
    btn.style.color = on ? (r > 0 ? 'var(--green)' : 'var(--red)') : '';
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}

function askNote(anchor) {
  return new Promise(resolve => {
    const box = document.createElement('span');
    box.className = 'si-fb-note';
    box.style.cssText = 'display:inline-flex;gap:4px;align-items:center;margin-left:4px';
    box.innerHTML = '<input type="text" maxlength="1000" placeholder="What was wrong? (optional)" '
      + 'style="background:var(--panel);color:var(--fg);border:1px solid var(--border);border-radius:4px;padding:1px 6px;font:inherit;font-size:.85em;width:16em">';
    const input = box.querySelector('input');
    let done = false;
    const finish = (val) => { if (done) return; done = true; box.remove(); resolve(val); };
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') finish(input.value.trim());
      else if (e.key === 'Escape') finish('');
    });
    input.addEventListener('blur', () => finish(input.value.trim()));
    anchor.after(box);
    input.focus();
  });
}

async function onClick(wrap, btn, e) {
  e.stopPropagation();
  const id = wrap.dataset.dbId;
  const clicked = Number(btn.dataset.rating);
  const rating = nextRating(ratings.get(id) || 0, clicked);
  const prev = ratings.get(id) || 0;
  ratings.set(id, rating);
  paint(wrap);
  try {
    const note = rating === -1 ? await askNote(btn) : '';
    await post('', { message_id: id, rating, note });
  } catch (_) {
    ratings.set(id, prev);
    paint(wrap);
  }
}

function decorate(wrap) {
  if (disabled || !wrap.dataset.dbId) return false;
  const actions = wrap.querySelector('.msg-actions');
  if (!actions || actions.querySelector('.si-fb')) return false;
  for (const [rating, icon, title] of [[1, UP, 'Good reply'], [-1, DOWN, 'Bad reply']]) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'msg-action-btn si-fb';
    b.dataset.rating = String(rating);
    b.title = title;
    b.setAttribute('aria-label', title);
    b.innerHTML = icon;
    b.addEventListener('click', (e) => onClick(wrap, b, e));
    actions.appendChild(b);
  }
  paint(wrap);
  return true;
}

let pending = new Set();
let timer = null;

async function flush() {
  timer = null;
  const wraps = [...pending].filter(w => w.isConnected);
  pending = new Set();
  const fresh = wraps.filter(decorate);
  const ids = rateableIds(fresh).filter(id => !ratings.has(id));
  if (!ids.length || disabled) return;
  try {
    const { ratings: got } = await post('/ratings', { message_ids: ids });
    for (const id of ids) ratings.set(id, got[id] || 0);
    fresh.forEach(paint);
  } catch (_) { /* ratings are cosmetic; buttons still work */ }
}

function queue(nodes) {
  for (const n of nodes) pending.add(n);
  if (!timer) timer = setTimeout(flush, 150);
}

export function scan(root = document) {
  queue(root.querySelectorAll('.msg-ai[data-db-id]'));
}

function start() {
  const host = document.getElementById('chat-history') || document.body;
  scan(host);
  new MutationObserver((muts) => {
    const found = [];
    for (const m of muts) {
      const t = m.target.closest ? m.target.closest('.msg-ai[data-db-id]') : null;
      if (t) found.push(t);
      for (const n of m.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.matches('.msg-ai[data-db-id]')) found.push(n);
        found.push(...n.querySelectorAll('.msg-ai[data-db-id]'));
      }
    }
    if (found.length) queue(found);
  }).observe(host, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-db-id'] });
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
else start();
