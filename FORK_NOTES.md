# Fork Notes

This fork of [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus) adds three things:

- self-rewriting instructions, gated by evals
- a background improvement mode
- an approval queue that runs approved items unattended

Nothing changes code, tools or capabilities without explicit approval.

Based on upstream `main` @ `9d0d3720`, harness version 0.20.19.

## Remotes

| Remote | URL | Use |
|---|---|---|
| `origin` | `github.com/lewisginn/Odysseus-clone` | This fork (public, AGPL-3.0-or-later) |
| `upstream` | `github.com/odysseus-dev/odysseus` | Pull fixes: `git fetch upstream && git merge upstream/main` |

The fork tracks upstream `main`. `dev` runs about 320 commits ahead and churns more.

The repo is public. `data/`, `.env`, `logs/` and `*.db` are gitignored, and they stay that way. Keep `LICENSE` and `ACKNOWLEDGMENTS.md` intact.

## Architecture (verified against `main`)

| Area | Where | Notes |
|---|---|---|
| Entry | `app.py` | FastAPI. Each feature is a `setup_*_routes(...)` call plus `app.include_router` (around lines 680–930). |
| Core | `core/` | Auth, middleware (CSP, `require_admin`, internal tool loopback), SQLAlchemy models in `core/database.py`. |
| Logic | `src/` | `llm_core.py` (provider calls), `agent_loop.py` (about 38k lines, the agent), `chat_handler.py` and `chat_processor.py` (context assembly), `task_scheduler.py`, `deep_research.py`. |
| Routes | `routes/` | One module per feature. Some features are packages (`routes/task/`, `routes/research/`). |
| Services | `services/` | `skills/` (agent runner, LLM-judge evaluation, audit workflow), `research/`, `search/`, `hwfit/` (Cookbook). |
| Frontend | `static/` | Plain ES modules with no framework and no bundler. `static/index.html` plus `static/js/*.js`. Newer features are written in `frontend/src/features/**` and deployed into `static/js/` through `frontend/modules.json` and `scripts/build_frontend.py`. |
| Theming | `static/css/00-tokens.css`, `static/js/theme.js`, `src/theme_palette.py` | CSS custom properties (`--bg --fg --panel --border --red`, `--hl-*`, semantic colors). Theme presets live in `THEMES` in `theme.js`. Custom themes are stored in localStorage (max 8). |
| Skills | `resources/skills/<category>/<name>/SKILL.md` | Categories: agent, communication, dev, general, media, research. Retrieval in `src/skill_index.py`. |
| Data | `data/` (`ODYSSEUS_DATA_DIR`) | `app.db` (SQLite), `presets.json`, `settings.json`, `memory.json`, `chroma/`. Every path is a constant in `src/constants.py`. Never hardcode one. |
| MCP | `mcp_servers/`, `src/mcp_manager.py`, `src/builtin_mcp.py` | Built-in servers: email, image_gen, memory, rag. External MCP tools (`mcp__*`) are admin-only. |
| Scheduler | `src/task_scheduler.py`, `core/database.py:ScheduledTask` | Task types are `llm`, `research` and `action`. Actions come from `BUILTIN_ACTIONS` in `src/builtin_actions.py`. |
| Idle detection | `src/interactive_gate.py` | `has_foreground_activity()`, `wait_for_interactive_quiet()`. Background tasks already yield to the user. |
| Research | `src/deep_research.py` (`DeepResearcher`), `services/research/` | Uses SearXNG (`SEARXNG_INSTANCE`). |
| Security | `THREAT_MODEL.md`, `src/prompt_security.py`, `src/tool_capabilities.py` | Untrusted content goes through `untrusted_context_message`. The post-external-context tool approval gate is on by default. |
| Tests | `tests/` (about 1,350 files) | Pytest. `conftest.py` auto-tags each test with `area_*` and `sub_*` markers. CSS manifest and computed-style snapshot tests guard stylesheet order. |
| Evals | `scripts/eval_*.py` | Existing model and tool-use eval scripts, which are candidates to reuse. |

## Extension points this fork uses

All new code lives in fork-owned modules: `src/selfimprove/`, `routes/selfimprove_routes.py`, `static/js/selfimprove/`, `static/css/selfimprove.css`. Upstream files are touched only at these hooks:

1. **Instruction versioning.** Hook `ChatHandler.validate_and_extract_preset` (`src/chat_handler.py:83`). It is the single place the preset system prompt is resolved, and it feeds both chat and agent mode (agent mode merges it into `_build_system_prompt`). A versioned store returns the live version's text for the preset. Presets stay in `data/presets.json`, untouched.
2. **New tables.** Add models in a fork-owned module and register them with the same `Base`. Follow upstream's `_migrate_*` pattern for any column added to upstream tables. Prefer adding none.
3. **Routes.** One `app.include_router(setup_selfimprove_routes(...))` line in `app.py`.
4. **Background mode and queue runner.** Register `selfimprove_research` and `selfimprove_queue_tick` in `BUILTIN_ACTIONS` and `BUILTIN_ACTION_INFO`, so they run as ordinary scheduled tasks. They are visible, pausable and logged, and they respect the interactive gate.
5. **Eval harness.** Reuse the LLM-judge helpers in `services/skills/evaluation.py` for rubric grading. Fixed prompt sets live in `resources/selfimprove/evals/`.
6. **UI.** Add a rail button (`#rail-...` in `static/index.html`) and a modal registered in `static/js/modalManager.js` (the `'tasks-modal'` entry is the template). Add the new stylesheet to both `static/index.html` and the `PRECACHE` list in `static/sw.js`, or the manifest test fails. Use existing tokens only.
7. **Proposals as skills or MCP.** Prefer new `resources/skills/...` entries or `mcp_servers/` additions over core edits.

## Local model runtime findings (milestone 1)

- **Hardcoded timeouts.** `LLMConfig.DEFAULT_TIMEOUT = 30` and `STREAM_TIMEOUT = 300` (`src/llm_core.py:182`). Only `LLM_CONNECT_TIMEOUT` and `ODYSSEUS_FIRST_TOKEN_TIMEOUT` read environment variables. A cold 14B load in Ollama can exceed the 30 s non-streaming budget. More literals: `deep_research.py` 180 s (×3), `task_scheduler.py` 120 s and 90 s. **Fix:** add `ODYSSEUS_LLM_TIMEOUT` and `ODYSSEUS_LLM_STREAM_TIMEOUT` and route those literals through constants.
- **Context length.**
  - Ollama's `/v1` endpoint never receives `num_ctx`, so the server-side `OLLAMA_CONTEXT_LENGTH` decides the window.
  - The native `/api` endpoint gets the model's full discovered window (`_build_ollama_payload`, `src/llm_core.py:834`). That can be 128k, which spills a 14B model out of 16 GB of VRAM.
  - **Fix:** set `OLLAMA_CONTEXT_LENGTH=16384` on the Windows Ollama service, and add an `ODYSSEUS_OLLAMA_NUM_CTX` cap in Odysseus.
- **Tool calling.** A manually added Ollama `/v1` endpoint defaults to text-based (fenced-block) tool calls (`website/setup.md`, #1567). Native tool calling needs a per-endpoint flag that has no UI (#5192).
- **Docker.** Host Ollama is reachable at `http://host.docker.internal:11434/v1`, with `OLLAMA_HOST=0.0.0.0:11434`.
- **Windows.** Upstream says Windows "is not actively tested" (`CONTRIBUTING.md`). `launch-windows.ps1` sets up the venv and binds to `127.0.0.1`. The shell tool needs Git for Windows' `bash.exe`. Run `git config core.longpaths true`.

### Done on `claude/m1-runtime`

| Variable | Default | Your setting |
|---|---|---|
| `ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT` | 0 (off) | `180`: floor on every local call's read timeout, which covers the scattered hardcoded literals |
| `ODYSSEUS_LLM_TIMEOUT` / `ODYSSEUS_LLM_STREAM_TIMEOUT` | 30 / 300 | Leave as is |
| `ODYSSEUS_OLLAMA_NUM_CTX` | 0 (off) | `16384`. Must match `OLLAMA_CONTEXT_LENGTH`. Caps native `num_ctx` and the prompt budget. |

Put these in `.env`; it loads before the constants are read. Bad values fail at startup. Tests: `tests/test_fork_runtime_config.py`.

## Safety constraints for the queue runner

- Each item runs in its own `git worktree` on branch `selfimprove/<item-id>`, never on the running checkout.
- Gate: the relevant `pytest -m area_*` slices for the touched files, a `py_compile` sweep, `node --check` on changed JS, and the eval harness. The full suite is too slow to run per item.
- On failure: leave the branch, log the failure, mark the item failed, continue the queue.
- Tool allowlist, and wall-clock and CPU limits per item. No `pip`/`npm` installs, no new outbound hosts, and no edits outside the plan's declared file list. Enforce that last rule by diffing the worktree against the plan before merging.
- Activity log: an append-only table plus a UI view.

## Defaults chosen

| Question | Default |
|---|---|
| Install | Native Python venv on Windows |
| Upstream branch | `main` |
| Memory | Separate from the local memory agent project |
| Background worker | Model and host configured separately from chat (`ODYSSEUS_BG_MODEL`, `ODYSSEUS_BG_ENDPOINT`). Hooks only, for the second machine. |
| Default model | To be decided: a 14B instruct model with native tool calling at Q4_K_M, chosen from `ollama list`. |
