// Fork: Self-Improve appearance tokens (static/css/selfimprove.css).
// Pure helpers plus apply/load/save against localStorage. Applied on every
// page load by panel.js, so a saved look persists without a server round trip.

export const STORAGE_KEY = 'odysseus-fork-ui-tokens';

export const DENSITY = {
  compact: [1, 2, 4, 6, 8],
  normal: [2, 4, 6, 8, 12],
  roomy: [3, 6, 9, 12, 18],
};

export const DEFAULTS = { radius: 6, density: 'normal', font: '' };

// Fonts are free text, so keep them to a safe CSS font-family list.
const FONT_RE = /^[A-Za-z0-9 ,'"_-]{1,200}$/;

export function normalize(raw = {}) {
  const radius = Math.max(0, Math.min(16, Math.round(Number(raw.radius ?? DEFAULTS.radius)) || 0));
  const density = Object.hasOwn(DENSITY, raw.density) ? raw.density : DEFAULTS.density;
  const font = typeof raw.font === 'string' && FONT_RE.test(raw.font.trim()) ? raw.font.trim() : '';
  return { radius, density, font };
}

// The CSS custom properties a setting maps to.
export function tokensFor(settings) {
  const s = normalize(settings);
  const [s1, s2, s3, s4, s5] = DENSITY[s.density];
  const out = {
    '--ui-radius': `${s.radius}px`,
    '--ui-radius-sm': `${Math.max(0, Math.round(s.radius * 2 / 3))}px`,
    '--ui-space-1': `${s1}px`, '--ui-space-2': `${s2}px`, '--ui-space-3': `${s3}px`,
    '--ui-space-4': `${s4}px`, '--ui-space-5': `${s5}px`,
  };
  if (s.font) out['--ui-font'] = s.font;
  return out;
}

// Presets live in themes/presets.json, data only, so a "config" proposal can
// add one through the queue (that folder is in its allowed paths).
export const PRESETS_URL = '/static/js/selfimprove/themes/presets.json';
const PRESET_ID_RE = /^[a-z0-9][a-z0-9-]{0,39}$/;

export function normalizePresets(data) {
  const out = [];
  const seen = new Set();
  for (const p of (data && Array.isArray(data.presets) ? data.presets : [])) {
    if (!p || !PRESET_ID_RE.test(String(p.id)) || seen.has(p.id)) continue;
    seen.add(p.id);
    out.push({ id: p.id, label: String(p.label || p.id).slice(0, 60), ...normalize(p) });
  }
  return out;
}

export async function loadPresets(fetchFn = globalThis.fetch) {
  try {
    const res = await fetchFn(PRESETS_URL, { cache: 'no-cache' });
    if (!res.ok) return [];
    return normalizePresets(await res.json());
  } catch (_) {
    return [];
  }
}

// Which preset the current settings match, if any.
export function matchPreset(settings, presets) {
  const s = normalize(settings);
  const hit = presets.find(p => p.radius === s.radius && p.density === s.density && p.font === s.font);
  return hit ? hit.id : '';
}

export function load(storage = globalThis.localStorage) {
  try { return normalize(JSON.parse(storage.getItem(STORAGE_KEY) || '{}')); } catch (_) { return { ...DEFAULTS }; }
}

export function apply(settings, root = globalThis.document?.documentElement) {
  if (!root) return;
  const tokens = tokensFor(settings);
  root.style.removeProperty('--ui-font');
  for (const [k, v] of Object.entries(tokens)) root.style.setProperty(k, v);
}

export function save(settings, storage = globalThis.localStorage) {
  const s = normalize(settings);
  storage.setItem(STORAGE_KEY, JSON.stringify(s));
  apply(s);
  return s;
}

export function reset(storage = globalThis.localStorage) {
  storage.removeItem(STORAGE_KEY);
  const root = globalThis.document?.documentElement;
  if (root) for (const k of Object.keys(tokensFor({ ...DEFAULTS, font: 'x' }))) root.style.removeProperty(k);
  return { ...DEFAULTS };
}
