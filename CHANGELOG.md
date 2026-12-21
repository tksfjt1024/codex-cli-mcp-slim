# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0]

The tool definitions are rewritten for the model that calls the tools, and the
parameters that decide what `codex` may do are no longer offered unless the person
who starts the server enables them. An MCP client sends the definitions to its
model with every request: in the default configuration, `codex` goes from 2,625 to
1,119 characters of JSON and `codex-reply` from 2,082 to 891 (measured with the
server started in `/tmp`; the `cd` description now names that directory).

### Changed (breaking)
- By default the tools offer only what a calling model decides call by call:
  `codex` takes `prompt`, `cd`, `add_dir`, `model`, `reasoning_effort` (new, below)
  and `timeout_seconds`, and `codex-reply` takes `thread_id`, `prompt`, `model`,
  `reasoning_effort` and `timeout_seconds`. `config`, `sandbox`, `profile`,
  `ephemeral`, `skip_git_repo_check`, `extra_args` and `env` are no longer listed,
  and a call that passes one is refused (``input validation: `config` is not offered
  by this server ($CODEX_CLI_MCP_SLIM_PARAMETERS can enable it)``) instead of run.
  To keep them, put the flags on the server's command line, or set
  `CODEX_CLI_MCP_SLIM_PARAMETERS` (below). `env` and `extra_args` can undo every
  other setting, `sandbox` reaches `danger-full-access`, and so does `config`: it
  sets any configuration key, and on codex 0.167.0 a call's
  `config: ["sandbox_mode=\"danger-full-access\""]` lifted the sandbox, while an
  `mcp_servers.<name>.command` entry ran a program outside the sandbox even under a
  server-level `--sandbox read-only`. A configuration that did not choose to hand
  these to the model no longer does. A caller that passed
  `config: ["model_reasoning_effort=high"]` passes `reasoning_effort: "high"`.
- A parameter whose flag the server's own command line already sets (`cd` under
  `-C`, `model` under `-m`, and so on) is no longer listed, on either tool, and a
  call that passes it is refused with the flag
  (``input validation: `cd` is fixed by this server's command line (-C /srv)``).
  0.1.1 to 0.1.3 listed such a parameter on `codex`, left it out of the command and
  reported it in the result text and in `structuredContent.ignoredParameters`;
  that key is gone. On `codex-reply` such a parameter used to be passed after
  `resume`, where it overrode the server-level value.
- The tool and parameter descriptions say what a parameter means to the caller
  ("Directory Codex works in") rather than which flag it becomes ("Pass -C <DIR>").
  Tool names, parameter names, the result text and `structuredContent.threadId`
  are unchanged. The README keeps the parameter-to-flag table.

### Added
- `reasoning_effort` on both tools: a lowercase word such as `high`, passed as
  `-c model_reasoning_effort=<value>` after any server-level `-c` and any `config`
  entry, so it wins. It is the one configuration key a caller decides per call, and
  it cannot set any other key.
- `CODEX_CLI_MCP_SLIM_PARAMETERS`: a comma-separated list of the optional parameters
  the tools offer. It replaces the default set, so it can narrow it
  (`model,reasoning_effort`) or widen it
  (`cd,add_dir,model,reasoning_effort,timeout_seconds,config`).
  The required parameters are always offered. A name no tool takes makes the
  server exit at startup. The server logs what each tool offers to stderr at
  startup.

## [0.1.3]

### Added
- `CODEX_CLI_MCP_SLIM_READ_ONLY_HINT=1` (or `true`, case does not matter) makes the
  server list `codex` and `codex-reply` with `annotations: {"readOnlyHint": true}`.
  Claude Code (2.1.326) runs adjacent MCP tool calls concurrently only when each of
  their tools declares `readOnlyHint`, and runs a call to a tool without it on its own,
  so several `codex` calls placed in one response run one after another. Both tools get
  the hint, so a `codex` call and a `codex-reply` call next to each other can run
  concurrently; no other annotation is added. Without the variable, or with `0`, `false` or
  an empty value, the tool list is unchanged; any other value makes the server exit at
  startup. The declaration says the tool does not modify its environment, which is
  stronger than what `codex` does under a writable sandbox, and a client may use the
  same declaration for other decisions, such as asking before a call. The README says
  what to check before turning it on.

## [0.1.2]

### Added
- While `codex` runs, the server sends an MCP progress notification every 60 seconds
  to a client that passed a `progressToken` with the call. A client that aborts a
  call after a stretch with neither a response nor progress, as Claude Code does
  after 1800 seconds by default ("sent no response or progress for 1800s"), now
  waits for a long `codex` turn until it finishes or `timeout_seconds` runs out.
  `timeout_seconds` still defaults to 1800, so a call that should run longer than 30
  minutes also needs a larger `timeout_seconds` (30 to 3600 per call) or
  `$CODEX_CLI_MCP_SLIM_TIMEOUT`, which sets the default. A client that gives up
  after less than 60 seconds without progress is not covered. In each notification,
  `progress` counts the notifications and `message` gives the elapsed time
  (`codex running for 120s`). An error raised while sending a notification is logged
  to stderr and does not change the run or its result. Tool inputs, results and the
  default timeout are unchanged.

## [0.1.1]

### Fixed
- A `codex` call no longer fails with "cannot be used multiple times" when it passes
  `cd`, `model`, `sandbox`, `profile`, `ephemeral` or `skip_git_repo_check` and the
  server's own command line already sets the same flag (in any spelling, such as
  `-C DIR`, `--cd=DIR` or `-CDIR`; another flag's value and anything after `--` do
  not count). The server-level value is used and the per-call parameter is left out
  of the command. The result names that parameter with the server-level value, after
  the `[codex]` line and in `structuredContent.ignoredParameters`, and the `codex`
  tool's schema shows the value the server already sets. `codex-reply` is unchanged:
  after `resume` codex accepts the repeat. `config` and `add_dir` still stack on
  server-level `-c` and `--add-dir`. `extra_args` is still passed through unchecked.

## [0.1.0]

### Added
- Initial release: a single-file MCP server that runs `codex exec` and exposes the
  two tools the deprecated `codex mcp-server` had, `codex` and `codex-reply`, so an
  MCP client configured for that server keeps its server and tool names after swapping
  the launch command. Parameters that the old server named differently (`cwd`,
  `threadId`) are refused with a message naming the new parameter rather than
  ignored. `codex-reply` maps to `codex exec resume <THREAD_ID>`.
- Typed parameters mirror `codex exec` flags by name (`cd`, `model`, `config`,
  `sandbox`, `add_dir`, `profile`, `ephemeral`, `skip_git_repo_check`), with
  `extra_args` for anything else.
- The prompt is sent on stdin, so it never appears in the process list and is not
  bounded by the argv size limit.
- Every call runs with `--json`; the server returns the final agent message followed
  by one `[codex]` line carrying `thread_id`, the turn's `status` and token usage, and
  flags a failed turn as an `isError` result even when codex exited 0.
- Flags given on the server's own command line are placed in front of every
  `codex exec` invocation, so one MCP-client entry can pin a reasoning effort, a
  working directory or a model for all of its calls.

[Unreleased]: https://github.com/tksfjt1024/codex-cli-mcp-slim/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/tksfjt1024/codex-cli-mcp-slim/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/tksfjt1024/codex-cli-mcp-slim/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/tksfjt1024/codex-cli-mcp-slim/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/tksfjt1024/codex-cli-mcp-slim/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/tksfjt1024/codex-cli-mcp-slim/releases/tag/v0.1.0
