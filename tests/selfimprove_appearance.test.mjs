// Fork: appearance tokens for the Self-Improve UI.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DEFAULTS, STORAGE_KEY, load, normalize, save, tokensFor, reset } from '../static/js/selfimprove/appearance.js';

function memoryStorage() {
  const m = new Map();
  return { getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k) };
}

test('normalize clamps and rejects unsafe values', () => {
  assert.deepEqual(normalize({}), DEFAULTS);
  assert.equal(normalize({ radius: 99 }).radius, 16);
  assert.equal(normalize({ radius: -3 }).radius, 0);
  assert.equal(normalize({ radius: 'x' }).radius, 0);
  assert.equal(normalize({ density: 'huge' }).density, 'normal');
  assert.equal(normalize({ density: '__proto__' }).density, 'normal');
  assert.equal(normalize({ font: "'JetBrains Mono', monospace" }).font, "'JetBrains Mono', monospace");
  assert.equal(normalize({ font: 'x; background:url(evil)' }).font, '');
  assert.equal(normalize({ font: 'a}body{display:none' }).font, '');
});

test('tokensFor maps settings to CSS variables', () => {
  const t = tokensFor({ radius: 9, density: 'compact', font: 'Inter, sans-serif' });
  assert.equal(t['--ui-radius'], '9px');
  assert.equal(t['--ui-radius-sm'], '6px');
  assert.equal(t['--ui-space-4'], '6px');
  assert.equal(t['--ui-font'], 'Inter, sans-serif');
  assert.ok(!('--ui-font' in tokensFor({})));
});

test('save, load and reset round-trip through storage', () => {
  const st = memoryStorage();
  assert.deepEqual(load(st), DEFAULTS);
  save({ radius: 2, density: 'roomy', font: '' }, st);
  assert.deepEqual(JSON.parse(st.getItem(STORAGE_KEY)), { radius: 2, density: 'roomy', font: '' });
  assert.deepEqual(load(st), { radius: 2, density: 'roomy', font: '' });
  st.setItem(STORAGE_KEY, '{not json');
  assert.deepEqual(load(st), DEFAULTS);
  reset(st);
  assert.equal(st.getItem(STORAGE_KEY), null);
});

import { readFileSync } from 'node:fs';
import { normalizePresets, loadPresets, matchPreset, PRESETS_URL } from '../static/js/selfimprove/appearance.js';

test('bundled presets are valid and unique', () => {
  const data = JSON.parse(readFileSync(new URL('../static/js/selfimprove/themes/presets.json', import.meta.url)));
  const presets = normalizePresets(data);
  assert.equal(presets.length, data.presets.length);
  assert.equal(presets[0].id, 'default');
  assert.equal(new Set(presets.map(p => p.id)).size, presets.length);
});

test('normalizePresets drops bad ids, duplicates and unsafe fonts', () => {
  const out = normalizePresets({ presets: [
    { id: 'ok', label: 'OK', radius: 99, density: 'huge', font: 'Inter' },
    { id: 'ok', label: 'dup' },
    { id: '../x', label: 'bad id' },
    { id: 'css', font: 'x;} body{display:none' },
    null,
  ] });
  assert.deepEqual(out, [
    { id: 'ok', label: 'OK', radius: 16, density: 'normal', font: 'Inter' },
    { id: 'css', label: 'css', radius: 6, density: 'normal', font: '' },
  ]);
  assert.deepEqual(normalizePresets(null), []);
  assert.deepEqual(normalizePresets({ presets: 'no' }), []);
});

test('loadPresets survives a missing or broken file', async () => {
  const seen = [];
  const ok = await loadPresets(async (url) => { seen.push(url); return { ok: true, json: async () => ({ presets: [{ id: 'a' }] }) }; });
  assert.deepEqual(seen, [PRESETS_URL]);
  assert.equal(ok[0].id, 'a');
  assert.deepEqual(await loadPresets(async () => ({ ok: false })), []);
  assert.deepEqual(await loadPresets(async () => { throw new Error('offline'); }), []);
});

test('matchPreset finds the preset the settings equal', () => {
  const presets = normalizePresets({ presets: [{ id: 'a', radius: 0, density: 'compact' }, { id: 'b', radius: 12 }] });
  assert.equal(matchPreset({ radius: 0, density: 'compact', font: '' }, presets), 'a');
  assert.equal(matchPreset({ radius: 3 }, presets), '');
});
