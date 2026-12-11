"""Browser coverage for the fork's Self-Improve panel and first-run prompt.

The page is a minimal harness: static/ is served from disk via request
interception and every /api/ call is mocked, so no app server is needed.
Skips when node or the playwright package is not available.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_RESOLVE = r"""
function loadPlaywright() {
  for (const name of ['playwright', '@playwright/test']) {
    try { return require(name); } catch (_) {}
  }
  return null;
}
"""


def _playwright_available() -> bool:
    if shutil.which("node") is None:
        return False
    probe = _RESOLVE + "process.exit(loadPlaywright() ? 0 : 1);"
    try:
        return subprocess.run(["node", "-e", probe], cwd=ROOT, timeout=30).returncode == 0
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _playwright_available(),
                                reason="node with the playwright package is required")

HARNESS = """<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>
<form id="chat-form"></form><textarea id="message"></textarea>
<button id="user-bar-settings">settings</button>
<div id="tool-selfimprove-btn">Self-Improve</div>
<div id="chat-history">
  <div class="msg msg-ai" data-db-id="m1"><div class="msg-footer"><span class="msg-actions"></span></div></div>
  <div class="msg msg-user"><div class="msg-footer"><span class="msg-actions"></span></div></div>
</div>
<script type="module" src="/static/js/selfimprove/panel.js"></script>
<script type="module" src="/static/js/selfimprove/firstRun.js"></script>
<script type="module" src="/static/js/selfimprove/feedback.js"></script>
</body></html>"""


def _run(scenario_js: str) -> dict:
    script = _RESOLVE + r"""
const fs = require('fs'); const path = require('path');
const ROOT = process.argv[1];
const HARNESS = process.argv[2];
(async () => {
  const { chromium } = loadPlaywright();
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const calls = [];
  const state = { endpoints: { status: 200, body: [] }, instructions: null };
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.route('http://fork.test/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: HARNESS });
    if (url.pathname.startsWith('/static/')) {
      const file = path.join(ROOT, url.pathname);
      if (!fs.existsSync(file)) return route.fulfill({ status: 404, body: '' });
      return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(file) });
    }
    calls.push({ method: req.method(), path: url.pathname, body: req.postData() });
    if (url.pathname === '/api/model-endpoints') {
      return route.fulfill({ status: state.endpoints.status, contentType: 'application/json',
                             body: JSON.stringify(state.endpoints.body) });
    }
    if (url.pathname === '/api/selfimprove/feedback/ratings') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ratings: state.ratings || {} }) });
    }
    if (url.pathname === '/api/selfimprove/proposals' && req.method() === 'GET') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ proposals: state.proposals || [], kinds: ['skill','mcp','config','core'], research_running: !!state.researchRunning }) });
    }
    if (url.pathname === '/api/selfimprove/queue' && req.method() === 'GET') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.queue || { paused: false, items: [], history: [] }) });
    }
    if (url.pathname === '/api/selfimprove/integration') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.integration || { available: true, exists: false, commits: [] }) });
    }
    if (url.pathname === '/api/selfimprove/integration/diff') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ diff: 'diff --git a/x b/x\n+added', truncated: false }) });
    }
    if (url.pathname === '/api/selfimprove/integration/merge') {
      state.integration = { ...state.integration, commits: [] };
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ merged: 1, branch: 'main', restart_required: true }) });
    }
    if (url.pathname === '/api/tasks' && req.method() === 'GET') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ tasks: state.tasks || [] }) });
    }
    if (url.pathname === '/api/tasks' && req.method() === 'POST') {
      const b = JSON.parse(req.postData());
      state.tasks = [...(state.tasks || []), { id: 't' + (state.tasks || []).length, status: 'active', ...b }];
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.tasks.at(-1)) });
    }
    if (url.pathname === '/api/selfimprove/settings') {
      const bg = state.bg || { source: 'default', endpoint_url: '', model: '' };
      const jobs = {};
      for (const j of ['rewrite', 'evals', 'research', 'implement']) {
        const own = (state.jobs || {})[j];
        jobs[j] = own ? { label: j, ...own, source: 'job' } : { label: j, ...bg };
      }
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ bg_model: bg, jobs, health: state.health || null, research: state.research || { fetch_pages: false } }) });
    }
    if (url.pathname === '/api/selfimprove/settings/research' && req.method() === 'PUT') {
      state.research = JSON.parse(req.postData());
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ research: state.research }) });
    }
    if (url.pathname.startsWith('/api/selfimprove/settings/bg-model/jobs/') && req.method() === 'PUT') {
      const job = url.pathname.split('/').pop();
      const b = JSON.parse(req.postData());
      state.jobs = state.jobs || {};
      if (b.endpoint_url) state.jobs[job] = b; else delete state.jobs[job];
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ job, config: {} }) });
    }
    if (url.pathname === '/api/selfimprove/settings/bg-model/test') {
      const b = JSON.parse(req.postData() || '{}');
      if (state.bg && b.endpoint_url === state.bg.endpoint_url && b.model === state.bg.model) {
        state.health = { ok: true, seconds: 0.4, at: Math.floor(Date.now() / 1000), endpoint_url: b.endpoint_url, model: b.model };
        return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: true, reply: 'OK', seconds: 0.4 }) });
      }
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: false, error: 'connection refused', seconds: 0.1 }) });
    }
    if (url.pathname === '/api/selfimprove/settings/bg-model' && req.method() === 'PUT') {
      const b = JSON.parse(req.postData());
      state.bg = b.endpoint_url ? { ...b, source: 'settings' } : { source: 'default', endpoint_url: '', model: '' };
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ bg_model: state.bg }) });
    }
    if (url.pathname === '/api/selfimprove/evals/editor') {
      state.evals = state.evals || [
        { id: 'direct-factual', prompt: 'Capital of Australia?', checks: [{ type: 'contains', value: 'Canberra' }],
          rubric: '', source: 'bundled', enabled: true, overrides_bundled: false },
      ];
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ cases: state.evals, file: '/data/selfimprove/evals/editor.json' }) });
    }
    if (url.pathname.startsWith('/api/selfimprove/evals/editor/')) {
      const parts = url.pathname.split('/');
      const cid = decodeURIComponent(parts[5]);
      if (req.method() === 'PUT') {
        const b = JSON.parse(req.postData());
        state.evals = state.evals.filter(c => c.id !== cid).concat([{ id: cid, ...b, source: 'editor', enabled: true,
          overrides_bundled: cid === 'direct-factual' }]);
      } else if (req.method() === 'DELETE') {
        state.evals = state.evals.filter(c => !(c.id === cid && c.source === 'editor'));
      } else if (parts[6] === 'enabled') {
        const b = JSON.parse(req.postData());
        state.evals = state.evals.map(c => c.id === cid ? { ...c, enabled: b.enabled } : c);
      }
      return route.fulfill({ contentType: 'application/json', body: '{"ok": true}' });
    }
    if (url.pathname === '/api/selfimprove/activity/digest') {
      const since = Number(url.searchParams.get('since_id') || 0);
      const d = state.digest || { latest_id: 0, events: 0, counts: {}, attention: [] };
      const fresh = since < d.latest_id;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(
        fresh ? { ...d, since_id: since } : { since_id: since, latest_id: d.latest_id, events: 0, counts: {}, attention: [] }) });
    }
    if (url.pathname === '/api/selfimprove/activity') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ events: state.events || [] }) });
    }
    if (url.pathname === '/api/selfimprove/instructions' && req.method() === 'GET') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.instructions) });
    }
    return route.fulfill({ contentType: 'application/json', body: '{}' });
  });
  const result = {};
  try {
""" + scenario_js + r"""
  } catch (e) { result.exception = String(e); }
  result.calls = calls; result.errors = errors;
  console.log(JSON.stringify(result));
  await browser.close();
})();
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT), HARNESS], cwd=ROOT,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "exception" not in out, out
    assert out["errors"] == [], out["errors"]
    return out


def test_connect_prompt_shows_with_no_endpoints_and_can_be_silenced():
    out = _run(r"""
    await page.goto('http://fork.test/');
    await page.waitForSelector('#fork-connect-model-card', { timeout: 5000 });
    result.text = await page.textContent('#fork-connect-model-card');
    await page.click('#fork-connect-model-card [data-act="never"]');
    result.goneAfterNever = (await page.$('#fork-connect-model-card')) === null;
    await page.reload();
    await page.waitForTimeout(1800);
    result.shownAfterReload = (await page.$('#fork-connect-model-card')) !== null;
    """)
    assert "http://localhost:11434/v1" in out["text"]
    assert "does not pick one" in out["text"]
    assert out["goneAfterNever"] is True
    assert out["shownAfterReload"] is False


def test_connect_prompt_hidden_for_non_admin_and_when_endpoint_exists():
    out = _run(r"""
    state.endpoints = { status: 403, body: { detail: 'Admin only' } };
    await page.goto('http://fork.test/');
    await page.waitForTimeout(1800);
    result.nonAdmin = (await page.$('#fork-connect-model-card')) !== null;
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.reload();
    await page.waitForTimeout(1800);
    result.withEndpoint = (await page.$('#fork-connect-model-card')) !== null;
    """)
    assert out["nonAdmin"] is False
    assert out["withEndpoint"] is False


def test_open_setup_guide_submits_setup_command():
    out = _run(r"""
    await page.goto('http://fork.test/');
    await page.evaluate(() => {
      window.__submitted = null;
      document.getElementById('chat-form').addEventListener('submit', (e) => {
        e.preventDefault(); window.__submitted = document.getElementById('message').value;
      });
    });
    await page.waitForSelector('#fork-connect-model-card', { timeout: 5000 });
    await page.click('#fork-connect-model-card [data-act="setup"]');
    result.submitted = await page.evaluate(() => window.__submitted);
    """)
    assert out["submitted"] == "/setup"


def test_panel_lists_versions_and_promotes_passing_candidate():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.instructions = {
      track: { name: 'assistant', pinned: false, enabled: true, live_version_id: 'v1' },
      evals_running: [],
      versions: [
        { id: 'v2', number: 2, status: 'candidate', source: 'feedback', is_live: false,
          text: 'two', diff: '-one\n+two', rationale: 'be terser',
          eval: { passed: true, reasons: [], summary: { cases: 6, candidate_failed_checks: 0 } } },
        { id: 'v1', number: 1, status: 'live', source: 'manual', is_live: true,
          text: 'one', diff: '+one', rationale: '' },
      ],
    };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="instructions"]');
    await page.waitForSelector('#selfimprove-modal .si-version');
    result.textarea = await page.inputValue('#si-text');
    result.v2Buttons = await page.$$eval('[data-version="v2"] button[data-act]', b => b.map(x => x.dataset.act));
    await page.click('[data-version="v2"] button[data-act="diff"]');
    result.diffVisible = await page.isVisible('pre[data-diff="v2"]');
    await page.click('[data-version="v2"] button[data-act="promote"]');
    await page.waitForTimeout(300);
    await page.keyboard.press('Escape');
    result.closed = (await page.$('#selfimprove-modal')) === null;
    """)
    assert out["textarea"] == "one"
    assert out["v2Buttons"] == ["diff", "evaluate", "promote", "reject"]
    assert out["diffVisible"] is True
    promote = [c for c in out["calls"] if c["path"].endswith("/v2/promote")]
    assert promote and json.loads(promote[0]["body"]) == {"force": False}
    assert out["closed"] is True


INSTRUCTIONS_STATE = r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.instructions = {
      track: { name: 'assistant', pinned: false, enabled: true, live_version_id: null },
      evals_running: [], rewrite_running: false,
      feedback: { pending_up: 2, pending_down: 3 }, versions: [],
    };
"""


def test_thumbs_appear_only_on_assistant_messages_and_post_ratings():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.ratings = { m1: 1 };
    await page.goto('http://fork.test/');
    await page.waitForSelector('[data-db-id="m1"] .si-fb');
    result.count = await page.$$eval('.si-fb', b => b.length);
    result.userThumbs = await page.$$eval('.msg-user .si-fb', b => b.length);
    result.upPressed = await page.getAttribute('[data-db-id="m1"] .si-fb[data-rating="1"]', 'aria-pressed');
    // thumbs down asks for an optional note; Enter submits it
    await page.click('[data-db-id="m1"] .si-fb[data-rating="-1"]');
    await page.fill('.si-fb-note input', 'too long');
    await page.keyboard.press('Enter');
    await page.waitForTimeout(200);
    result.downPressed = await page.getAttribute('[data-db-id="m1"] .si-fb[data-rating="-1"]', 'aria-pressed');
    // clicking the active thumb clears the rating
    await page.click('[data-db-id="m1"] .si-fb[data-rating="-1"]');
    await page.waitForTimeout(200);
    // a message streamed in later gets buttons too
    await page.evaluate(() => {
      const d = document.createElement('div');
      d.className = 'msg msg-ai'; d.dataset.dbId = 'm2';
      d.innerHTML = '<div class="msg-footer"><span class="msg-actions"></span></div>';
      document.getElementById('chat-history').appendChild(d);
    });
    await page.waitForSelector('[data-db-id="m2"] .si-fb');
    """)
    assert out["count"] == 2
    assert out["userThumbs"] == 0
    assert out["upPressed"] == "true"
    assert out["downPressed"] == "true"
    posts = [json.loads(c["body"]) for c in out["calls"]
             if c["path"] == "/api/selfimprove/feedback" and c["method"] == "POST"]
    assert posts == [{"message_id": "m1", "rating": -1, "note": "too long"},
                     {"message_id": "m1", "rating": 0, "note": ""}]


def test_rewrite_button_and_activity_tab():
    out = _run(INSTRUCTIONS_STATE + r"""
    state.events = [
      { id: 2, kind: 'rewrite.promoted', summary: 'v2 passed evals and is now live', created_at: '2026-12-11T07:00:00' },
      { id: 1, kind: 'rewrite.rejected', summary: '<b>v1</b> failed evals', created_at: '2026-12-11T06:00:00' },
    ];
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="instructions"]');
    await page.waitForSelector('#si-feedback-counts');
    result.counts = await page.textContent('#si-feedback-counts');
    await page.click('button[data-act="rewrite"]');
    await page.waitForTimeout(200);
    await page.click('button[data-tab="activity"]');
    await page.waitForSelector('.si-event');
    result.events = await page.$$eval('.si-event', e => e.map(x => x.textContent.replace(/\s+/g, ' ').trim()));
    result.injected = await page.$$eval('.si-event b', b => b.length);
    """)
    assert "3 down, 2 up" in out["counts"]
    assert any(c["path"] == "/api/selfimprove/instructions/rewrite" and c["method"] == "POST"
               for c in out["calls"])
    assert "rewrite.promoted" in out["events"][0]
    assert out["injected"] == 0  # summaries are escaped


def test_proposals_create_and_approve():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.proposals = [{ id: 'p1', title: 'HDL lint skill', summary: 'why', plan: '1. write SKILL.md',
      files: ['resources/fork_skills/dev/hdl-lint/SKILL.md'], risks: '', kind: 'skill', effort: 'S',
      source: 'research', status: 'pending', sources: [] }];
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.waitForSelector('.si-proposal');
    result.defaultTab = await page.getAttribute('.memory-tab.active', 'data-tab');
    await page.click('[data-proposal="p1"] [data-act="p-toggle"]');
    await page.waitForSelector('[data-proposal="p1"] .si-proposal-detail', { state: 'visible', timeout: 3000 }).catch(() => {});
    result.planVisible = await page.isVisible('[data-proposal="p1"] .si-proposal-detail');
    await page.click('[data-proposal="p1"] [data-act="p-approve"]');
    await page.waitForTimeout(200);
    await page.click('[data-act="p-new"]');
    await page.fill('form.si-proposal-form [name="title"]', 'Waveform viewer MCP');
    await page.fill('form.si-proposal-form [name="plan"]', 'Wrap a VCD parser');
    await page.fill('form.si-proposal-form [name="files"]', 'mcp_servers/fork_vcd/server.py\nmcp_servers/fork_vcd/README.md');
    await page.selectOption('form.si-proposal-form [name="kind"]', 'mcp');
    await page.click('form.si-proposal-form [data-act="p-save"]');
    await page.waitForTimeout(200);
    """)
    assert out["defaultTab"] == "proposals"
    assert out["planVisible"] is True
    assert any(c["path"] == "/api/selfimprove/proposals/p1/approve" for c in out["calls"])
    created = [json.loads(c["body"]) for c in out["calls"]
               if c["path"] == "/api/selfimprove/proposals" and c["method"] == "POST"]
    assert created == [{"title": "Waveform viewer MCP", "summary": "", "plan": "Wrap a VCD parser",
                        "files": ["mcp_servers/fork_vcd/server.py", "mcp_servers/fork_vcd/README.md"],
                        "risks": "", "kind": "mcp", "effort": "M"}]


def test_queue_reorder_hold_and_pause():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    const item = (id, title) => ({ id, title, status: 'approved', held: false, kind: 'skill', effort: 'S',
                                   source: 'manual', files: [], sources: [], plan: '', summary: '' });
    state.queue = { paused: false, history: [], items: [item('a', 'A'), item('b', 'B'), item('c', 'C')] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="queue"]');
    await page.waitForSelector('.si-queue-item');
    result.order = await page.$$eval('.si-queue-item strong', s => s.map(x => x.textContent));
    await page.click('[data-proposal="c"] [data-act="q-up"]');
    await page.waitForTimeout(150);
    await page.click('[data-proposal="a"] [data-act="q-hold"]');
    await page.waitForTimeout(150);
    await page.click('[data-act="q-pause"]');
    await page.waitForTimeout(150);
    """)
    assert out["order"] == ["A", "B", "C"]
    body = lambda path: [json.loads(c["body"]) for c in out["calls"] if c["path"] == path]
    assert body("/api/selfimprove/queue/reorder") == [{"ids": ["a", "c", "b"]}]
    assert body("/api/selfimprove/queue/a/hold") == [{"held": True}]
    assert body("/api/selfimprove/queue/pause") == [{"paused": True}]


def test_research_now_sends_focus_and_shows_running():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.waitForSelector('[data-act="p-research"]');
    await page.fill('#si-research-focus', 'FPGA <tools>');
    state.researchRunning = true;
    await page.click('[data-act="p-research"]');
    await page.waitForSelector('[data-act="p-research"][disabled]', { timeout: 3000 });
    result.label = await page.textContent('[data-act="p-research"]');
    result.focusKept = await page.inputValue('#si-research-focus');
    """)
    posts = [json.loads(c["body"]) for c in out["calls"] if c["path"] == "/api/selfimprove/research/run"]
    assert posts == [{"focus": "FPGA <tools>"}]
    assert out["label"].strip() == "Researching…"
    assert out["focusKept"] == "FPGA <tools>"


def test_settings_tab_background_model():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-bg-form');
    result.before = await page.textContent('#si-bg-current');
    await page.fill('#si-bg-form [name="endpoint_url"]', 'http://pc2:11434/v1');
    await page.fill('#si-bg-form [name="model"]', 'qwen2.5:7b');
    await page.click('[data-act="bg-test"]');
    await page.waitForFunction(() => document.getElementById('si-status').textContent.startsWith('Failed'));
    result.testStatus = await page.textContent('#si-status');
    await page.click('[data-act="bg-save"]');
    await page.waitForSelector('[data-act="bg-clear"]');
    result.after = await page.textContent('#si-bg-current');
    result.savedStatus = await page.textContent('#si-status');   // survives the re-render
    """)
    assert "Not set" in out["before"]
    assert out["testStatus"] == "Failed: connection refused"
    assert "qwen2.5:7b" in out["after"] and "Set here" in out["after"]
    assert out["savedStatus"] == "Saved."
    puts = [json.loads(c["body"]) for c in out["calls"]
            if c["path"] == "/api/selfimprove/settings/bg-model" and c["method"] == "PUT"]
    assert puts == [{"endpoint_url": "http://pc2:11434/v1", "model": "qwen2.5:7b"}]


def test_settings_tab_schedules_automation():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.tasks = [{ id: 'x1', action: 'selfimprove_rewrite', schedule: 'daily', scheduled_time: '04:00', status: 'paused' }];
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('.si-automation');
    result.before = await page.$$eval('.si-automation-state', s => s.map(x => x.textContent));
    await page.click('[data-act="auto-add"][data-id="selfimprove_queue"]');
    await page.waitForFunction(() => document.querySelector('[data-action="selfimprove_queue"] .si-automation-state').textContent !== 'Not scheduled');
    result.after = await page.textContent('[data-action="selfimprove_queue"] .si-automation-state');
    result.status = await page.textContent('#si-status');
    await page.click('[data-act="auto-resume"][data-id="x1"]');
    await page.waitForTimeout(150);
    """)
    assert out["before"] == ["Not scheduled", "Not scheduled", "Not scheduled", "Scheduled daily at 04:00 (paused)"]
    assert out["after"] == "Scheduled cron 0 * * * *"
    assert "work through the approved queue" in out["status"]
    posts = [json.loads(c["body"]) for c in out["calls"] if c["path"] == "/api/tasks" and c["method"] == "POST"]
    assert posts == [{"name": "Self-Improve: run queue", "task_type": "action", "action": "selfimprove_queue",
                      "trigger_type": "schedule", "schedule": "cron", "cron_expression": "0 * * * *"}]
    assert any(c["path"] == "/api/tasks/x1/resume" and c["method"] == "POST" for c in out["calls"])


def test_enter_in_panel_forms_does_not_navigate():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.evaluate(() => { window.__marker = 42; });
    await page.click('#tool-selfimprove-btn');
    await page.click('[data-act="p-new"]');
    await page.waitForSelector('form.si-proposal-form [name="title"]');
    await page.focus('form.si-proposal-form [name="title"]');
    await page.keyboard.press('Enter');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-bg-form [name="model"]');
    await page.focus('#si-bg-form [name="model"]');
    await page.keyboard.press('Enter');
    await page.waitForTimeout(300);
    result.marker = await page.evaluate(() => window.__marker);
    """)
    assert out["marker"] == 42


def test_queue_tab_review_and_merge_integration():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    const head = 'c'.repeat(40);
    state.integration = { available: true, exists: true, current: 'main', branch: 'selfimprove/integration',
      head, can_merge: true, commits: [{ sha: head, subject: 'selfimprove: SV lint skill' }] };
    page.on('dialog', d => { result.dialog = d.message(); d.accept(); });
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="queue"]');
    await page.waitForSelector('.si-integration');
    await page.click('[data-act="ig-diff"]');
    await page.waitForSelector('.si-integration-diff');
    result.diff = await page.textContent('.si-integration-diff');
    await page.click('[data-act="ig-merge"]');
    await page.waitForFunction(() => !document.querySelector('.si-integration'));
    result.status = await page.textContent('#si-status');
    """)
    assert "+added" in out["diff"]
    assert "Restart Odysseus" in out["dialog"]
    merges = [json.loads(c["body"]) for c in out["calls"] if c["path"] == "/api/selfimprove/integration/merge"]
    assert merges == [{"head": "c" * 40}]
    assert out["status"] == "Merged 1 commit(s) into main. Restart Odysseus to load them."


def test_appearance_applies_and_persists():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-look-form');
    await page.fill('#si-look-form [name="radius"]', '0');
    result.label = await page.textContent('#si-look-radius-val');
    await page.selectOption('#si-look-form [name="density"]', 'roomy');
    await page.fill('#si-look-form [name="font"]', 'x; background:red');
    await page.click('[data-act="look-save"]');
    await page.waitForTimeout(150);
    result.status = await page.textContent('#si-status');
    const css = () => getComputedStyle(document.documentElement);
    result.radius = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ui-radius').trim());
    await page.reload();
    await page.waitForTimeout(500);
    result.afterReload = await page.evaluate(() => [
      getComputedStyle(document.documentElement).getPropertyValue('--ui-radius').trim(),
      getComputedStyle(document.documentElement).getPropertyValue('--ui-space-4').trim()]);
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-look-form');
    await page.click('[data-act="look-reset"]');
    await page.waitForTimeout(150);
    result.afterReset = await page.evaluate(() => document.documentElement.style.getPropertyValue('--ui-radius'));
    """)
    assert out["label"] == "0px"
    assert out["status"] == "Appearance saved; that font name was not accepted."
    assert out["radius"] == "0px"
    assert out["afterReload"] == ["0px", "12px"]
    assert out["afterReset"] == ""


def test_settings_tab_job_models_and_health():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.bg = { endpoint_url: 'http://pc2:11434/v1', model: 'small:7b', source: 'settings' };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-jobs');
    result.healthBefore = await page.textContent('#si-bg-health');
    await page.click('[data-act="bg-test"]');
    await page.waitForFunction(() => (document.getElementById('si-bg-health') || {}).textContent?.startsWith('Healthy'));
    result.healthAfter = await page.textContent('#si-bg-health');
    await page.click('.si-job[data-job="implement"] summary');
    await page.fill('.si-job[data-job="implement"] [name="endpoint_url"]', 'http://localhost:11434/v1');
    await page.fill('.si-job[data-job="implement"] [name="model"]', 'coder:14b');
    await page.click('.si-job[data-job="implement"] [data-act="job-save"]');
    await page.waitForSelector('.si-job[data-job="implement"] [data-act="job-clear"]');
    result.implement = await page.textContent('.si-job[data-job="implement"] summary');
    result.research = await page.textContent('.si-job[data-job="research"] summary');
    await page.click('.si-job[data-job="implement"] [data-act="job-clear"]');
    await page.waitForFunction(() => !document.querySelector('.si-job[data-job="implement"] [data-act="job-clear"]'));
    """)
    assert "Not tested" in out["healthBefore"]
    assert out["healthAfter"].startswith("Healthy: answered in 0.4s")
    assert "coder:14b" in out["implement"]
    assert "the background model" in out["research"] and "small:7b" in out["research"]
    puts = [(c["path"].rsplit("/", 1)[-1], json.loads(c["body"])) for c in out["calls"]
            if "/settings/bg-model/jobs/" in c["path"]]
    assert puts == [("implement", {"endpoint_url": "http://localhost:11434/v1", "model": "coder:14b"}),
                    ("implement", {"endpoint_url": "", "model": ""})]


def test_settings_research_page_reading_toggle():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('[data-act="research-fetch"]');
    result.before = await page.isChecked('[data-act="research-fetch"]');
    await page.click('text=Read the top result pages');
    await page.waitForFunction(() => document.getElementById('si-status').textContent.includes('read result pages'));
    result.after = await page.isChecked('[data-act="research-fetch"]');
    await page.click('[data-act="research-fetch"]');
    await page.waitForFunction(() => document.getElementById('si-status').textContent.includes('snippets only'));
    result.final = await page.isChecked('[data-act="research-fetch"]');
    """)
    assert out["before"] is False and out["after"] is True and out["final"] is False
    puts = [json.loads(c["body"]) for c in out["calls"] if c["path"] == "/api/selfimprove/settings/research"]
    assert puts == [{"fetch_pages": True}, {"fetch_pages": False}]


def test_appearance_presets_preview_and_apply():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="settings"]');
    await page.waitForSelector('#si-look-form [name="preset"]');
    result.initial = await page.inputValue('#si-look-form [name="preset"]');
    result.options = await page.$$eval('#si-look-form [name="preset"] option', os => os.map(o => o.value));
    await page.selectOption('#si-look-form [name="preset"]', 'sharp');
    await page.waitForFunction(() => document.getElementById('si-status').textContent.startsWith('Previewing'));
    result.form = await page.evaluate(() => {
      const f = document.getElementById('si-look-form');
      return [f.radius.value, f.density.value, f.font.value, document.getElementById('si-look-radius-val').textContent];
    });
    result.preview = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ui-radius').trim());
    result.saved = await page.evaluate(() => localStorage.getItem('odysseus-fork-ui-tokens'));
    await page.click('[data-act="look-save"]');
    await page.waitForFunction(() => document.getElementById('si-status').textContent === 'Appearance saved.');
    await page.waitForSelector('#si-look-form [name="preset"]');
    result.afterApply = await page.inputValue('#si-look-form [name="preset"]');
    """)
    assert out["initial"] == "default"
    assert out["options"] == ["", "default", "sharp", "soft", "dense"]
    assert out["form"][:2] == ["0", "compact"] and "monospace" in out["form"][2] and out["form"][3] == "0px"
    assert out["preview"] == "0px"
    assert out["saved"] is None            # previewing does not save
    assert out["afterApply"] == "sharp"


def test_evals_tab_add_validate_toggle_delete():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    await page.goto('http://fork.test/');
    await page.click('#tool-selfimprove-btn');
    await page.click('button[data-tab="evals"]');
    await page.waitForSelector('.si-eval-case[data-case="direct-factual"]');
    await page.click('[data-act="ev-new"]');
    await page.fill('#si-eval-form [name="case_id"]', 'verilog-answer');
    await page.fill('#si-eval-form [name="prompt"]', 'What does always_ff mean?');
    await page.fill('#si-eval-form [name="checks"]', 'contains: flip-flop\nmax_chars: lots');
    await page.click('[data-act="ev-save"]');
    await page.waitForFunction(() => document.getElementById('si-status').textContent.includes('whole number'));
    result.error = await page.textContent('#si-status');
    await page.fill('#si-eval-form [name="checks"]', 'contains: flip-flop\nmax_chars: 600');
    await page.click('[data-act="ev-save"]');
    await page.waitForSelector('.si-eval-case[data-case="verilog-answer"]');
    result.formGone = !(await page.$('#si-eval-form'));
    await page.click('.si-eval-case[data-case="direct-factual"] [data-act="ev-off"]');
    await page.waitForSelector('.si-eval-case[data-case="direct-factual"] [data-act="ev-on"]');
    page.once('dialog', d => d.accept());
    await page.click('.si-eval-case[data-case="verilog-answer"] [data-act="ev-delete"]');
    await page.waitForFunction(() => !document.querySelector('.si-eval-case[data-case="verilog-answer"]'));
    """)
    assert out["error"] == "line 2: max_chars needs a whole number"
    assert out["formGone"]
    calls = [(c["method"], c["path"], json.loads(c["body"]) if c["body"] else None) for c in out["calls"]
             if c["path"].startswith("/api/selfimprove/evals/editor/")]
    assert calls == [
        ("PUT", "/api/selfimprove/evals/editor/verilog-answer",
         {"prompt": "What does always_ff mean?", "checks": [{"type": "contains", "value": "flip-flop"},
                                                            {"type": "max_chars", "value": 600}], "rubric": ""}),
        ("POST", "/api/selfimprove/evals/editor/direct-factual/enabled", {"enabled": False}),
        ("DELETE", "/api/selfimprove/evals/editor/verilog-answer", None),
    ]


def test_while_you_were_away_digest():
    out = _run(r"""
    state.endpoints = { status: 200, body: [{ id: 'e1' }] };
    state.digest = { latest_id: 40, events: 7, ready_to_merge: 1,
      counts: { drafted: 2, merged: 1, failed: 1, promoted: 0, rewrite_candidates: 0 },
      attention: [{ id: 39, kind: 'queue.item_failed', summary: 'Failed (tests gate failed): Echo MCP' }] };
    await page.goto('http://fork.test/');
    await page.evaluate(() => localStorage.removeItem('odysseus-fork-seen-activity'));
    await page.click('#tool-selfimprove-btn');
    await page.waitForSelector('button[data-tab="proposals"].active, #si-status');
    await page.waitForTimeout(300);
    result.firstVisit = !!(await page.$('.si-digest'));
    result.baseline = await page.evaluate(() => localStorage.getItem('odysseus-fork-seen-activity'));
    await page.evaluate(() => localStorage.setItem('odysseus-fork-seen-activity', '30'));
    await page.click('button[data-tab="queue"]');
    await page.click('button[data-tab="proposals"]');
    await page.waitForSelector('.si-digest');
    result.text = await page.textContent('.si-digest');
    await page.click('[data-act="digest-seen"]');
    await page.waitForFunction(() => !document.querySelector('.si-digest'));
    result.seen = await page.evaluate(() => localStorage.getItem('odysseus-fork-seen-activity'));
    """)
    assert out["firstVisit"] is False and out["baseline"] == "40"
    assert "2 research proposals drafted · 1 item merged · 1 item failed · 1 commit ready to merge" in out["text"]
    assert "Failed (tests gate failed): Echo MCP" in out["text"]
    assert out["seen"] == "40"
