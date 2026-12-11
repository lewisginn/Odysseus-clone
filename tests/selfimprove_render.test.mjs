import test from 'node:test';
import assert from 'node:assert/strict';
import {
  esc, evalBadge, versionActions, versionRow, shouldPromptConnect, nextRating, rateableIds, kindColor,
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
  assert.match(evalBadge({ passed: true, summary: { cases: 6 }, warnings: ['judge failed on 2 reply(ies)'] }), /si-warn.*judge failed on 2/);
  assert.match(evalBadge(null), /not evaluated/);
});

test('connect prompt only for admins with zero endpoints who did not opt out', () => {
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: [] }), true);
  assert.equal(shouldPromptConnect({ dismissed: true, status: 200, rows: [] }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 403, rows: null }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: [{ id: 'e' }] }), false);
  assert.equal(shouldPromptConnect({ dismissed: false, status: 200, rows: null }), false);
});

test('thumbs toggle: same thumb clears, other thumb switches', () => {
  assert.equal(nextRating(0, 1), 1);
  assert.equal(nextRating(1, 1), 0);
  assert.equal(nextRating(1, -1), -1);
  assert.equal(nextRating(-1, -1), 0);
});

test('rateable ids dedupe and skip messages without a database id', () => {
  const nodes = [{ dataset: { dbId: 'a' } }, { dataset: {} }, { dataset: { dbId: 'a' } }, { dataset: { dbId: 'b' } }, null];
  assert.deepEqual(rateableIds(nodes), ['a', 'b']);
});

test('activity colours follow the outcome', () => {
  assert.equal(kindColor('rewrite.promoted'), 'var(--green)');
  assert.equal(kindColor('queue.item.failed'), 'var(--red)');
  assert.equal(kindColor('queue.item_failed'), 'var(--red)');
  assert.equal(kindColor('queue.item_done'), 'var(--green)');
  assert.equal(kindColor('research.search_failed'), 'var(--red)');
  assert.equal(kindColor('queue.gate.syntax', 'syntax: FAILED'), 'var(--red)');
  assert.equal(kindColor('queue.gate.syntax', 'syntax: passed'), 'var(--fg)');
  assert.equal(kindColor('rewrite.candidate'), 'var(--fg)');
  assert.equal(kindColor(undefined), 'var(--fg)');
});

import { proposalActions, proposalCard, proposalForm, filesFromText, queueRow, moveId } from '../static/js/selfimprove/render.js';

const prop = { id: 'p1', title: 'Lint <skill>', summary: 's', plan: 'step', files: ['a/b.md'],
               kind: 'skill', effort: 'S', source: 'research', status: 'pending',
               sources: [{ url: 'https://example.org/x', title: 'Doc' }, { url: 'javascript:alert(1)', title: 'bad' }] };

test('proposal actions follow the lifecycle', () => {
  assert.deepEqual(proposalActions({ status: 'pending' }), ['approve', 'edit', 'reject']);
  assert.deepEqual(proposalActions({ status: 'running' }), []);
  assert.deepEqual(proposalActions({ status: 'done' }), []);
  assert.deepEqual(proposalActions({ status: 'failed' }), ['retry', 'delete']);
});

test('proposal card escapes text and only links http(s) sources', () => {
  const html = proposalCard(prop, true);
  assert.ok(html.includes('Lint &lt;skill&gt;'));
  assert.ok(html.includes('href="https://example.org/x"'));
  assert.ok(!html.includes('href="javascript:'));
});

test('editing an approved proposal warns it needs re-approval', () => {
  assert.match(proposalForm({ ...prop, status: 'approved' }), /must be approved again/);
  assert.doesNotMatch(proposalForm(prop), /must be approved again/);
});

test('files parse from lines or commas', () => {
  assert.deepEqual(filesFromText('a.md\n b.py ,c.js\n\n'), ['a.md', 'b.py', 'c.js']);
});

test('queue move swaps neighbours and ignores edges', () => {
  assert.deepEqual(moveId(['a', 'b', 'c'], 'b', -1), ['b', 'a', 'c']);
  assert.deepEqual(moveId(['a', 'b', 'c'], 'c', 1), ['a', 'b', 'c']);
  assert.deepEqual(moveId(['a'], 'z', 1), ['a']);
});

test('running queue rows cannot be moved or held', () => {
  const html = queueRow({ ...prop, status: 'running' }, 0, 2);
  assert.ok(html.includes('running') && !html.includes('q-up') && !html.includes('q-hold'));
});

import { gateList } from '../static/js/selfimprove/render.js';

test('gateList renders each gate and escapes details', () => {
  assert.equal(gateList(null), '');
  assert.equal(gateList({ gates: [] }), '');
  const html = gateList({ ok: false, seconds: 3.2, gates: [
    { name: 'policy', ok: true, detail: 'ok' },
    { name: 'syntax', ok: false, detail: ['x.py: <bad>'] },
    { name: 'tests', ok: false, detail: { targets: ['a', 'b'], output: 'E   assert <1>' } },
  ] });
  assert.match(html, /data-gate="policy"[\s\S]*✓/);
  assert.match(html, /data-gate="syntax"[\s\S]*✗/);
  assert.ok(html.includes('&lt;bad&gt;') && !html.includes('<bad>'));
  assert.ok(html.includes('2 test file(s)') && html.includes('assert &lt;1&gt;'));
  assert.ok(html.includes('3.2s'));
});

test('proposalCard shows merge commit or failure reason', () => {
  const base = { id: 'p', title: 't', status: 'done', kind: 'skill', effort: 'S', source: 'manual', files: [] };
  assert.match(proposalCard({ ...base, result: { ok: true, commit: 'abcdef1234567' } }, false), /Merged as <code>abcdef1234<\/code>/);
  assert.match(proposalCard({ ...base, status: 'failed', result: { ok: false, reason: 'tests gate failed' } }, false), /Failed: tests gate failed/);
});

import { AUTOMATIONS, automationRow, automationTaskBody, scheduleText } from '../static/js/selfimprove/render.js';

test('automation presets build valid task bodies', () => {
  assert.deepEqual(AUTOMATIONS.map(a => a.action),
    ['selfimprove_research', 'selfimprove_deep_dive', 'selfimprove_queue', 'selfimprove_rewrite']);
  const weekly = automationTaskBody(AUTOMATIONS[1]);
  assert.equal(weekly.schedule, 'weekly');
  assert.equal(weekly.scheduled_day, 6);
  for (const a of AUTOMATIONS) {
    const b = automationTaskBody(a);
    assert.equal(b.task_type, 'action');
    assert.match(b.name, /^Self-Improve: /);
    assert.equal(b.trigger_type, 'schedule');
    assert.ok(b.schedule === 'cron' ? b.cron_expression : b.scheduled_time);
  }
});

test('automation rows reflect task state', () => {
  assert.equal(scheduleText(null), 'Not scheduled');
  assert.equal(scheduleText({ schedule: 'daily', scheduled_time: '03:00', status: 'active' }), 'Scheduled daily at 03:00');
  assert.equal(scheduleText({ schedule: 'weekly', scheduled_day: 6, scheduled_time: '02:30', status: 'active' }), 'Scheduled Sundays at 02:30');
  assert.equal(scheduleText({ schedule: 'cron', cron_expression: '0 * * * *', status: 'paused' }), 'Scheduled cron 0 * * * * (paused)');
  const a = AUTOMATIONS[0];
  assert.match(automationRow(a, null), /data-act="auto-add" data-id="selfimprove_research"/);
  const row = automationRow(a, { id: 't<1>', schedule: 'daily', scheduled_time: '03:00', status: 'paused' });
  assert.match(row, /data-act="auto-resume" data-id="t&lt;1&gt;"/);
  assert.match(row, /data-act="auto-remove"/);
});

import { integrationPanel } from '../static/js/selfimprove/render.js';

test('integrationPanel shows reviewable commits and gates the merge button', () => {
  assert.equal(integrationPanel(null), '');
  assert.equal(integrationPanel({ available: true, exists: true, commits: [] }), '');
  const st = { available: true, exists: true, current: 'main', branch: 'selfimprove/integration', head: 'f'.repeat(40),
               can_merge: true, commits: [{ sha: 'abcdef0123456789', subject: 'selfimprove: <lint>' }] };
  const html = integrationPanel(st);
  assert.match(html, /Ready to merge into main/);
  assert.ok(html.includes('selfimprove: &lt;lint&gt;'));
  assert.match(html, new RegExp(`data-act="ig-merge" data-id="${'f'.repeat(40)}" >Merge`));
  const blocked = integrationPanel({ ...st, can_merge: false, reason: 'uncommitted changes' });
  assert.match(blocked, /data-act="ig-merge"[^>]*disabled/);
  assert.match(blocked, /uncommitted changes/);
  assert.match(integrationPanel(st, { diff: '+<x>', truncated: true }), /\+&lt;x&gt;\n… \(truncated\)/);
  // Merge takes the head the open diff showed; if the queue moved on, it is blocked.
  const reviewed = integrationPanel(st, { diff: 'd', head: 'f'.repeat(40) });
  assert.match(reviewed, new RegExp(`data-act="ig-merge" data-id="${'f'.repeat(40)}" >Merge`));
  const moved = integrationPanel(st, { diff: 'd', head: 'e'.repeat(40) });
  assert.match(moved, /data-act="ig-merge" data-id="e{40}" disabled/);
  assert.match(moved, /merged more since you opened this diff/);
});

import { healthText, jobRow, lastCallText } from '../static/js/selfimprove/render.js';

test('healthText reports the last background model test', () => {
  assert.match(healthText(null).text, /Not tested/);
  const now = 1_000_000;
  assert.deepEqual(healthText({ ok: true, seconds: 1.2, at: now - 30 }, now),
    { cls: 'si-ok', text: 'Healthy: answered in 1.2s, 30s ago.' });
  const bad = healthText({ ok: false, error: 'refused', at: now - 7200 }, now);
  assert.equal(bad.cls, 'si-bad');
  assert.match(bad.text, /Unreachable 2 h ago: refused/);
  assert.match(healthText({ ok: true, stale: true, at: now - 600 }, now).text, /different model/);
});

test('jobRow shows what a job runs on and escapes model names', () => {
  const own = jobRow('implement', { label: 'Queue implementer', source: 'job', endpoint_url: 'http://h/v1', model: '<b>' });
  assert.match(own, /data-job="implement" open/);
  assert.match(own, /&lt;b&gt;/);
  assert.match(own, /data-act="job-clear"/);
  const inherited = jobRow('research', { label: 'Research', source: 'settings', endpoint_url: 'http://h/v1', model: 'small' });
  assert.ok(!inherited.includes('job-clear') && !inherited.includes(' open'));
  assert.match(inherited, /the background model/);
  assert.match(jobRow('evals', { source: 'default', endpoint_url: '', model: '' }), /normal background chain/);
});

import { sandboxLine } from '../static/js/selfimprove/render.js';

test('sandboxLine says where gates run', () => {
  assert.equal(sandboxLine(null), '');
  assert.match(sandboxLine({ backend: 'none', ready: true }), /si-warn.*not in a sandbox/);
  assert.match(sandboxLine({ backend: 'docker', ready: true, image: 'img:<1>' }), /sandboxed in Docker.*img:&lt;1&gt;/);
  const bad = sandboxLine({ backend: 'docker', ready: false, problem: 'image <x> is not built' });
  assert.match(bad, /si-bad/);
  assert.match(bad, /image &lt;x&gt; is not built/);
  assert.match(sandboxLine({ backend: 'invalid', ready: false, problem: 'bad value' }), /Sandbox not ready: bad value/);
});

import { parseChecks, formatChecks, evalCaseRow, evalCaseForm } from '../static/js/selfimprove/render.js';

test('checks round-trip through the one-per-line format', () => {
  const checks = [{ type: 'contains', value: 'Canberra' }, { type: 'max_chars', value: 400 },
    { type: 'not_regex', value: '^\\s*(sure|great):' }];
  assert.deepEqual(parseChecks(formatChecks(checks)), { checks, errors: [] });
});

test('parseChecks reports bad lines by number', () => {
  const { checks, errors } = parseChecks('contains: ok\n\nmagic: x\nmax_chars: lots\nregex: (\ncontains:');
  assert.deepEqual(checks, [{ type: 'contains', value: 'ok' }]);
  assert.deepEqual(errors, ['line 3: unknown check "magic"', 'line 4: max_chars needs a whole number',
    'line 5: bad regex', 'line 6: contains needs a value']);
});

test('evalCaseRow offers the right actions per source', () => {
  const bundled = evalCaseRow({ id: 'a', prompt: '<p>', source: 'bundled', enabled: true, checks: [] });
  assert.match(bundled, /ev-off/);
  assert.ok(!bundled.includes('ev-delete'));
  assert.match(bundled, /&lt;p&gt;/);
  assert.match(evalCaseRow({ id: 'a', prompt: 'p', source: 'bundled', enabled: false }), /ev-on.*Switch on/s);
  const mine = evalCaseRow({ id: 'm', prompt: 'p', source: 'editor', overrides_bundled: true, enabled: true });
  assert.match(mine, /Revert/);
  assert.ok(!mine.includes('ev-off'));
  assert.match(evalCaseForm({ id: 'a', prompt: 'p', source: 'bundled' }), /readonly.*overrides the bundled/s);
  assert.ok(!evalCaseForm().includes('readonly'));
});

import { digestBanner } from '../static/js/selfimprove/render.js';

test('digestBanner summarises what happened while away', () => {
  assert.equal(digestBanner(null), '');
  assert.equal(digestBanner({ since_id: 0, events: 9, counts: { merged: 2 } }), '');    // first visit
  assert.equal(digestBanner({ since_id: 5, events: 0, counts: {} }), '');
  assert.equal(digestBanner({ since_id: 5, events: 3, counts: {}, attention: [] }), ''); // only noise
  const html = digestBanner({ since_id: 5, latest_id: 42, events: 12, ready_to_merge: 1,
    counts: { drafted: 3, merged: 1, failed: 1, promoted: 0, rewrite_candidates: 1 },
    attention: [{ summary: 'Failed (<tests> gate failed): X' }] });
  assert.match(html, /3 research proposals drafted · 1 item merged · 1 item failed · 1 rewrite candidate to review · 1 commit ready to merge/);
  assert.match(html, /data-act="digest-seen" data-id="42"/);
  assert.match(html, /&lt;tests&gt;/);
});

test('lastCallText and jobRow report how a job last went', () => {
  const now = 1_000_000;
  assert.match(lastCallText(null).text, /No calls yet/);
  assert.deepEqual(lastCallText({ ok: true, at: now - 120 }, now), { cls: 'si-ok', text: 'Last call 2 min ago: answered.' });
  const bad = lastCallText({ ok: false, error: 'connection refused', at: now - 30 }, now);
  assert.equal(bad.cls, 'si-bad');
  assert.match(bad.text, /30s ago failed: connection refused/);
  const row = jobRow('research', { label: 'Research', source: 'settings', endpoint_url: 'h', model: 'm',
    last_call: { ok: false, error: '<x>', at: 1 } });
  assert.match(row, /<details[^>]* open/);
  assert.match(row, /last call failed/);
  assert.match(row, /&lt;x&gt;/);
  assert.doesNotMatch(jobRow('evals', { source: 'default', last_call: { ok: true, at: 1 } }), /<details[^>]* open/);
});

test('tone maps colour tokens to theme classes', async () => {
  const { tone } = await import('../static/js/selfimprove/render.js');
  assert.equal(tone('var(--green)'), 'si-ok');
  assert.equal(tone('var(--red)'), 'si-bad');
  assert.equal(tone('var(--warn)'), 'si-warn');
  assert.equal(tone('var(--fg)'), '');
  assert.equal(tone(undefined), '');
});

test('fork UI modules emit classes, not inline styles (theme tokens reach everything)', async () => {
  const { readdirSync, readFileSync } = await import('node:fs');
  const dir = new URL('../static/js/selfimprove/', import.meta.url);
  const files = [...readdirSync(dir).filter(f => f.endsWith('.js')).map(f => new URL(f, dir)),
                 ...readdirSync(new URL('tabs/', dir)).map(f => new URL(`tabs/${f}`, dir))];
  const offenders = [];
  for (const f of files) {
    readFileSync(f, 'utf8').split('\n').forEach((line, i) => {
      // Only show/hide state may be inline; everything visual lives in selfimprove.css.
      if (/\.style\.(?:color|cssText|background|margin|padding|gap|font)/.test(line)) offenders.push(`${f.pathname.split('/').slice(-2).join('/')}:${i + 1}`);
      for (const m of line.matchAll(/style="([^"]*)"/g)) {
        if (!/^display:\$\{[^}]*\}$/.test(m[1])) offenders.push(`${f.pathname.split('/').slice(-2).join('/')}:${i + 1}`);
      }
    });
  }
  assert.deepEqual(offenders, []);
});
