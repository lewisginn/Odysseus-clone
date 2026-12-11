# Fork Roadmap

What's left after milestones 1–7, in the order I'd do it. Each item has the reason, the approach, and how we'll know it's done.

## 0. First run on the 4080 (needs Lewis's machine)

Nothing below matters until the pipeline has run against a real model. Checklist:

1. Pull `claude/selfimprove`, set `.env` and `OLLAMA_CONTEXT_LENGTH` (see the `FORK_NOTES.md` quick start), and launch. Run `scripts\fork_doctor.ps1` and clear its FAILs; it also shows whether the model fits entirely in VRAM.
2. **Connect a model.** Confirm the Connect a model card appears with no model and disappears once one is added.
3. **Cold load.** Stop Ollama, start it, and send a chat message. The first reply should arrive and not time out at 30 s. If it does time out, raise `ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT`.
4. **Instructions → New version.** Write a short layer and click Evaluate. Record:
   - wall time for the 6 cases (expect 1–4 min on a 14B model)
   - whether the judge returns parseable JSON every time. If it doesn't, the "judge returned no score" errors will show in the report.
5. **Proposals.** Run Research now with a focus such as "FPGA tooling". This needs SearXNG. Without it, research reports "search returned no results", which is correct but useless. Either:
   - run SearXNG (Odysseus ships a config), or
   - switch the search provider in Settings.
6. **Queue.** Approve one small skill proposal and click Run next. Read the gate report. A first failure is likely to be one of:
   - the model wrapping the file in prose instead of returning only the file (`strip_fences` handles fences, not chatter), or
   - frontmatter whose name doesn't match its folder.

**Done when:** one research-drafted skill has gone pending → approved → merged on the 4080, and `git merge selfimprove/integration` brings it into the running branch.

## 1. Harden the implementer for 14B models (done)

Built: `strip_fences` drops `<think>`, up to three lines of lead-in chatter (only when a fence or SKILL.md front matter follows, so a file that starts `ok = 1` keeps its line), the outer fence and trailing commentary; a failed precheck is retried once with the error. The implementer rewrites whole files, so it refuses files over 12k characters, sizes each reply's token budget to the file (3000 to 8000 tokens), and fails an item whose rewrite shrinks a file by more than half unless the plan says it removes code. Eval and judge replies are graded with `<think>` reasoning removed. Model JSON (rewrite drafts, research) is read with a tolerant scan, so prose with braces around the JSON no longer breaks it. Still open: table cases from real 14B replies once step 0 has produced some.


**Why.** Local models add chatter ("Here is the file:") around file contents. Every chatty reply fails the syntax gate, so the queue fails for format reasons rather than substance.

**Approach.**
- Strip a leading "Here is …:" line and trailing commentary after the last fence.
- On a syntax-gate failure, retry once with the error message included, capped at one retry so a bad item can't burn a night.
- Log the reply length and the stripped prefix so we can see what the model does.

**Test.** Table-driven `strip_fences` cases taken from real 14B outputs gathered in step 0.

## 2. Real isolation for the gates (Docker done)

Built: `ODYSSEUS_SELFIMPROVE_SANDBOX=docker` (`src/selfimprove/sandbox.py`). The tests and MCP gates run in a throwaway container: no network, no capabilities, read-only worktree, tmpfs `/tmp`, non-root, pids/CPU/memory caps, no host environment. Missing Docker or image fails the item rather than falling back. The image comes from `docker/selfimprove-sandbox/Dockerfile` via `scripts/selfimprove_build_sandbox.ps1`. Tested against real containers here (network blocked, writes to the worktree refused, host paths absent, a spinning process killed, an MCP server's socket call fails), using an offline image with bind-mounted Python since this environment can't pull images.

Also built: a `git-safety` tripwire (planted hooks or command-running git config are removed and fail the item), and safe flags on every runner git call. Also built: an `integrity` gate. Files must be unchanged after the gates run, which closes the hole where a test rewrote an approved file after the policy check (relevant in `none` mode).

Also built: gate timeouts kill the whole process tree, an item timeout kills the gate still running, and a crash mid-item has its git settings checked at the next start.

Still open:
- Build and run the real image on the 4080 box (`python:3.14.9-slim` base, same as upstream's image).
- Dropped: a separate `wsl` backend. Docker Desktop on Windows already runs on WSL2, so the Docker backend covers that machine; a second path would be one more thing to keep secure.

## 3. Behavioural evals for MCP and core items (done)

Built: the `mcp` gate (handshake, tool list, schema checks), per-proposal acceptance checks (a fenced `checks` block in the plan: prompt checks for skills, tool calls for MCP servers; see FORK_NOTES), and the `smoke` gate for core items (boot the worktree app, GET a few routes, fail on startup errors or 5xx; verified against the real app both on the host and inside the Docker sandbox). Deferred: a chat turn in the smoke run. It needs a scripted first-run admin, login, an endpoint pointing at a fake model inside the sandbox and a streamed chat, all tied to upstream API details that change often. That is a lot of moving parts for a gate only `core` items use, and 14B-class models rarely get core items through the other gates anyway. Revisit if core items start merging.


**Why.** Today, only skills get an eval gate. MCP servers and core changes are gated by existing tests, which may not exercise the new code at all.

**Approach.**
- **MCP:** start the server from the worktree over stdio, inside the sandbox from step 2. Check that it lists tools, that each tool's schema is valid JSON Schema, and that one call per tool returns within a time limit without raising. That's a protocol smoke test, not correctness, but it catches servers that don't start.
- **Core:** boot the worktree app on a free port (sandboxed, with its own data dir) and run a smoke script: `/health`, log in, one chat turn against the background model, `/api/selfimprove/queue`. Fail on any 5xx.
- A proposal can declare **acceptance checks** in its plan (a fenced `checks` block with eval-case JSON). The runner appends those to the eval cases for that item. You approve them along with the plan.

## 4. Deep research instead of search snippets (page reading done)

Built: Settings → Research → "Read the top result pages" (off by default). When on,
research fetches the top 2 results per query, at most 6 pages a run, through
upstream's `fetch_webpage_content` (GET only, public addresses only, size-capped,
cached), and gives up to 3000 characters of each to the model as untrusted context.
Only search-result URLs are fetched, and proposals may still cite only those URLs.
Every run logs `research.fetched` with the URLs.

Also built: a **Deep dive** button next to Research now, and a `selfimprove_deep_dive`
action offered in Settings → Automation as Sundays at 02:30. It hands the focus to
upstream's `DeepResearcher` (up to 6 rounds, 15 minutes) on the research job's model,
then drafts up to 3 proposals from its report. The report reaches the drafting model as
untrusted context, and proposals may cite only pages the researcher actually read.

## 5. Merge-to-running-branch button (done)

Built: the Queue tab's **Ready to merge** panel (`src/selfimprove/integration.py`). The original plan follows.


**Why.** You merge `selfimprove/integration` by hand today. That's on purpose, but a reviewed one-click merge would help.

**Approach.** The Queue tab gets a "Ready to merge" section: the commits on the integration branch not yet in HEAD, each with its diff. "Merge into <current branch>" runs `git merge --ff-only` in the running checkout, then tells you to restart. Refuse it if the working tree is dirty. Log it to Activity.

## 6. Second machine (8–12 GB card, 7–8B model) (done)

Built: Settings → Background model, `ODYSSEUS_BG_*`, a health line under it (last
Test of the saved model, its latency, marked stale when the setting changes), and
per-job models (`rewrite`, `evals`, `research`, `implement`) that fall back to the
background model. Setup steps for the second PC (`OLLAMA_HOST`, a LAN-only firewall
rule) are in `docs/fork/SECOND_MACHINE.md`.

Also built: each job shows how its last real call went (answered, or failed with the error). That is the job's outcome, not a model's health, because the background chain can fall back to another endpoint; the Test button remains the way to check one specific model.

## 7. Theming to match Lewis's example GUIs (token layer done)

Built: `static/css/selfimprove.css` holds every size, radius and font of the Self-Improve UI as `--ui-*` tokens. The JS only emits classes. Presets (Default, Sharp, Soft, Dense) are data in `static/js/selfimprove/themes/presets.json`; Settings → Appearance previews one on select and saves on Apply. A `config` proposal may add presets there. Still open: a preset per reference GUI once Lewis supplies them, colour overrides, and bringing upstream components onto the tokens.


**Why.** Lewis will supply reference GUIs. Upstream's theme system already centralises colours in `static/css/00-tokens.css` and presets in `static/js/theme.js`.

**Approach.**
- Add fork tokens for radii, spacing and font stacks next to the colour tokens (`--radius-sm/md/lg`, `--space-1..6`, `--font-ui/--font-mono`). Replace the hard-coded `6px` and `4px` in the Self-Improve UI with them.
- Ship each reference GUI as a theme preset in `static/js/selfimprove/themes/`, a path a `config` proposal may touch. That lets the app itself propose theme tweaks through the queue.
- Leave upstream's CSS manifest and snapshot tests alone: new tokens go in a fork stylesheet loaded after `00-tokens.css`.

## 8. Later and optional

- **Tauri wrapper** pointed at `http://127.0.0.1:<port>` for a desktop window and tray. Not needed while the browser works.
- **Native tool calling flag** for manually added Ollama endpoints (upstream #5192). Better contributed upstream than forked.
- **Proposal de-duplication by embedding** instead of title similarity, once there are hundreds of proposals.
- ~~**Eval case editor**~~ Done: the Evals tab adds, edits and deletes your cases and switches bundled ones off (`<data>/selfimprove/evals/editor.json`).
