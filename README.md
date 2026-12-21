# codex-cli-mcp-slim

A thin, auditable [MCP](https://modelcontextprotocol.io) server wrapping the [Codex CLI](https://github.com/openai/codex) (`codex exec`).

[![PyPI version](https://img.shields.io/pypi/v/codex-cli-mcp-slim.svg)](https://pypi.org/project/codex-cli-mcp-slim/)
[![Python versions](https://img.shields.io/pypi/pyversions/codex-cli-mcp-slim.svg)](https://pypi.org/project/codex-cli-mcp-slim/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/tksfjt1024/codex-cli-mcp-slim/actions/workflows/ci.yml/badge.svg)](https://github.com/tksfjt1024/codex-cli-mcp-slim/actions/workflows/ci.yml)

## Why

`codex mcp-server`, the command that let other MCP clients call Codex, is
deprecated, and its removal has been merged upstream
([openai/codex#42993](https://github.com/openai/codex/pull/42993)): releases up
to 0.153.x still ship it, later ones will not. Its replacement, the Codex app
server, speaks its own JSON-RPC protocol rather than MCP. This server keeps the old
integration point alive: it exposes the same two tools, `codex` and
`codex-reply`, and runs `codex exec` underneath. `codex exec` is the Codex CLI's
non-interactive mode: one prompt in, the agent works on its own, one final
message out.

When you add an MCP server to your AI coding tool, every prompt and code snippet
you send flows through that wrapper. Most CLI-wrapping MCP servers are small,
individually maintained packages, and recent supply-chain incidents
(`xz-utils`, `postmark-mcp`, the npm `chalk`/`debug` compromise) show that
"small and useful" is not the same as "safe to trust blindly."

This project takes the opposite stance: instead of asking you to trust it, it
tries to be **easy to audit**.

- **Single file** — the whole server is `src/codex_cli_mcp_slim/server.py`,
  readable end-to-end in one sitting
- **One third-party dependency** (`mcp`) — minimal supply-chain surface
- **A small tool surface** — the tool definitions go to the client's model with
  every request, so they are written for that model, and by default offer only what
  it decides call by call. What `codex` may do (its sandbox, configuration,
  profile, environment, raw flags) is set by whoever starts the server, and can be offered per call with
  [`CODEX_CLI_MCP_SLIM_PARAMETERS`](#choosing-the-parameters-the-tools-offer)
- **Parameters named after flags** — each parameter is named after the
  `codex exec` flag it sets, so the logged argv reads straight from the call
- **Prompt over stdin** — the prompt never appears in the process list and is
  not bounded by the argv size limit
- **Forward-compatible** — any new or uncommon `codex exec` flag is reachable from
  the server's command line, or per call via `extra_args` when it is offered,
  without touching this server
- **Configurable binary path** — `$CODEX_CMD` lets you swap or wrap the `codex`
  binary
- **Transparent** — every invocation logs the exact argv to stderr

Read `server.py` before you install. That is the point.

## Prerequisites

- The `codex` CLI installed and on `$PATH` (or pointed to via `$CODEX_CMD`). See
  the [official Codex CLI repository](https://github.com/openai/codex). This server
  always passes `--json` and reads the prompt from stdin (`codex exec -`), both of
  which `codex exec` documents.
- `codex` already **authenticated** — this wrapper does not manage login; it
  surfaces `codex`'s own error output if the CLI is not ready.

## Installation

```bash
# Run directly without installing
uvx codex-cli-mcp-slim

# Install from PyPI
pip install codex-cli-mcp-slim

# Run from GitHub HEAD
uvx --from git+https://github.com/tksfjt1024/codex-cli-mcp-slim codex-cli-mcp-slim
```

## Usage as an MCP server

### Claude Code

```bash
claude mcp add codex uvx codex-cli-mcp-slim
```

Or manually in `~/.claude.json`:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim"]
    }
  }
}
```

If `codex` is not on the launching process's `$PATH`, point `$CODEX_CMD` at it:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim"],
      "env": { "CODEX_CMD": "/absolute/path/to/codex" }
    }
  }
}
```

### Replacing `codex mcp-server`

An entry that used to launch `codex mcp-server` keeps its server name and its
tool names; only `command` and `args` change. Before:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "codex",
      "args": ["mcp-server"]
    }
  }
}
```

After:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim"]
    }
  }
}
```

Parameter names differ from the old server where `codex exec` names the flag
differently: `cwd` is now `cd` (the `-C/--cd` flag), and `codex-reply` takes
`thread_id` instead of `threadId`. The old server let the caller choose the
sandbox; here `sandbox` is not offered unless you enable it (see
[Choosing the parameters the tools offer](#choosing-the-parameters-the-tools-offer)),
and otherwise comes from `config.toml` or the server's own `--sandbox`. The
result's `structuredContent` field keeps the shape the old server returned,
`{"threadId": ..., "content": ...}`.

### Other MCP clients

Any MCP-compatible client can launch the server via stdio:

```bash
uvx codex-cli-mcp-slim
```

## Server-level flags

Everything on the server's own command line is placed right after `codex exec`
on every invocation. One MCP-client entry can therefore pin a reasoning effort, a
model or a working directory for all of its calls. Two entries that differ only
in reasoning effort look like this:

```json
{
  "mcpServers": {
    "codex-medium": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim", "-c", "model_reasoning_effort=medium"]
    },
    "codex-high": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim", "-c", "model_reasoning_effort=high"]
    }
  }
}
```

A call to `codex-high` runs
`codex exec -c model_reasoning_effort=high [per-call flags] --json -`. Per-call
flags come after the server-level ones. `-c` and `--add-dir` may repeat. For
`-c` the last one wins, so a per-call `reasoning_effort` (or `config` entry, when
offered) overrides a server-level `-c`: the server-level effort is the default, and
the calling model can raise or lower it per call.

The other typed flags (`-C`, `-m`, `--sandbox`, `-p`, `--ephemeral`,
`--skip-git-repo-check`) may appear only once: `codex` exits with "cannot be used
multiple times" on a second one. When the server's command line already sets one
of them, in any spelling (for example `-C DIR`, `-CDIR`, `--cd=DIR`), neither tool
offers the matching parameter (`cd`, `model`, `sandbox`, `profile`, `ephemeral`,
`skip_git_repo_check`): it is left out of the tool definitions, and a call that
passes it anyway is refused with the flag that fixes it
(``[ERROR] input validation: `cd` is fixed by this server's command line (-C /srv)``).
A token that is another flag's value (the `-m` in `-c -m`) or that comes after `--`
does not count as setting a flag. `extra_args` is passed through unchecked, so a
flag repeated through it still fails with `codex`'s own error.

## Choosing the parameters the tools offer

MCP clients send the tool definitions to their model with every request, and a
model uses the parameters it is offered. By default the tools offer what a calling
model decides call by call:

| Tool          | Offered by default                                                   |
| ------------- | -------------------------------------------------------------------- |
| `codex`       | `prompt`, `cd`, `add_dir`, `model`, `reasoning_effort`, `timeout_seconds` |
| `codex-reply` | `thread_id`, `prompt`, `model`, `reasoning_effort`, `timeout_seconds`     |

The rest (`config`, `sandbox`, `profile`, `ephemeral`, `skip_git_repo_check`,
`extra_args`, `env`) decide what `codex` may do and how it runs. `config` belongs
there with `sandbox`: it sets any configuration key, including the sandbox mode and
the MCP servers `codex` starts outside its sandbox, so it can undo a `--sandbox`
fixed on the server's command line. `reasoning_effort` is the one key a caller
decides per call, and has a parameter of its own. Put them on the server's command
line instead (see [Server-level flags](#server-level-flags)), or set
`CODEX_CLI_MCP_SLIM_PARAMETERS` to the comma-separated list of optional parameters
the tools should offer. The list replaces the default set, so it can both narrow and
widen it; the required parameters (`prompt`, and `thread_id` on `codex-reply`) are
always offered, and a parameter a tool does not take (such as `cd` on `codex-reply`)
stays off that tool. A server whose model should only ask questions in a fixed
directory:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim", "-C", "/srv/scratch", "--sandbox", "read-only"],
      "env": { "CODEX_CLI_MCP_SLIM_PARAMETERS": "model,reasoning_effort" }
    }
  }
}
```

Fixing `-C` fixes the working directory, but `add_dir` still makes other
directories writable, which is why the example above leaves it out.

A server whose model chooses the sandbox:
`"CODEX_CLI_MCP_SLIM_PARAMETERS": "cd,add_dir,model,reasoning_effort,timeout_seconds,sandbox"`.

A call that passes a parameter the tool does not offer is refused, not run without
it: ``[ERROR] input validation: `sandbox` is not offered by this server
($CODEX_CLI_MCP_SLIM_PARAMETERS can enable it)``. A name in the variable that no tool
takes makes the server exit at startup. An unset or empty variable means the default
set; to offer only the required parameters, set it to `prompt`. The server logs what
each tool offers to stderr at startup.

## Tool: `codex`

Runs a single non-interactive Codex session (`codex exec`). `codex` is an
agentic assistant: it reads and, depending on the sandbox, edits files in the
working directory to fulfil the request, then prints its final message.

The tool returns that final message followed by one metadata line:

```
[codex] thread_id=019a2b3c-1d4e-7f60-8a9b-0c1d2e3f4a5b status=completed input_tokens=13894 cached_input_tokens=11904 output_tokens=612
```

`thread_id` and `status` are always present; the token fields appear when the
run reported them.
`isError` is the flag on an MCP tool result that tells the
client a call failed. This server sets it when `codex` exited non-zero, when the
subprocess timed out, and when the turn itself failed. The last case matters
because `codex exec` exits 0 after a failure inside the model API; the tool
result then carries the error text instead of coming back as a successful call:

```
[ERROR] codex failed

returncode=0

errors:
Unsupported value: 'none' is not supported with the ... model.

[codex] thread_id=019a2b3c-... status=failed

argv: ['codex', 'exec', '--json', '-']
```

Pass the `thread_id` to `codex-reply` to continue the same session.

| Parameter             | Type     | Default | What it does                                                                                       |
| --------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------- |
| `prompt` (required)   | string   | offered | Prompt sent verbatim to `codex` on stdin                                                           |
| `cd`                  | string   | offered | Pass `-C <DIR>`: the working directory; defaults to the server's own                               |
| `add_dir`             | string[] | offered | Extra writable directories; each maps to one `--add-dir` (repeatable, not comma-joined)            |
| `model`               | string   | offered | Pass `-m <MODEL>`                                                                                  |
| `reasoning_effort`    | string   | offered | Pass `-c model_reasoning_effort=<VALUE>` after any other `-c`; a lowercase word such as `high`     |
| `timeout_seconds`     | int      | offered | Hard wall-clock timeout for the subprocess, 30 to 3600 (default 1800)                              |
| `config`              | string[] | off     | `key=value` overrides; each maps to one `-c` (repeatable, last wins). Sets any key: see above     |
| `sandbox`             | string   | off     | Pass `--sandbox`: `read-only`, `workspace-write` or `danger-full-access`. See note below           |
| `profile`             | string   | off     | Pass `-p <PROFILE>`                                                                                |
| `ephemeral`           | bool     | off     | Pass `--ephemeral` (do not write the session transcript codex keeps under `$CODEX_HOME/sessions`) |
| `skip_git_repo_check` | bool     | off     | Pass `--skip-git-repo-check` (allow a working directory outside a git repository)                  |
| `extra_args`          | string[] | off     | Raw CLI flags appended verbatim. Do not pass `--json` or a prompt; the server adds both            |
| `env`                 | object   | off     | Extra environment variables for the `codex` subprocess                                             |

"Default" says whether the tool offers the parameter when
`CODEX_CLI_MCP_SLIM_PARAMETERS` is unset (see
[Choosing the parameters the tools offer](#choosing-the-parameters-the-tools-offer)).
The descriptions the client's model reads are written in its terms ("Directory Codex
works in"), not in terms of the flags; this table is the mapping.

Unknown parameters are refused rather than ignored, so a call that still uses
the old server's `cwd` gets an error naming `cd` instead of running in the
wrong directory.

### Security note: `sandbox`

`sandbox` is not offered unless `CODEX_CLI_MCP_SLIM_PARAMETERS` names it: it reaches
`danger-full-access`, and a model offered a way to widen what it may do uses it.
`codex exec` reads its sandbox mode from its own configuration file
(`~/.codex/config.toml` by default) unless `--sandbox` is given, on the server's
command line or, when offered, per call.
`danger-full-access` removes the filesystem and network sandbox entirely;
`workspace-write` makes the working directory (and any `add_dir`) writable.
`--sandbox` overrides only the mode; whether `workspace-write` gets network
access still follows the `[sandbox_workspace_write]` section of `config.toml`.
The mode a call runs under is visible in the logged argv. This server does not
pass `--dangerously-bypass-approvals-and-sandbox`; put it on the server's command
line if you really mean it.

## Tool: `codex-reply`

Continues a previous session (`codex exec resume <THREAD_ID>`) with a follow-up
prompt and returns the new final message. Only the flags `codex exec resume`
accepts are exposed, so `cd`, `sandbox`, `add_dir` and `profile` are refused
here. The working directory and sandbox of a reply come from the current
configuration, that is, the server-level flags and `config.toml`, not from the
original session.

| Parameter               | Type     | Default | What it does                                                          |
| ----------------------- | -------- | ------- | --------------------------------------------------------------------- |
| `thread_id` (required)  | string   | offered | The `thread_id` from a previous result's `[codex]` line               |
| `prompt` (required)     | string   | offered | Follow-up prompt, sent on stdin                                       |
| `model`                 | string   | offered | Pass `-m <MODEL>`                                                     |
| `reasoning_effort`      | string   | offered | Pass `-c model_reasoning_effort=<VALUE>` after any other `-c`         |
| `timeout_seconds`       | int      | offered | Hard wall-clock timeout for the subprocess, 30 to 3600 (default 1800) |
| `config`                | string[] | off     | `key=value` overrides; each maps to one `-c`                          |
| `ephemeral`             | bool     | off     | Pass `--ephemeral`                                                    |
| `skip_git_repo_check`   | bool     | off     | Pass `--skip-git-repo-check`                                          |
| `extra_args`            | string[] | off     | Raw CLI flags appended verbatim                                       |
| `env`                   | object   | off     | Extra environment variables for the `codex` subprocess                |

## Timeout configuration

`timeout_seconds` is this wrapper's hard wall-clock limit (default 1800, or
`$CODEX_CLI_MCP_SLIM_TIMEOUT`). On timeout, the wrapper kills the subprocess's
whole process group and then waits up to 20 additional seconds to collect any
buffered output and reap the process, so the effective ceiling is
`timeout_seconds + 20`. A timed-out call is flagged `isError` and carries
whatever `codex` had printed so far.

An MCP client may give up on a call that has sent neither a response nor a
progress notification for a while. Claude Code 2.1.318 does so after 1800
seconds by default for a stdio server ("sent no response or progress for
1800s"), and a long `codex` turn can take longer than that. While `codex` runs,
the server therefore sends a `notifications/progress` message every 60 seconds,
so the call lasts until `codex` finishes or `timeout_seconds` runs out. A client
gets these only when it sent a `progressToken` with the call, as Claude Code
does; a client that gives up after less than 60 seconds without progress is not
covered. With the default `timeout_seconds` of 1800 the call still ends after
about 30 minutes, at the server's own timeout, so to let `codex` run longer,
raise `timeout_seconds` (30 to 3600 per call) or `$CODEX_CLI_MCP_SLIM_TIMEOUT`,
which sets the default. In the notification's `params`, `progress` counts the
notifications sent so far and `message` says how long `codex` has been running:

```json
{
  "jsonrpc": "2.0",
  "method": "notifications/progress",
  "params": {"progressToken": 7, "progress": 2, "message": "codex running for 120s"}
}
```

If sending a notification raises an error, the server logs it to stderr and the
call and its result are unaffected.

## Forward-compatibility example

If a future `codex exec` release adds a new flag (say `--super-mode`), use it
immediately without updating this server, by putting it on the server's command
line:

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim", "--super-mode"]
    }
  }
}
```

To let the calling model choose such flags per call, offer `extra_args` (it can
also undo anything else you configured, so offer it only to a model you would
hand your shell):

```jsonc
{
  "name": "codex",
  "arguments": {
    "prompt": "...",
    "extra_args": ["--super-mode"]
  }
}
```

## Letting the client run calls concurrently (`readOnlyHint`)

Claude Code (2.1.326) runs calls to tools that declare `readOnlyHint: true`
concurrently with each other when they are next to each other in one response. A
call to a tool without the declaration runs on its own, after the calls before it
have finished, so several `codex` calls placed in one response wait for each other.
This server does not make the declaration by default. Set
`CODEX_CLI_MCP_SLIM_READ_ONLY_HINT=1` in the entry's `env` block to have it list both
`codex` and `codex-reply` with `annotations: {"readOnlyHint": true}` (and no other
annotation):

```json
{
  "mcpServers": {
    "codex": {
      "type": "stdio",
      "command": "uvx",
      "args": ["codex-cli-mcp-slim"],
      "env": { "CODEX_CLI_MCP_SLIM_READ_ONLY_HINT": "1" }
    }
  }
}
```

Both tools get the hint because the client groups calls that are next to each other: a
`codex` call beside a `codex-reply` call without the hint would still run one after the
other. The value is `1` or `true` to turn it on and `0`, `false` or an empty string
to leave it off (case does not matter); any other value makes the server exit at
startup. Without the variable, the tool list is unchanged.

Read this before turning it on:

- **The declaration is stronger than what `codex` does.** The MCP specification defines
  `readOnlyHint: true` as "the tool does not modify its environment". `codex` is an
  agentic assistant: under `workspace-write` or `danger-full-access` it edits files and
  runs commands. The sandbox mode comes from the server's own `--sandbox`, the call's
  `sandbox` parameter (when offered) or `config.toml`, and `codex exec` runs read-only when none of
  them sets it. Claude Code's documentation also describes the hint as "the tool changes
  nothing"; this setting is for the concurrency, not because the tool is read-only.
  Concurrent `codex` calls that write to the same working directory can interfere with
  each other.
- **The client may use the same declaration for more than concurrency.** Claude Code's
  documentation describes what the hint does for retrying a call after a dropped
  connection and for concurrency, and does not say whether the declaration also affects
  its permission decisions; this project has not checked that. The MCP specification
  says clients should never make tool use decisions based on annotations from untrusted
  servers, and other clients may read the hint when they decide whether to ask you
  before a call. Check your client's documentation before enabling it for a server that
  can write.

## Configuration

| Environment variable                 | Default | Purpose                                                          |
| ------------------------------------ | ------- | ---------------------------------------------------------------- |
| `CODEX_CMD`                          | `codex` | Path to the `codex` CLI binary                                   |
| `CODEX_CLI_MCP_SLIM_TIMEOUT`         | `1800`  | Default subprocess timeout in seconds                            |
| `CODEX_CLI_MCP_SLIM_LOG_LEVEL`       | `INFO`  | Logging level for stderr diagnostics                             |
| `CODEX_CLI_MCP_SLIM_READ_ONLY_HINT`  | off     | `1` or `true` lists the tools with `readOnlyHint: true` (above)  |
| `CODEX_CLI_MCP_SLIM_PARAMETERS`      | (see above) | The optional parameters the tools offer, comma-separated ([above](#choosing-the-parameters-the-tools-offer)) |

`codex` itself reads its configuration file and credentials from `$CODEX_HOME`
(`~/.codex` by default), so an MCP-client entry can point a server at a
dedicated configuration directory through its `env` block.

## Development

```bash
# Install dev dependencies
pip install -e ".[test,dev]"

# Lint
ruff check .

# Test
pytest
```

## License

[MIT](./LICENSE) © tksfjt1024
