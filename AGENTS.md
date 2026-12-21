# AGENTS.md — codex-cli-mcp-slim

This file gives AI coding agents (Claude Code, Codex, Cursor, and other tools
that speak MCP) the project-specific context required to work on this
repository. Claude Code reads it via `CLAUDE.md`, which is a one-line
`@AGENTS.md` import shim.

## What this project is

A **thin bridge** that exposes the Codex CLI (`codex exec`) to MCP clients
(Claude Code, Cursor MCP, and other MCP-speaking tools), standing in for the
deprecated `codex mcp-server` command, whose removal is merged upstream
(openai/codex#42993) and lands in the release after 0.153.x.

- **Input**: two MCP tools, `codex` and `codex-reply` — the names the deprecated
  server exposed, so existing client configuration keeps its server and tool
  names. Parameters the old server named differently (`cwd`, `threadId`) are
  refused with a message naming the new name; nothing is silently ignored. Which
  parameters the tools offer is chosen by whoever starts the server (see "A small
  tool surface" below).
- **Output**: an argv-list subprocess invocation of `codex exec` (or
  `codex exec resume <THREAD_ID>` for `codex-reply`) with `--json` and the prompt
  on stdin. The binary path is configurable via `$CODEX_CMD`.

`codex` is an agentic coding assistant: given a working directory it
autonomously reads files, runs commands inside its sandbox and performs the
requested task. History management, caching and streaming are **deliberately
not provided**; `codex` keeps its own session rollouts, and `codex-reply` is the
only continuation this server offers.

## Architectural decisions (load-bearing principles)

This project starts from "**don't blindly route your prompts and code through
someone else's wrapper**." Recent supply-chain incidents (`xz-utils` backdoor,
`postmark-mcp` typosquat, npm `chalk`/`debug` compromise) inform every design
choice; **default toward auditability**.

- **Auditable**: the core implementation is a single file
  (`src/codex_cli_mcp_slim/server.py`) that anyone can read end-to-end in one
  sitting. If a feature would meaningfully grow this size, prefer **dropping or
  omitting** the feature over splitting the file.
- **Minimum dependencies**: `[project].dependencies` in `pyproject.toml` is
  **`mcp` only**, bounded to `>=2.0.0,<3`. Adding a direct dependency expands
  supply-chain surface; always check whether the standard library can do the job
  first. The upper bound is load-bearing: MCP Python SDK 2.0.0 changed the
  low-level `Server` API, and the next major will too. Raise it only in the same
  change that migrates to the next major API. `jsonschema` is a required
  dependency of `mcp` itself, which is why the argument checking in `server.py`
  is hand-written: declaring `jsonschema` directly would install nothing new, but
  it would spend the "direct dependencies are `mcp` only" rule on a job the
  standard library can do.
- **A small tool surface, written for the calling model**: an MCP client sends the
  tool definitions to its model with every request, and the model uses whatever it
  is offered. So the definitions say what a parameter means to the caller
  ("Directory Codex works in"), not which flag it becomes, and by default the tools
  offer only what a caller decides call by call (`_DEFAULT_PARAMS`: `cd`,
  `add_dir`, `model`, `reasoning_effort`, `timeout_seconds`, plus the required
  ones). The parameters that decide what `codex` may do and how it runs (`config`,
  `sandbox`, `profile`, `ephemeral`, `skip_git_repo_check`, `extra_args`, `env`)
  belong to whoever starts the server: on its command line, or offered per call
  through `$CODEX_CLI_MCP_SLIM_PARAMETERS` (`_enabled_params`). `env` and
  `extra_args` can undo every other setting, `sandbox` reaches
  `danger-full-access`, and so does `config`: it sets any configuration key,
  `sandbox_mode` included, and `mcp_servers.<name>.command` names a program codex
  starts outside its sandbox even when the server fixes `--sandbox read-only`
  (observed on codex 0.167.0). Keep a new parameter out of `_DEFAULT_PARAMS` unless
  a caller decides it per call and it cannot widen what codex may do, and keep each
  description to what the caller needs; the README holds the flag mapping.
- **Parameters named after flags**: each parameter is named after the `codex exec`
  flag it sets (`cd` → `-C/--cd`, `model` → `-m`, `config` → `-c`,
  `sandbox` → `--sandbox`, `add_dir` → `--add-dir`, `profile` → `-p`,
  `ephemeral` → `--ephemeral`, `skip_git_repo_check` → `--skip-git-repo-check`,
  `thread_id` → `resume <THREAD_ID>`), so the logged argv reads straight from the
  call. Do **not** rename one to something friendlier: clients and their hooks are
  written against these names. The old server's `cwd` is not carried over for that
  reason. `reasoning_effort` is the one parameter without a flag of its own: it is
  `-c model_reasoning_effort=<value>`, the one configuration key a caller decides
  per call, given a parameter so that `config` can stay with the operator.
  `_validate_args` lets through only a lowercase word, because codex parses the
  value as TOML, and `_build_argv` puts it after `config` and the server-level
  flags, so it wins (codex applies repeated `-c` in order).
- **Prompt over stdin**: `_build_argv` ends every argv with `--json -` and
  `_run_codex` writes the prompt down the child's stdin pipe. The prompt therefore
  never appears in `ps` output and is not bounded by the argv size limit. Do not
  move it back into argv.
- **`--json` is not optional**: the thread id, the failure of a turn and the token
  usage exist only in the event stream. `_parse_events` folds that stream into the
  few facts the server reports, and `_run_failed` reads the turn's own verdict
  from it. Skipping unknown lines is deliberate: a future codex release adding
  event types must not turn every call into an error.
- **Server-level flags**: everything on the server's own command line is placed
  right after `codex exec` on every call (`SERVER_ARGS`). It exists because
  `codex` reads the model, the reasoning effort and the working directory from
  `config.toml` or flags, and a client that wants several fixed configurations
  (one entry per reasoning effort, say) would otherwise need one `$CODEX_HOME` per
  entry. It is also where the operator puts what the tools no longer offer by
  default. `antigravity-cli-mcp-slim` has the same, placed after agy's per-call
  flags instead, because agy keeps the last value of a repeated flag.
- **Forward-compatible**: unknown / rare flags go on the server's command line, or
  flow through `extra_args: string[]` verbatim when the operator offers it. The
  server should not need to be re-released every time the upstream CLI grows a new
  flag.
- **Transparent**: every subprocess invocation logs its full argv to stderr
  (`logger.info("exec %s ...")`). The prompt is logged by length only.
- **No shell**: always use `asyncio.create_subprocess_exec` with an argv list.
  `shell=True` and string-concatenated commands are forbidden.
- **Configurable binary**: keep `$CODEX_CMD` working so users can swap or wrap the
  `codex` binary.

## Build / test / lint

`uv` is the local development driver (with `.venv/`); Docker is not used. CI
(`.github/workflows/ci.yml`) installs the same `optional-dependencies` groups
via `pip`.

```bash
uv sync --extra test --extra dev
.venv/bin/pytest tests/ -v
.venv/bin/ruff check .
.venv/bin/ruff format .
```

**Required before commit**: `pytest`, `ruff check` and `ruff format --check`
all green. A type checker
(`mypy` / `pyright`) is intentionally not configured at this size — if you want
to add one, first verify it does not conflict with the "minimum dependencies"
principle.

## Release flow

Pushing a `v*` tag runs `.github/workflows/publish.yml`, which uploads to PyPI
via Trusted Publishing and then creates the GitHub release. Both are driven by
the tag; neither is done by hand.

- The single source of truth for the version is `pyproject.toml`'s
  `[project].version`. Bump it in the same commit as the change.
- `src/codex_cli_mcp_slim/__init__.py` exposes `__version__` via
  `importlib.metadata`, so it follows `pyproject.toml` automatically.
- `CHANGELOG.md` follows Keep a Changelog: add a `## [X.Y.Z]` entry per release,
  plus the matching `[X.Y.Z]: .../compare/vA.B.C...vX.Y.Z` link at the bottom.
- Once the bump and its CHANGELOG entry are on `main`:
  `git tag vX.Y.Z && git push origin vX.Y.Z`. The workflow picks it up.

### `CHANGELOG.md` is the release body, not only documentation

Both jobs run `.github/scripts/changelog-section.sh`, which prints the section headed
exactly `## [X.Y.Z]` — the tag with its leading `v` stripped — and exits non-zero when
that section is missing or empty. `github-release` turns its output into the release
body (plus a `**Full Changelog**` line pointing at the previous tag); `publish` runs it
purely as a gate, before it uploads anything.

One script rather than two transcriptions of the same rule is the point. PyPI refuses a
second upload of a version it already holds, so a gate that merely resembled the builder
could pass while the builder later failed — and that failure is the unrecoverable one:
the version would be live on PyPI with no way to release it short of a version bump.

## Common gotchas

### Unknown parameters are refused, not ignored

`_validate_args` rejects any key the tool does not offer (`_offered_params`), and
says why: the parameter is not enabled (naming `$CODEX_CLI_MCP_SLIM_PARAMETERS`),
the server's command line fixes it (naming the flag), or the tool does not take it
at all, with the new name for the ones the deprecated server used (`cwd` → `cd`,
`threadId` / `conversationId` → `thread_id`). A silently dropped `cwd` would run
the call in the server's own directory, a dropped `threadId` would start a new
thread, and a dropped `sandbox` would run under another mode, all without a word.
The template this project was copied from ignores unknown keys; the difference is
deliberate. The listing and the check both read `_offered_params`, so what a tool
lists is exactly what it accepts.

### The low-level `Server` advertises the schema and never applies it

`inputSchema` is documentation to the SDK. `_validate_args` walks the properties
by hand, and the `except Exception` in `on_call_tool` turns a handler exception
into a `CallToolResult(isError=True)` rather than a JSON-RPC error, which clients
treat as a transport failure. Do not thin either out on the grounds that the
schema already says so. Checking only that the required keys are present is
specifically not enough: every value reaches argv, `bool("false")` is `True`,
and a string where a list belongs iterates character by character.

The `except Exception` is deliberately not `except BaseException`:
`CancelledError` has to keep propagating so peer cancellation still reaches
`_run_codex`'s process-group kill.

### The exit code is not the whole verdict on a codex run

`codex exec` exits 0 after a turn that failed inside the model API (observed
with a reasoning effort the model does not support). `_run_failed` therefore
reads `turn.failed` and `error` events on top of the exit code, and `is_error`
follows it. codex reports one such failure twice, as an `error` event and again
inside `turn.failed`; `_parse_events` dedupes them.

### `resume` is a subcommand, and it takes fewer flags

`codex exec resume <THREAD_ID>` has to sit before the per-call flags, and it
does not accept `-C`, `--sandbox`, `--add-dir` or `-p`. `_build_argv` places it
right after the server-level flags, and the unknown-key check refuses those four
parameters on `codex-reply` by name (they are absent from its `_TOOL_PARAMS`),
where codex's own error would only name the flag. Server-level flags stay in front of
`resume` on purpose: codex parses them as `exec` options there, so a server
pinned to a working directory keeps it for replies. A resumed turn takes its
working directory and sandbox from the current configuration, not from the
original session (`thread_resume_params_from_config` in `codex-rs/exec`).

### Keep `--json -` as the last two tokens

`-` tells codex to read the prompt from stdin. If anything in `extra_args` ends
with an option that takes a value, that option would capture whatever follows
it, so the server appends `--json -` after `extra_args`, not before. The
regression test is in `tests/test_basic.py`.

### Single-value flags may not repeat

`codex` exits 2 on a second `-C`, `-m`, `--sandbox`, `-p`, `--ephemeral` or
`--skip-git-repo-check` ("cannot be used multiple times"), whatever mix of
spellings carries them. `-c` and `--add-dir` repeat (for `-c` the last one
wins). When the server-level flags already carry one of the single-use flags
(`_SINGLE_USE_FLAGS`, `_params_set_by`), neither tool offers the matching
parameter, and a call that passes it is refused with the flag as the server's
command line spells it: whoever started the server fixed that value. Earlier
releases listed such a parameter, dropped it from argv and reported the drop in
the result; a parameter that is listed but never takes effect costs the caller
tokens and a wrong belief, so it is not offered at all. `codex-reply` follows the
same rule although codex would accept a repeat after `resume`: the server-level
flags sit before `resume` and codex parses them as `exec` options, so the fixed
value is the one the operator chose for every call. `_params_set_by` reads the
token after each option in `_VALUE_FLAGS` as that option's value and stops at
`--`, so the `-m` in `-c -m` is not taken for the model flag. `main` parses the
server's command line once (`_set_server_args`), and the listing and the check
both read that result (`_SERVER_SET`). `extra_args` is never inspected, so a
repeat through it still gets codex's own error. Regression tests are in
`tests/test_offered_parameters.py`.

### `readOnlyHint` is opt-in, and covers every tool when on

`$CODEX_CLI_MCP_SLIM_READ_ONLY_HINT` (`_read_only_hint_enabled`) makes `on_list_tools`
add `annotations.readOnlyHint = true` to **both** tools. It is a variable and not a
server flag because everything on the server's command line goes to `codex exec`
verbatim (see "Server-level flags"); a flag of this server's own would be an exception
to that on top of `--help` and `--version`, and the environment variables are where
`$CODEX_CLI_MCP_SLIM_TIMEOUT` and `$CODEX_CLI_MCP_SLIM_LOG_LEVEL` already sit.
`$CODEX_CLI_MCP_SLIM_PARAMETERS` is a variable for the same reason.

It is off by default because the declaration is stronger than the behaviour: MCP defines
it as "does not modify its environment", and `codex` writes inside its sandbox. Claude
Code (2.1.326) runs adjacent calls concurrently only when each declares the hint, and
runs a call without it on its own, which is the one reason to turn it on; it may
also use the same declaration for permission decisions, which this project has not
checked. Do not make it the default, and do not declare only `codex`: a `codex` call
beside an undeclared `codex-reply` runs one after the other. Only `readOnlyHint` is set:
the MCP specification says `destructiveHint` and `idempotentHint` are meaningful only
when `readOnlyHint` is false, so they add nothing next to it, and `openWorldHint` (default
true) says whether the tool reaches an open world, which this setting is not about. An
unrecognised value raises at startup rather than reading as off. Regression tests:
`tests/test_read_only_hint.py`, including ones that start the server over stdio.

### Never let the subprocess inherit the parent's stdin

When the server runs over the **MCP stdio transport**, the parent process's
stdin is the **JSON-RPC channel**. A child that reads from or sets ioctl flags
on a shared stdin file description can corrupt that channel and silently kill
the server. `_run_codex` always opens its own pipe (`asyncio.subprocess.PIPE`),
writes the prompt down it and closes it. Regression test:
`tests/test_subprocess_stdin_isolation.py`.

### `codex exec` records the working directory as trusted

When the working directory is not listed under `[projects]` in `config.toml`
and the sandbox lets codex write there, `codex exec` appends
`[projects."<dir>"] trust_level = "trusted"` to `config.toml` on its own. A
`-c projects.<dir>.trust_level=...` override does not suppress that write; only
a pre-existing entry does. A server that runs many calls in one scratch
directory should list that directory in `config.toml` once, or `config.toml`
grows by one entry per distinct directory.

### Don't swallow `FileNotFoundError`

If `$CODEX_CMD` points to an empty string or a non-existent path, return an error
dict (`ok: False`) that **includes the argv** so users can diagnose what was
attempted. Silently masking the exception removes any signal about why the tool
isn't working.

### `codex` must be authenticated

`codex` runs against an authenticated account or an API key. This wrapper does
not manage auth; it surfaces `codex`'s own error output on failure. Ensure
`codex` is logged in before relying on the tool.

### Treat "add a direct dependency" as a re-think trigger

Per the "minimum dependencies" principle above, anything beyond `mcp` should be
weighed against a few dozen lines of standard-library code first.

### Process-group kill uses `proc.pid` directly, not `os.getpgid(proc.pid)`

`start_new_session=True` makes the subprocess both the session and
process-group leader, so `proc.pid` **is** the pgid. `_kill_process_group`
calls `os.killpg(proc.pid, ...)` directly; calling `os.getpgid(proc.pid)`
first fails with `ProcessLookupError` once the leader has already
exited/been reaped, even if descendants in the same group are still alive
holding the stdout/stderr pipes open. A descendant that calls
`setsid()`/`setpgid()` to leave the group is out of reach either way — a
known limitation, not a bug to fix by walking the process tree.

### Progress notifications keep a long call alive

An MCP client may abort a call that has sent neither a response nor a
`notifications/progress` for a while; Claude Code does so after 1800 seconds by
default ("sent no response or progress for 1800s"), and a `codex` turn can run
longer. `on_call_tool` therefore hands the request-scoped
`ctx.session.report_progress` down through `codex` / `codex_reply` and
`_invoke` to `_run_codex`, which runs `_report_progress_every` beside the wait
for codex: one notification every `PROGRESS_INTERVAL` (60) seconds. The
interval is a constant on purpose: 60 seconds is far inside Claude Code's limit,
and a setting would be one more thing to maintain. The SDK sends nothing
when the call carried no `progressToken`. `progress` counts the notifications,
because the protocol requires it to rise with each one, and `message` carries
the elapsed seconds.

The notification task must not change what a run does or returns:

- A notification that raises is logged and the next one is still sent; the
  exception never reaches the call's result. (The SDK itself drops a
  notification on a closed transport, with a debug log and no exception.)
- On success, timeout and cancellation alike, `_run_codex`'s `finally` cancels
  the progress task and waits for it to finish before the result goes back.
  Progress must stop once the call completes, and a notification stuck on a
  client that has stopped reading would otherwise outlive the call.
- That `finally` cancels the progress task and the `communicate()` task first and
  only then waits, repeating the wait until both have finished. The SDK delivers
  a client's cancellation through an anyio cancel scope, which cancels the
  handler again at every `await`, cleanup included. A single `await` there would
  be cut short by the next round of cancellation, and if `communicate()` had not
  been cancelled yet, it would keep running for as long as a descendant outside
  the process group holds codex's pipes open. The wait (`asyncio.wait`) does not
  raise the tasks' own `CancelledError`; a cancellation of the call that arrives
  during the wait is held and raised to the caller once both tasks are done.
  Regression test:
  `test_cancellation_through_an_anyio_scope_still_cleans_up_communicate`.
- The timeout, the process-group kill and the two bounded waits after it are
  untouched; notifications keep going during those waits.

`ServerRequestContext` itself has no `report_progress` (checked on mcp 2.0.0,
2.1.1 and 2.3.0); it lives on `ctx.session`, which the SDK builds per request.
A caller with no request context (a test, a direct call to `codex()`) passes no
`report_progress` and gets no notifications. Regression tests:
`tests/test_progress.py`.

### Don't delete the `communicate_task.done()` narrow-race check in `_run_codex`

If the subprocess finishes at (almost) the exact moment the first
`wait_for`'s timeout fires, `communicate_task` may already be done by the
time the `except asyncio.TimeoutError` handler runs. `_run_codex` checks this
before killing anything and reports the real result instead of a false
timeout. Regression test:
`test_narrow_race_reports_success_when_process_finishes_at_timeout_edge`.

## References

- Public docs: `README.md`
- License: `LICENSE` (MIT)
