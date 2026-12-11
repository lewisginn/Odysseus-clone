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
