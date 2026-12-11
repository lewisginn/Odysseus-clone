// Fork: shared fetch helper for the Self-Improve UI.
export const API = `${window.location.origin}/api/selfimprove`;

// Paths are relative to /api/selfimprove unless they start with /api/ (e.g. /api/tasks).
export async function api(path, opts = {}) {
  const url = path.startsWith('/api/') ? `${window.location.origin}${path}` : `${API}${path}`;
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
  return data;
}
