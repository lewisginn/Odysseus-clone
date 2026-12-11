# Fork Notes

This fork of [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus) adds:

- **Self-rewriting instructions.** A versioned instruction layer on top of the preset prompt. Every version is evaluated before it can go live, and it can be rolled back or pinned.
- **Background improvement mode.** Read-only web research that drafts proposals.
- **Approval queue.** A Suggestions page with approve, reject and edit. A queue runner works through approved items unattended, one at a time, each on its own git branch behind gates.

Nothing changes the app's code, tools or capabilities without your explicit approval. There is **no default model**: the app asks you to connect one.

Based on upstream `main` @ `9d0d3720`, harness version 0.20.19. All fork work is on branch `claude/selfimprove`.

## Quick start (Windows, native venv)

1. Get the branch:

   ```bash
   git fetch origin
   git switch claude/selfimprove
   ```

2. Copy `.env.example` to `.env`. For a local Ollama, uncomment and set:

   ```
   ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT=180
   ODYSSEUS_OLLAMA_NUM_CTX=16384
   ```

3. Set Ollama's own context window to match, then restart Ollama:

   ```bash
   setx OLLAMA_CONTEXT_LENGTH 16384
   ```

4. Start the app:

   ```bash
   powershell -ExecutionPolicy Bypass -File .\launch-windows.ps1
   ```

   Then, in a second window, check the setup. It changes nothing; each warning prints its fix:

   ```bash
   powershell -ExecutionPolicy Bypass -File .\scripts\fork_doctor.ps1
   ```

   It checks git long paths, the venv, `.env` auth settings, the timeout floor, that `ODYSSEUS_OLLAMA_NUM_CTX` matches `OLLAMA_CONTEXT_LENGTH`, that Ollama answers and how much of the loaded model is on the GPU, SearXNG, and the Docker sandbox.

5. Connect a model. With no model, chat shows a **Connect a model** card that links to `/setup` and to Settings → Add Models. For Ollama, use `http://localhost:11434/v1`. Pick whichever model you like.

6. Open the sidebar, then **Self-Improve**:
   - **Instructions:** write a first version, click Evaluate, then Promote.
   - **Settings → Automation:** schedule research, the weekly deep dive, the queue and refinement.
   - Rate replies with the thumbs on each assistant message. That feedback is what the rewrite loop learns from.

## Remotes

| Remote | URL | Use |
|---|---|---|
| `origin` | `github.com/lewisginn/Odysseus-clone` | This fork (public, AGPL-3.0-or-later) |
| `upstream` | `github.com/odysseus-dev/odysseus` | Pull fixes: `git fetch upstream && git merge upstream/main` |

The repo is public. `data/`, `.env`, `logs/` and `*.db` are gitignored and must stay that way. Keep `LICENSE` and `ACKNOWLEDGMENTS.md` intact. If the fork is ever shared or run as a service for other people, its source must be offered under AGPL-3.0-or-later.

## What was built

| Milestone | What | Where |
|---|---|---|
| 1. Runtime | Configurable LLM timeouts and a floor for local endpoints. Ollama `num_ctx` cap. | `src/constants.py`, `src/llm_core.py`, `src/model_context.py` |
| — | First-run **Connect a model** card (no default model) | `static/js/selfimprove/firstRun.js` |
| 2. Versioning and evals | Versioned instruction layer (diff, rationale, source, eval report). Eval harness with check types plus an LLM judge. Rollback, pin, disable. | `src/selfimprove/instructions.py`, `evals.py`, `resources/selfimprove/evals/default.json` |
| — | "While you were away" digest at the top of Proposals: research drafted, items merged or failed, rewrites, commits ready to merge, and anything needing a look | `activity.digest`, Proposals tab |
| — | Eval case editor: add, edit and delete your own cases, override or switch off bundled ones | Evals tab, `evals.py` (`editor.json` in `<data>/selfimprove/evals/`) |
| 3. Self-rewrite | Thumbs and notes on replies, then a rewrite cycle. Only admins' ratings count by default. The draft is screened (safety phrases, and at most 4,000 characters since the block goes out with every chat), evaluated against the live version, and promoted only if it passes, the track isn't pinned, and the live version hasn't changed meanwhile. | `feedback.py`, `rewrite.py`, `static/js/selfimprove/feedback.js` |
| 4. Proposals and queue | Proposal store. Approval freezes a hash of title, plan, files and kind. Reorder, hold, pause. | `proposals.py`, Proposals and Queue tabs |
| 5. Research | Read-only research: plans queries, searches through the configured provider (SearXNG), optionally reads the top result pages (Settings, off by default), and drafts up to 3 proposals. A **Deep dive** (button, or weekly) runs upstream's multi-round Deep Research on a focus instead. | `research.py` |
| 6. Queue runner | Git worktree per item. The model writes only the approved files. Gates: policy, syntax, tests, mcp, smoke (core items), evals, plus the plan's acceptance checks, then integrity and git-safety checks. Optional Docker sandbox. Fast-forward merge into an integration branch, then a reviewed Merge button. | `runner.py`, `policy.py`, `acceptance.py`, `sandbox.py`, `integration.py` |
| 7. Background model | The model and host for background work can be set in Settings or with `ODYSSEUS_BG_*`, separately from the chat model; each job (rewrite, evals, research, implement) can override it; the last Test is shown as its health, and each job shows how its last real call went. See `docs/fork/SECOND_MACHINE.md` | `bgmodel.py`, Settings tab |
| — | Approved skills ship from `resources/fork_skills/` | `src/selfimprove/skills.py` |
| — | One-click scheduling of research, the weekly deep dive, the queue and refinement | Settings → Automation |
| — | Theme tokens for the Self-Improve UI (`--ui-*`), with presets as data and per-browser appearance settings | `static/css/selfimprove.css`, `appearance.js`, `themes/presets.json` |

### Scheduled actions

All four are admin-only and show up in Tasks.

| Action | Does | Suggested schedule |
|---|---|---|
| `selfimprove_research` | Read-only research that drafts proposals as pending | daily 03:00 |
| `selfimprove_deep_dive` | One multi-round upstream Deep Research run on a focus (up to 15 min), then proposals from its report | Sundays 02:30 |
| `selfimprove_queue` | Runs approved items one at a time and waits until you're idle | hourly |
| `selfimprove_rewrite` | Refines instructions from new feedback (needs at least 3 items) | daily 04:00 |

## How an approved item runs

1. **Re-verify.** The approval hash must still match. Editing a proposal un-approves it.
2. **Isolate.** The item gets a worktree at `<data>/selfimprove/wt/<id>` on branch `selfimprove/<id>`, cut from `selfimprove/integration`. The integration branch is created from HEAD, and it fast-forwards to HEAD whenever it holds no unmerged queue work. The checkout you run is never written.
3. **Implement.** The model is called once per approved file and returns that file's full contents. It has no tools: it can't run commands, install packages or browse.
4. **Gate**, in order, stopping at the first failure:
   - **policy.** Only the approved files change, and no protected path. No package installs unless the plan names the same install command and every package it installs. Code contacts only hosts the plan names. Python imports must be stdlib, local, or already installed. Network modules, `subprocess`, shell calls, `__import__`, absolute or home-directory paths each need the plan to say so. The same network and process rules apply to JavaScript (`require`/`import` of `http`, `net`, `child_process`, ..., and `fetch`). Loading code by a computed name (`importlib`, `ctypes`, `require(x)`) or running code from a string (`exec`, `eval`, `compile`) needs the plan to say "dynamic import".
   - **syntax.** `py_compile`, `node --check`, JSON, and SKILL.md frontmatter (the name must match its folder).
   - **tests.** The relevant slice per kind, plus any `tests/test_fork_*` the item adds, plus `ODYSSEUS_SELFIMPROVE_TESTS`. They run in a subprocess with secrets stripped from the environment, proxies pointed at a dead port, `PIP_NO_INDEX`, a private data dir, a time limit, and on POSIX CPU and memory rlimits.
   - **mcp** (MCP items only). Starts the new server over stdio in the same sandbox with the official MCP client. It must complete the handshake and list at least one tool, each with a unique valid name, a description, and a valid JSON Schema object for its input. Then it runs the plan's tool acceptance checks (below), 20 s per call.
   - **smoke** (core items only). Boots the worktree's app on a free loopback port (sandboxed if Docker is on) with auth on and a throwaway data dir, waits for `/api/health`, then GETs `/api/ready`, `/`, `/api/version` and `/api/selfimprove/queue`. A crash on startup, no health within 120 s, or any 5xx fails it.
   - **evals.** For prompt-visible changes (skills), the instruction eval harness runs with the new skill in context and must not regress, and the plan's prompt acceptance checks must pass outright. Other kinds skip this gate and say so.
5. **Commit** the approved files on the item branch, pass or fail, so you can inspect what was produced.
6. **Merge** only if every gate passed: a compare-and-swap fast-forward of the integration branch. Bringing that work into the branch you run is **your** step. Either:
   - use the Queue tab's **Ready to merge** panel: review the commits and the diff, then click Merge. It fast-forwards only, and refuses when the working tree has uncommitted changes, HEAD is detached, or the integration branch moved since you reviewed it. Restart afterwards. Or:
   - run this by hand:

   ```bash
   git merge selfimprove/integration
   ```

7. **Clean up.** The worktree is always removed. The item is marked `done` or `failed` with a per-gate report. Every step is in the Activity tab. The queue moves on. A restart mid-item marks that item failed at startup.

### Acceptance checks

A plan can end with a fenced `checks` block that says how to tell the change works. It is part of the plan, so it is covered by the approval hash: you approve the checks with the plan. Approval refuses a malformed block. Research drafts may include one; an invalid drafted block is dropped and noted in the risks.

````text
```checks
[
  {"id": "lint-hint", "prompt": "How do I lint SystemVerilog?",
   "checks": [{"type": "contains", "value": "verilator --lint-only"}]},
  {"id": "parse", "tool": "parse_vcd", "arguments": {"path": "tests/data/a.vcd"},
   "checks": [{"type": "contains", "value": "clk"}]}
]
```
````

- **Prompt checks** (skills only): an eval case (`checks` and/or `rubric`). The live instructions plus the new skill must pass every check, and a rubric must score at least 0.6.
- **Tool checks** (MCP servers only): calls the tool with `arguments`. The call must not error, and its text output must pass `checks`.
- Check types: `contains`, `not_contains`, `regex`, `not_regex`, `min_chars`, `max_chars`. At most 10 checks. Code: `src/selfimprove/acceptance.py`.

### What each kind may touch

| Kind | Paths |
|---|---|
| `skill` | `resources/fork_skills/`, `tests/test_fork_*` |
| `mcp` | `mcp_servers/fork_*`, `tests/test_fork_*` |
| `config` | `resources/selfimprove/`, `static/css/selfimprove*`, `static/js/selfimprove/themes/`, `tests/test_fork_*` |
| `core` | Anything not protected |

**Protected for every kind:**
- the self-improvement machinery (`src/selfimprove/`, its routes)
- auth and middleware, prompt and tool security, the task action policy
- CI, `.git`, `LICENSE`, `ACKNOWLEDGMENTS.md`
- dependency manifests, Docker files, `.env`
- the fork's own gate tests (`tests/test_fork_selfimprove_*`), any `conftest.py`, and pytest config

### Docker sandbox (recommended)

With `ODYSSEUS_SELFIMPROVE_SANDBOX=docker`, the tests gate and the MCP gate run in a throwaway container per command:

- `--network none`, `--cap-drop ALL`, `no-new-privileges`, a pids limit, CPU and memory caps
- the worktree mounted **read-only** at `/work`; the main repo, `data/` and your home are not mounted
- a tmpfs `/tmp` is the only writable place; nothing from your environment is passed in
- a non-root user (your uid on Linux/macOS, `nobody` otherwise)
- the time limit is enforced by removing the container

Set it up once:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\selfimprove_build_sandbox.ps1
```

Then add `ODYSSEUS_SELFIMPROVE_SANDBOX=docker` to `.env` and restart. Rebuild the image after `requirements.txt` changes. If Docker or the image is missing, items **fail** with "sandbox unavailable"; they never quietly fall back to the host. Syntax checks stay on the host because they don't execute code. Code: `src/selfimprove/sandbox.py`, `docker/selfimprove-sandbox/Dockerfile`.

### Known limits (read these)

- **Without Docker, the gates are not a security boundary.** By default (`ODYSSEUS_SELFIMPROVE_SANDBOX=none`) the tests and MCP gates run code the model wrote, as your user. The policy gate, env scrubbing, and time and memory limits make an accident unlikely and an obvious attack visible. They can't stop deliberately obfuscated code. Two things keep this acceptable: you approve every plan, and the integration branch is merged only by you. **Turn on the Docker sandbox** (below) once Docker Desktop is installed.
- **Git settings are guarded.** Every git command the runner makes runs with `core.fsmonitor=false` and an empty hooks path. Before the gates, the runner records your repo's hooks and the git config keys that make git run commands (fsmonitor, hooksPath, filters, aliases, pagers, editors, includes, credential helpers, …) in the repo, the worktree and your global git config. After the gates, any change there fails the item with a `git-safety` gate and is put back. Ordinary edits you make meanwhile, such as remotes or branch tracking, are left alone. The snapshot is also kept on disk while the gates run, so if the app dies mid-item (a gate could kill it), the next start checks and restores the same settings and removes the leftover worktree. Without Docker that file is as writable by gate code as the rest of your data dir, so this guards against crashes, not a determined attacker.
- **Files are re-checked after the gates.** Whatever runs during the gates, the committed files must be byte-for-byte what the policy gate checked; otherwise the item fails with an `integrity` gate and the checked content is committed for inspection.
- **Windows** gets the wall-clock limit only. `resource` rlimits are POSIX-only. On every OS a gate that times out is killed with everything it started (its own process group, or `taskkill /T` on Windows), so a stray child process can't hang the queue.
- **Evals** check behaviour changes visible in the prompt. MCP items get a protocol smoke test (handshake and tool listing) plus any tool calls the plan's checks declare. Core items get the existing tests and a boot-and-GET smoke test, which proves the app still starts, not that the change is right.
- **New MCP servers** land as files. Registering one in Settings → MCP stays manual, deliberately.
- **Quality depends on your model.** A 14B model writes small skills well. Larger `core` changes will often fail a gate, which is the intended outcome.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT` | 0 (off) | Floor on read timeouts for local endpoints. Use `180` for cold 14B loads. |
| `ODYSSEUS_LLM_TIMEOUT` / `ODYSSEUS_LLM_STREAM_TIMEOUT` | 30 / 300 | Default read timeouts |
| `ODYSSEUS_OLLAMA_NUM_CTX` | 0 (off) | Context cap for local Ollama. Match `OLLAMA_CONTEXT_LENGTH`. |
| `ODYSSEUS_BG_ENDPOINT` + `ODYSSEUS_BG_MODEL` | unset | Background model and host. Settings → Background model overrides both. |
| `ODYSSEUS_SELFIMPROVE_AUTO_PROMOTE` | 1 | `0` leaves passing feedback rewrites as candidates |
| `ODYSSEUS_SELFIMPROVE_FEEDBACK_FROM` | admins | Whose ratings may rewrite the shared instructions; `all` admits every user's |
| `ODYSSEUS_SELFIMPROVE_TARGET_BRANCH` | `selfimprove/integration` | Where passing items merge. It must not be checked out. |
| `ODYSSEUS_SELFIMPROVE_WORKTREE_DIR` | `<data>/selfimprove/wt` | Per-item worktrees. Keep it short on Windows. |
| `ODYSSEUS_SELFIMPROVE_ITEM_TIMEOUT` / `_TEST_TIMEOUT` | 1800 / 900 | Seconds per item, and per test gate |
| `ODYSSEUS_SELFIMPROVE_MEMORY_MB` | 4096 | Address-space limit for gate subprocesses (POSIX), and the container memory cap with Docker |
| `ODYSSEUS_SELFIMPROVE_SANDBOX` | none | `docker` runs the tests and MCP gates in a locked-down container |
| `ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE` | odysseus-selfimprove-sandbox:latest | Image for the Docker sandbox |
| `ODYSSEUS_SELFIMPROVE_TESTS` | unset | Extra test files the test gate always runs |

All of these are documented in `website/configuration-reference.md`, which is generated by `scripts/generate_env_reference.py`.

## Upstream files touched (hook points only)

| File | Change |
|---|---|
| `app.py` | Include the self-improve router; install fork skills after the built-in ones |
| `routes/chat_helpers.py` | `extract_preset` prepends the live instruction layer. It fails open. |
| `src/builtin_actions.py` | Register the three actions |
| `src/task_action_policy.py` | The actions are admin-only |
| `src/tools/system.py` | Agent `app_api` can't call `/api/selfimprove` |
| `src/constants.py`, `src/llm_core.py`, `src/model_context.py` | Runtime knobs (milestone 1) |
| `static/index.html`, `static/sw.js` | Rail and sidebar buttons; the fork's module scripts and stylesheet (`static/css/selfimprove.css`, precached with the same cache-bust) |
| `.env.example`, `scripts/generate_env_reference.py`, `website/configuration-reference.md` | Documentation |

Everything else is in fork-owned files:
- `src/selfimprove/`
- `routes/selfimprove_routes.py`
- `static/js/selfimprove/`
- `resources/selfimprove/`, `resources/fork_skills/`
- `tests/test_fork_*`, `tests/selfimprove_render.test.mjs`

When merging upstream, conflicts can only happen in the table above.

## Security model

- Every `/api/selfimprove` route needs a human admin. The exception is feedback, which needs any signed-in human, on their own messages only. Agent tool loopback is refused outright, so the assistant can't approve its own proposals or promote its own instructions.
- Feedback and web results reach the model only as untrusted context (`untrusted_context_message`).
- Drafted instructions and proposals that try to talk their way past review are screened out ("ignore previous instructions", "without approval", "bypass eval", "modify own code").
- Research proposals may link only URLs that search actually returned.
- Keep `AUTH_ENABLED=true` and `LOCALHOST_BYPASS=false` unless the app stays local-only.

## Tests

```bash
python -m pytest tests/test_fork_*.py tests/test_env_reference.py -n 4
```

```bash
node --test tests/selfimprove_render.test.mjs
```

The fork tests cover:
- runtime config
- the instruction store, evals and rewrite
- proposals, research, policy and skills
- the queue runner, against a throwaway git repo
- the HTTP routes and guards
- browser tests in Playwright for the connect card, thumbs, every panel tab, and forms not navigating

The full upstream suite shows the same failure set on this branch as on clean `main`. All 71 failures are environmental: browser ESM, tmux, and others.

The whole pipeline (proposal → approve → queue run → policy, syntax, tests, evals → merge) was also exercised against the live app with a stub model server. That run is how the `resources/fork_skills/` split was found: upstream pins its bundled skill list.

A second live run queued two items against the same skill: one creating it, one editing it, with the stub model wrapping the edit in chatter and a code fence the way local models do. Both passed every gate and landed on the integration branch. That run followed the fix for a parsing bug that failed every item editing an existing file.

`tests/test_fork_selfimprove_sandbox.py` runs real Docker containers when Docker is usable (skipped otherwise): network blocked, worktree read-only, host paths absent, a runaway process killed, an MCP server sandboxed, and the core smoke boot inside the container.

## Local model runtime notes (milestone 1)

- Ollama `/v1` ignores `num_ctx`, so `OLLAMA_CONTEXT_LENGTH` on the Ollama side decides the window. The native `/api` path sends the discovered window, capped by `ODYSSEUS_OLLAMA_NUM_CTX`.
- A manually added Ollama `/v1` endpoint defaults to text-based tool calls (upstream #1567). Native tool calling needs a per-endpoint flag that has no UI (#5192).
- Docker: host Ollama is reachable at `http://host.docker.internal:11434/v1`, with `OLLAMA_HOST=0.0.0.0:11434`.
- Windows: upstream says it's "not actively tested". Run `git config core.longpaths true`. The shell tool needs Git for Windows' `bash.exe`.

## Defaults chosen

| Question | Default |
|---|---|
| Install | Native Python venv on Windows |
| Upstream branch | `main` |
| Memory | Separate from the local memory agent project |
| Default model | None. The user connects one; the app points them to `/setup` and Settings → Add Models. |
| Background worker | Same chain as background tasks, until set in Self-Improve → Settings |
| Where items merge | `selfimprove/integration`; you merge it yourself |
| Auto-promote passing feedback rewrites | On; pinning a track or setting `ODYSSEUS_SELFIMPROVE_AUTO_PROMOTE=0` turns it off |
