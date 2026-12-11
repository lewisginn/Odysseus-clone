import test from 'node:test';
import assert from 'node:assert/strict';
import {
  esc, evalBadge, versionActions, versionRow, shouldPromptConnect,
} from '../static/js/selfimprove/render.js';

const base = { id: 'a1', number: 2, source: 'manual', status: 'candidate', diff: '+x', rationale: '' };

test('esc neutralises HTML in user and model text', () => {
  assert.equal(esc('<img src=x onerror="a">&\''), '&lt;img src=x onerror=&quot;a&quot;&gt;&amp;&#39;');
  assert.equal(esc(null), '');
});

test('promote is offered only after a passing eval', () => {
  assert.deepEqual(versionActions({ ...base, eval: { passed: true } }), ['diff', 'evaluate', 'promote', 'reject']);
  assert.ok(!versionActions({ ...base, eval: { passed: false } }).includes('promote'));
});

test('only manual candidates may skip evals', () => {
  assert.ok(versionActions(base).includes('force'));
  for (const source of ['feedback', 'background']) {
    const acts = versionActions({ ...base, source });
    assert.ok(!acts.includes('force') && !acts.includes('promote'), source);
  }
});

test('running eval hides the evaluate button; retired offers rollback; live offers only diff', () => {
  assert.ok(!versionActions(base, true).includes('evaluate'));
  assert.deepEqual(versionActions({ ...base, status: 'retired' }), ['diff', 'rollback']);
  assert.deepEqual(versionActions({ ...base, status: 'live', is_live: true }), ['diff']);
  assert.deepEqual(versionActions({ ...base, status: 'rejected' }), ['diff']);
});

test('version row escapes rationale and diff', () => {
  const html = versionRow({ ...base, rationale: '<script>x</script>', diff: '<b>' }, false, true);
  assert.ok(!html.includes('<script>x'));
  assert.ok(html.includes('&lt;script&gt;x'));
  assert.ok(html.includes('display:block'));
});

test('eval badge shows failure reasons', () => {
  assert.match(evalBadge({ passed: false, reasons: ['regressed cases: c1'] }), /eval failed.*regressed cases: c1/);
  assert.match(evalBadge({ passed: true, summary: { cases: 6, candidate_failed_checks: 0 } }), /6 cases/);
  assert.match(evalBadge(null), /not evaluated/);
});

test('connect prompt only for admins with zero endpoints who did not opt out', () => {
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: [] }), true);
  assert.equal(shouldPromptConnect({ dismissed: true, status: 200, rows: [] }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 403, rows: null }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: [{ id: 'e' }] }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: null }), false);
});
