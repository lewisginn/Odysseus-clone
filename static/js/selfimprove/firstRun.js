// Fork: first-run "connect a model" prompt (FORK_NOTES.md).
// Odysseus ships no default model. When an admin opens the app and no model
// endpoint exists, show a dismissible card that points to the existing setup
// paths: the /setup chat guide, or Settings -> Add Models. It never picks a
// model or adds an endpoint itself.

import { shouldPromptConnect } from './render.js';

const DISMISS_KEY = 'odysseus-fork-connect-model-dismissed';
const CARD_ID = 'fork-connect-model-card';

function submitSlash(text) {
  const msg = document.getElementById('message');
  const form = document.getElementById('chat-form');
  if (!msg || !form) return false;
  msg.value = text;
  msg.dispatchEvent(new Event('input', { bubbles: true }));
  form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
  return true;
}

function removeCard() { document.getElementById(CARD_ID)?.remove(); }

function showCard() {
  if (document.getElementById(CARD_ID)) return;
  const card = document.createElement('div');
  card.id = CARD_ID;
  card.setAttribute('role', 'dialog');
  card.setAttribute('aria-label', 'Connect a model');
  card.style.cssText = [
    'position:fixed', 'left:50%', 'top:18%', 'transform:translateX(-50%)',
    'z-index:1000', 'width:min(520px,92vw)', 'background:var(--panel)', 'color:var(--fg)',
    'border:1px solid var(--border)', 'border-radius:8px', 'padding:14px 16px',
    "font-family:var(--font-family, 'Fira Code', monospace)", 'display:grid', 'gap:10px',
    'box-shadow:0 8px 30px rgba(0,0,0,.35)',
  ].join(';');
  card.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px">
      <strong>Connect a model to get started</strong>
      <span style="flex:1"></span>
      <button class="close-btn" data-act="dismiss" aria-label="Dismiss">✖</button>
    </div>
    <div>No model is connected. Odysseus does not pick one for you: use any local server or API provider.</div>
    <div style="border:1px solid var(--border);border-radius:6px;padding:8px 10px">
      <div style="font-weight:600;margin-bottom:4px">Ollama (local)</div>
      <div>Start Ollama, then add this endpoint:</div>
      <pre style="margin:4px 0 0"><code>http://localhost:11434/v1</code></pre>
      <div style="opacity:.75;margin-top:4px">In Docker use http://host.docker.internal:11434/v1</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="memory-toolbar-btn active" data-act="setup">Open setup guide</button>
      <button class="memory-toolbar-btn" data-act="settings">Settings → Add Models</button>
      <span style="flex:1"></span>
      <button class="memory-toolbar-btn" data-act="never">Don't show again</button>
    </div>`;
  card.addEventListener('click', (e) => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (!act) return;
    if (act === 'setup') {
      removeCard();
      if (!submitSlash('/setup')) document.getElementById('message')?.focus();
    } else if (act === 'settings') {
      removeCard();
      document.getElementById('user-bar-settings')?.click();
    } else if (act === 'never') {
      try { localStorage.setItem(DISMISS_KEY, '1'); } catch (_) {}
      removeCard();
    } else {
      removeCard();
    }
  });
  document.body.appendChild(card);
}

export async function checkModelConnected() {
  let dismissed = false;
  try { dismissed = localStorage.getItem(DISMISS_KEY) === '1'; } catch (_) {}
  if (dismissed) return false;
  let res;
  try {
    res = await fetch(`${window.location.origin}/api/model-endpoints`, { credentials: 'same-origin' });
  } catch (_) { return false; }
  let rows = null;
  if (res.ok) {
    try { rows = await res.json(); } catch (_) { rows = null; }
  }
  // Non-admins get 403: they cannot add endpoints, so they get no prompt.
  const show = shouldPromptConnect({ dismissed, status: res.status, rows });
  if (show) showCard();
  return show;
}

function start() { setTimeout(checkModelConnected, 1200); }

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
else start();
