"""codex_cli_mcp_slim: Thin, auditable MCP server wrapping the Codex CLI (`codex exec`).

Design goals:
  * Auditable: a single file with only one third-party dependency (`mcp`),
    readable end-to-end in one sitting.
  * Same tool names: the two tools are `codex` and `codex-reply`, the names the
    deprecated `codex mcp-server` exposed, so an MCP client configured for that
    server keeps its server and tool names after swapping the launch command.
  * Written for the calling model: the tools offer the parameters a model decides call by
    call, described in its terms. Whoever starts the server decides the rest, on the
    server's command line, and chooses what the tools offer with
    $CODEX_CLI_MCP_SLIM_PARAMETERS.
  * Forward-compatible: any `codex exec` flag is reachable from the server's command line
    (or per call via `extra_args`, when it is offered) without server changes; the binary
    itself can be swapped via $CODEX_CMD.
  * Safe: subprocess uses argv-list form (no shell), the prompt travels over
    stdin rather than argv, hard timeout, explicit env merge. Each invocation
    logs the exact argv to stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import signal
import sys
from collections.abc import Awaitable, Callable
from importlib.metadata import version as _pkg_version
from typing import Any

from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)

logger = logging.getLogger("codex_cli_mcp_slim")

CODEX_CMD = os.environ.get("CODEX_CMD", "codex")
DEFAULT_TIMEOUT = int(os.environ.get("CODEX_CLI_MCP_SLIM_TIMEOUT", "1800"))

_READ_ONLY_HINT_ENV = "CODEX_CLI_MCP_SLIM_READ_ONLY_HINT"

# Seconds between the progress notifications _run_codex sends while codex runs. An MCP client
# may abort a call that sends neither a response nor progress for a while (Claude Code does
# so after 1800s by default: "sent no response or progress for 1800s"), and a long codex turn
# outlasts that; the notifications are what keeps such a call alive.
PROGRESS_INTERVAL = 60

# ServerSession.report_progress, or anything called the same way. It does nothing when the
# client sent no progress token with the call.
_ReportProgress = Callable[..., Awaitable[None]]

_PKG_NAME = "codex-cli-mcp-slim"

# Flags placed right after `codex exec` on every invocation. main() fills this from the
# server's own command line, so one MCP-client entry can pin a reasoning effort, a working
# directory or a model for every call it makes:
#
#     uvx codex-cli-mcp-slim -c model_reasoning_effort=high -C /srv/scratch
#
# `-c` and `--add-dir` may repeat (for `-c` the last one wins), so a per-call `config` can
# override a server-level `-c`. The flags in _SINGLE_USE_FLAGS may not: see there.
SERVER_ARGS: list[str] = []

# Per-call parameters whose flag codex accepts only once, with every spelling of that flag.
# A second occurrence makes `codex exec` exit 2 with "cannot be used multiple times", and
# whoever started the server fixed that configuration on purpose, so when the server's own
# command line already carries one of these flags, neither tool offers the parameter.
_SINGLE_USE_FLAGS: dict[str, tuple[str, ...]] = {
    "cd": ("-C", "--cd"),
    "model": ("-m", "--model"),
    "sandbox": ("-s", "--sandbox"),
    "profile": ("-p", "--profile"),
    "ephemeral": ("--ephemeral",),
    "skip_git_repo_check": ("--skip-git-repo-check",),
}


# The `codex exec` options (codex-cli 0.159.2) that take the next token as their value, so
# _params_set_by reads that token as a value and never as a flag of its own.
_VALUE_FLAGS = frozenset(
    {
        *("-c", "--config", "--enable", "--disable", "-i", "--image"),
        *("-m", "--model", "--local-provider", "-p", "--profile", "-s", "--sandbox"),
        *("-C", "--cd", "--add-dir", "--thread-source", "--output-schema", "--color"),
        *("-o", "--output-last-message"),
    }
)


def _params_set_by(server_args: list[str]) -> dict[str, str]:
    """The _SINGLE_USE_FLAGS parameters whose flag already appears in `server_args`.

    Each maps to the flag as `server_args` spells it (`-C /srv`), for the message that
    refuses the parameter. A flag counts in every form codex parses as that flag: `--cd DIR`,
    `--cd=DIR`, `-C DIR` and the attached short forms `-CDIR` and `-C=DIR`. Short flags are
    case-sensitive, so the repeatable `-c` is not mistaken for `-C`. The token after a
    _VALUE_FLAGS option is its value (`-m` in `-c -m` is not the model flag), and nothing
    after `--` is a flag.
    """
    held: dict[str, str] = {}
    tokens = iter(server_args)
    for token in tokens:
        if token == "--":
            break
        if token in _VALUE_FLAGS:
            value = next(tokens, None)
            if value is None:
                break
            param = next((p for p, flags in _SINGLE_USE_FLAGS.items() if token in flags), None)
            if param is not None:
                held.setdefault(param, shlex.join([token, value]))
            continue
        for param, spellings in _SINGLE_USE_FLAGS.items():
            for flag in spellings:
                if (
                    token == flag
                    or (len(flag) == 2 and token.startswith(flag))
                    or token.startswith(flag + "=")
                ):
                    held.setdefault(param, shlex.quote(token))
    return held


# What SERVER_ARGS sets among the _SINGLE_USE_FLAGS parameters. _set_server_args parses it
# once, together with SERVER_ARGS, so the tool listing and the call check read one answer.
_SERVER_SET: dict[str, str] = {}


def _set_server_args(server_args: list[str]) -> None:
    global SERVER_ARGS, _SERVER_SET
    SERVER_ARGS = list(server_args)
    _SERVER_SET = _params_set_by(SERVER_ARGS)


# The Server is built at the bottom of this file: v2 takes the handlers as constructor
# arguments, so they must already be defined by the time it is constructed.


def _build_argv(
    *,
    thread_id: str | None = None,
    cd: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    config: list[str] | None = None,
    sandbox: str | None = None,
    add_dir: list[str] | None = None,
    profile: str | None = None,
    ephemeral: bool = False,
    skip_git_repo_check: bool = False,
    extra_args: list[str] | None = None,
    server_args: list[str] | None = None,
) -> list[str]:
    # The caller is offered no parameter whose flag the server-level ones already carry
    # (_offered_params), so a per-call flag never repeats a single-use server-level flag here.
    argv: list[str] = [CODEX_CMD, "exec", *(SERVER_ARGS if server_args is None else server_args)]
    if thread_id:
        # `codex exec resume <id>` is a subcommand: it has to come before the per-call flags,
        # and it accepts only a subset of them (`codex-reply` takes just that subset).
        # Server-level flags stay in front of it on purpose: codex parses them as `exec`
        # options there, so a server pinned to a working directory keeps that directory for
        # replies as well.
        argv += ["resume", thread_id]
    if cd:
        argv += ["-C", cd]
    if model:
        argv += ["-m", model]
    for item in config or []:
        argv += ["-c", item]  # repeatable flag: one -c per key=value
    if reasoning_effort:
        # After `config` and the server-level flags, so the parameter named for this wins:
        # codex applies repeated -c flags in order.
        argv += ["-c", f"model_reasoning_effort={reasoning_effort}"]
    if sandbox:
        argv += ["--sandbox", sandbox]
    for d in add_dir or []:
        argv += ["--add-dir", d]  # repeatable flag: one --add-dir per directory
    if profile:
        argv += ["-p", profile]
    if ephemeral:
        argv.append("--ephemeral")
    if skip_git_repo_check:
        argv.append("--skip-git-repo-check")
    if extra_args:
        argv += list(extra_args)
    # --json is not optional for this server: the thread id, the failure of a turn and the
    # token usage exist only in the event stream. `-` makes codex read the prompt from
    # stdin, so the prompt never appears in the process list and is not bounded by the
    # argv size limit. Both stay last so that nothing in extra_args can capture `-` as its
    # value.
    argv += ["--json", "-"]
    return argv


async def _run_codex(
    *,
    argv: list[str],
    prompt: str,
    timeout: int,
    env_overrides: dict[str, str] | None = None,
    report_progress: _ReportProgress | None = None,
) -> dict[str, Any]:
    env = os.environ.copy()
    if env_overrides:
        env.update({k: str(v) for k, v in env_overrides.items()})

    logger.info("exec %s (timeout=%ss, prompt=%d chars)", argv, timeout, len(prompt))

    # stdin is a pipe of our own: the prompt goes down it and it is closed. The child must
    # never inherit the parent's stdin, which under the stdio MCP transport is the JSON-RPC
    # channel from the client; a child reading from that shared file description would
    # corrupt the channel and silently kill the server.
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            # own session, so timeout cleanup can kill the group (POSIX only, no-op elsewhere)
            start_new_session=True,
        )
    except OSError as exc:
        return {
            "ok": False,
            "error": f"failed to launch codex binary: {exc} (check $CODEX_CMD)",
            "argv": argv,
        }

    # shield the task so a first-wait timeout doesn't cancel the second wait below
    communicate_task = asyncio.ensure_future(proc.communicate(prompt.encode()))
    progress_task = (
        asyncio.ensure_future(_report_progress_every(PROGRESS_INTERVAL, report_progress))
        if report_progress is not None
        else None
    )
    try:
        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.shield(communicate_task), timeout=timeout
            )
        except asyncio.TimeoutError:
            if communicate_task.done():
                # narrow race: the process finished at the exact moment wait_for's timeout fired
                stdout, stderr = await communicate_task
                return {
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "stdout": stdout.decode("utf-8", errors="replace"),
                    "stderr": stderr.decode("utf-8", errors="replace"),
                    "argv": argv,
                }
            _kill_process_group(proc)
            stdout, stderr = b"", b""
            with contextlib.suppress(asyncio.TimeoutError):
                # kill above closes the pipes, so communicate() reaches EOF with the buffered output
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communicate_task), timeout=10
                )
            # bounded backstop: a D-state descendant can't be force-killed, so don't block forever
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=10)
            return {
                "ok": False,
                "error": f"timeout after {timeout}s",
                "argv": argv,
                "returncode": proc.returncode,
                "stdout": stdout.decode("utf-8", errors="replace"),
                "stderr": stderr.decode("utf-8", errors="replace"),
            }
    except asyncio.CancelledError:
        _kill_process_group(proc)
        raise
    finally:
        # The progress task ends before the result goes back, since the protocol has progress
        # stop once the call completes; cancelling it also ends a notification stuck on a
        # client that has stopped reading. Both tasks are cancelled before anything is
        # awaited, and the wait is repeated until they have finished. The SDK cancels a call
        # through an anyio cancel scope, which cancels this coroutine again at every await, so
        # a single await here could be cut short and leave communicate() running for as long
        # as a descendant outside the process group keeps the pipes open. A cancellation that
        # arrives during the wait is raised once the tasks are done.
        leftovers = {t for t in (progress_task, communicate_task) if t is not None and not t.done()}
        for task in leftovers:
            task.cancel()
        interrupted: asyncio.CancelledError | None = None
        while leftovers := {t for t in leftovers if not t.done()}:
            try:
                await asyncio.wait(leftovers)
            except asyncio.CancelledError as exc:
                interrupted = exc
        if interrupted is not None:
            raise interrupted

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "argv": argv,
    }


async def _report_progress_every(interval: float, report_progress: _ReportProgress) -> None:
    """Send a progress notification every `interval` seconds until cancelled.

    `progress` counts the notifications, so it rises with each one as the protocol requires;
    the message carries the time codex has been running. A notification that raises is logged
    and the next one is still sent: it must not affect the codex run or its result. (The SDK
    itself drops a notification on a closed transport, with a debug log and no exception.)
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    count = 0
    while True:
        await asyncio.sleep(interval)
        count += 1
        elapsed = round(loop.time() - started)
        try:
            await report_progress(count, message=f"codex running for {elapsed}s")
        except Exception as exc:
            logger.warning("progress notification failed: %s: %s", type(exc).__name__, exc)


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill codex's process group; a descendant that setsid/setpgid away from it is out of reach."""
    if sys.platform != "win32":
        # start_new_session=True makes codex pid==pgid, so killpg(proc.pid) works after it exits too
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    # any killpg failure (not just the two anticipated OSError subclasses) must still fall back here
    with contextlib.suppress(OSError):
        proc.kill()


def _parse_events(stdout: str) -> dict[str, Any]:
    """Fold the `codex exec --json` event stream into the few facts this server reports.

    The stream is one JSON object per line. Lines that are not JSON objects are skipped
    rather than rejected: the events this server needs are self-describing by `type`, and
    a future codex release adding lines it does not know must not turn every call into an
    error.
    """
    thread_id: str | None = None
    messages: list[str] = []
    errors: list[str] = []
    usage: dict[str, Any] | None = None
    turn_status: str | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "thread.started":
            thread_id = event.get("thread_id") or thread_id
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                messages.append(str(item.get("text") or ""))
        elif kind == "turn.completed":
            turn_status = "completed"
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else None
        elif kind == "turn.failed":
            turn_status = "failed"
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            errors.append(str(message or error or event))
        elif kind == "error":
            errors.append(str(event.get("message") or event))
    # codex reports one failure twice, as an `error` event and again inside `turn.failed`.
    unique_errors = list(dict.fromkeys(errors))
    return {
        "thread_id": thread_id,
        "messages": messages,
        "errors": unique_errors,
        "usage": usage,
        "turn_status": turn_status,
        "saw_events": bool(thread_id or messages or unique_errors or turn_status),
    }


def _codex_trailer(parsed: dict[str, Any]) -> str:
    """One line of run metadata, appended under codex's own text.

    `thread_id` is here because `codex-reply` needs it and the event stream is the only
    place codex reports it. `status` is the turn's own verdict, which the exit code does
    not carry on its own: a turn that failed inside the model API still exits 0 when the
    process shut down cleanly (observed with an unsupported reasoning effort).
    """
    bits = [f"thread_id={parsed.get('thread_id') or 'UNKNOWN'}"]
    bits.append(f"status={parsed.get('turn_status') or 'UNKNOWN'}")
    usage = parsed.get("usage") or {}
    for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
        if usage.get(key) is not None:
            bits.append(f"{key}={usage[key]}")
    return "[codex] " + " ".join(bits)


def _run_failed(result: dict[str, Any]) -> bool:
    """Whether the client should see this as a failed tool call.

    A non-zero exit is always a failure. The event stream is consulted on top of that
    because it is codex's own verdict on the turn rather than the shell's: a `turn.failed`
    event can arrive with exit code 0, and an `error` event without any agent message
    means the model never answered.
    """
    if not result["ok"]:
        return True
    parsed = _parse_events(result.get("stdout", ""))
    if parsed["turn_status"] == "failed":
        return True
    # The same emptiness test _format_result applies, so a run whose text opens with
    # [ERROR] is never handed back with is_error unset.
    return bool(parsed["errors"]) and not _response_text(parsed).strip()


def _response_text(parsed: dict[str, Any]) -> str:
    # codex may emit several agent messages in one turn; the last one is the answer.
    return parsed["messages"][-1] if parsed["messages"] else ""


def _format_result(result: dict[str, Any]) -> str:
    parsed = _parse_events(result.get("stdout", ""))
    if result["ok"] and parsed["turn_status"] != "failed":
        response = _response_text(parsed)
        if response.strip():
            parts = [f"{response.rstrip()}\n\n{_codex_trailer(parsed)}"]
            if parsed["errors"]:
                # An error the turn recovered from: keep it visible without costing the answer.
                parts.append("errors:\n" + "\n".join(parsed["errors"]))
            return "\n\n".join(parts)
        marker = "[ERROR]" if parsed["errors"] else "[WARNING]"
        parts = [f"{marker} codex exited successfully but produced no agent message."]
        if parsed["errors"]:
            parts.append("errors:\n" + "\n".join(parsed["errors"]))
        if parsed["saw_events"]:
            parts.append(_codex_trailer(parsed))
        elif result.get("stdout", "").strip():
            parts.append(f"stdout:\n{result['stdout']}")
        if result.get("stderr"):
            parts.append(f"stderr:\n{result['stderr']}")
        parts.append(f"argv: {result.get('argv')}")
        return "\n\n".join(parts)
    parts = [f"[ERROR] {result.get('error', 'codex failed')}"]
    if "returncode" in result:
        parts.append(f"returncode={result['returncode']}")
    if parsed["errors"]:
        parts.append("errors:\n" + "\n".join(parsed["errors"]))
    if parsed["saw_events"]:
        parts.append(_codex_trailer(parsed))
        if parsed["messages"]:
            parts.append(f"last agent message:\n{_response_text(parsed)}")
    elif result.get("stdout"):
        parts.append(f"stdout:\n{result['stdout']}")
    if result.get("stderr"):
        parts.append(f"stderr:\n{result['stderr']}")
    parts.append(f"argv: {result.get('argv')}")
    return "\n\n".join(parts)


_SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")

# Every per-call parameter, as the tools list it. The descriptions are written for the model
# that calls the tools: what a parameter means to it, and what happens when it is left out.
# Which `codex exec` flag a parameter becomes is for _build_argv and the README; the caller
# does not need it, and a client sends these definitions with every request to its model.
_PARAMS: dict[str, dict[str, Any]] = {
    "prompt": {
        "type": "string",
        "minLength": 1,
        "description": "The task or question for Codex.",
    },
    "thread_id": {
        "type": "string",
        "minLength": 1,
        "description": "The thread_id on the [codex] line of an earlier result.",
    },
    "cd": {
        "type": "string",
        # _offered_params adds the directory it defaults to.
        "description": "Directory Codex works in.",
    },
    "add_dir": {
        "type": "array",
        "items": {"type": "string"},
        "description": "More directories Codex may write to, besides the one it works in.",
    },
    "model": {
        "type": "string",
        "description": "Model to use instead of the configured one.",
    },
    "reasoning_effort": {
        "type": "string",
        "description": (
            "How hard Codex thinks, for example low, medium or high, instead of the "
            "configured effort."
        ),
    },
    "config": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Codex settings for this call as key=value, the value in TOML, "
            'for example "model_reasoning_effort=high".'
        ),
    },
    "sandbox": {
        "type": "string",
        "enum": list(_SANDBOX_MODES),
        "description": (
            "What Codex may change: nothing (read-only), files in the directories it works in "
            "(workspace-write), or anything (danger-full-access). Defaults to Codex's own "
            "configuration."
        ),
    },
    "profile": {
        "type": "string",
        "description": "A Codex configuration profile to run with.",
    },
    "ephemeral": {
        "type": "boolean",
        "description": "Do not save the session to disk.",
    },
    "skip_git_repo_check": {
        "type": "boolean",
        "description": "Allow a working directory outside a git repository.",
    },
    "extra_args": {
        "type": "array",
        "items": {"type": "string"},
        "description": "More `codex exec` command-line arguments, one per element.",
    },
    "env": {
        "type": "object",
        "additionalProperties": {"type": "string"},
        "description": "More environment variables for Codex.",
    },
    "timeout_seconds": {
        "type": "integer",
        "minimum": 30,
        "maximum": 3600,
        "description": f"Stop Codex after this many seconds (default {DEFAULT_TIMEOUT}).",
    },
}

# The parameters each tool takes, in the order it lists them. `codex exec resume` does not
# take -C, --sandbox, --add-dir or -p, so `codex-reply` has no `cd`, `sandbox`, `add_dir` or
# `profile`, and refuses them by name where codex's own error would only name the flag.
_TOOL_PARAMS: dict[str, tuple[str, ...]] = {
    "codex": (
        *("prompt", "cd", "add_dir", "model", "reasoning_effort", "config", "sandbox"),
        "profile",
        *("ephemeral", "skip_git_repo_check", "extra_args", "env", "timeout_seconds"),
    ),
    "codex-reply": (
        *("thread_id", "prompt", "model", "reasoning_effort", "config"),
        *("ephemeral", "skip_git_repo_check", "extra_args", "env", "timeout_seconds"),
    ),
}
_REQUIRED: dict[str, tuple[str, ...]] = {
    "codex": ("prompt",),
    "codex-reply": ("thread_id", "prompt"),
}

_DESCRIPTIONS = {
    "codex": (
        "Hand a task to Codex, OpenAI's coding agent, and get back its final answer. Codex "
        "works on its own in a directory: it reads files, runs commands, and edits files if "
        "its sandbox allows. It does not see this conversation, so put what it needs in the "
        "prompt. The answer ends with a [codex] line whose thread_id continues the thread "
        "through codex-reply."
    ),
    "codex-reply": (
        "Send a follow-up to an earlier Codex thread and get back the new final answer. Codex "
        "keeps the thread's earlier turns, but not the directories the first call chose: it "
        "works in its default directory again."
    ),
}

_PARAMS_ENV = "CODEX_CLI_MCP_SLIM_PARAMETERS"

# The optional parameters the tools offer when $CODEX_CLI_MCP_SLIM_PARAMETERS is unset: what
# the calling model decides call by call. The others decide what Codex may do and how it runs,
# and that is for whoever starts the server: a model that is offered such a parameter uses
# it. `sandbox` reaches danger-full-access; `config` sets any configuration key, the sandbox
# mode and the MCP servers codex starts outside its sandbox included; `env` and `extra_args`
# can undo any other setting. `reasoning_effort` is the one configuration key a caller
# decides per call, so it has a parameter of its own.
_DEFAULT_PARAMS = ("cd", "add_dir", "model", "reasoning_effort", "timeout_seconds")


def _enabled_params() -> frozenset[str]:
    """The optional parameters $CODEX_CLI_MCP_SLIM_PARAMETERS turns on, else _DEFAULT_PARAMS.

    The value is a comma-separated list of parameter names, and replaces the default set
    rather than adding to it, so what it says is what the tools offer. Spaces around a name
    are ignored, and an unset or empty value means the default; to offer only the required
    parameters, name one of them (`prompt`). A name no tool takes raises, so a typo does not
    silently hide a parameter. _amain() calls this before serving, so the error appears at
    startup rather than on the first tool listing.
    """
    names = [n.strip() for n in os.environ.get(_PARAMS_ENV, "").split(",") if n.strip()]
    if not names:
        return frozenset(_DEFAULT_PARAMS)
    unknown = [n for n in names if n not in _PARAMS]
    if unknown:
        raise ValueError(
            f"${_PARAMS_ENV} names parameters no tool takes: {', '.join(unknown)} "
            f"(the parameters are {', '.join(_PARAMS)})"
        )
    return frozenset(names)


def _offered_params(tool: str) -> dict[str, dict[str, Any]]:
    """The parameters `tool` lists and accepts.

    The required ones always; the optional ones when they are enabled and the server's own
    command line does not already carry their flag. A parameter whose value would be dropped
    or would only repeat a fixed flag is not offered at all, rather than offered and ignored.
    """
    enabled = _enabled_params()
    offered = {
        name: _PARAMS[name]
        for name in _TOOL_PARAMS[tool]
        if name in _REQUIRED[tool] or (name in enabled and name not in _SERVER_SET)
    }
    if "cd" in offered:
        # The caller cannot see where the server runs, so "the server's working directory"
        # would tell it nothing. `cd` is offered only when -C is not fixed, so that is
        # where codex runs without one.
        description = f"{offered['cd']['description']} Defaults to {os.getcwd()}."
        offered["cd"] = {**offered["cd"], "description": description}
    return offered


def _tool(name: str) -> Tool:
    return Tool(
        name=name,
        description=_DESCRIPTIONS[name],
        inputSchema={
            "type": "object",
            "properties": _offered_params(name),
            "required": list(_REQUIRED[name]),
        },
    )


_BOOL_FIELDS = ("ephemeral", "skip_git_repo_check")
_STR_FIELDS = ("prompt", "thread_id", "cd", "model", "reasoning_effort", "sandbox", "profile")
_STR_ARRAY_FIELDS = ("config", "add_dir", "extra_args")

# Parameter names the deprecated `codex mcp-server` used, mapped to what this server calls
# them. A client migrated from that server is the most likely source of an unknown key, and
# a working directory or thread id it passed under the old name must not be dropped on the
# floor: the call would run in the wrong directory or start a new thread without a word.
_RENAMED_FROM_MCP_SERVER = {
    "cwd": "cd",
    "threadId": "thread_id",
    "conversationId": "thread_id",
}


def _validate_args(args: dict[str, Any], *, tool: str) -> str | None:
    """Return the first schema violation, or None when the arguments are usable.

    The low-level Server advertises `inputSchema` and never applies it, so this walks the
    properties by hand. Checking only that the required keys are present is not enough:
    every value here reaches argv. A parameter the tool takes but does not offer on this
    server is refused with the reason, so the caller does not take the call for one that ran
    with the value it passed.
    """
    offered = _offered_params(tool)
    for key in args:
        if key in offered:
            continue
        if key in _TOOL_PARAMS[tool] and key in _SERVER_SET:
            return f"`{key}` is fixed by this server's command line ({_SERVER_SET[key]})"
        if key in _TOOL_PARAMS[tool]:
            return f"`{key}` is not offered by this server (${_PARAMS_ENV} can enable it)"
        renamed = _RENAMED_FROM_MCP_SERVER.get(key)
        if renamed in _TOOL_PARAMS[tool]:
            return f"unknown parameter `{key}`; this server calls it `{renamed}`"
        return f"unknown parameter `{key}`"
    required = _REQUIRED[tool]
    for key in required:
        # `is None`, not `not in`: an explicit null passes a presence check but then reaches
        # argv as the string "None".
        if args.get(key) is None:
            return f"`{key}` is required"
    for key in _STR_FIELDS:
        value = args.get(key)
        if value is not None and not isinstance(value, str):
            return f"`{key}` must be a string, got {type(value).__name__}"
    for key in required:
        if not args[key]:
            return f"`{key}` must not be empty"
    for key in _BOOL_FIELDS:
        value = args.get(key)
        # An exact type check rather than truthiness: `bool("false")` is True.
        if value is not None and not isinstance(value, bool):
            return f"`{key}` must be a boolean, got {type(value).__name__}"
    for key in _STR_ARRAY_FIELDS:
        value = args.get(key)
        if value is None:
            continue
        # A bare string satisfies `for d in add_dir` and `list(extra_args)` but iterates
        # character by character, so "docs" would expand into four --add-dir flags.
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return f"`{key}` must be an array of strings"
    for item in args.get("config") or []:
        # codex parses `-c key=value`; a bare key would be rejected there with a message
        # that no longer names the parameter the client got wrong.
        if "=" not in item:
            return f"`config` entries must be key=value strings, got {item!r}"
    effort = args.get("reasoning_effort")
    if effort is not None and not re.fullmatch(r"[a-z]+", effort):
        # It becomes `-c model_reasoning_effort=<value>`, which codex parses as TOML, so only
        # a bare word is let through: anything else could carry more than an effort level.
        return f"`reasoning_effort` must be a lowercase word such as high, got {effort!r}"
    sandbox = args.get("sandbox")
    if sandbox is not None and sandbox not in _SANDBOX_MODES:
        return f"`sandbox` must be one of {', '.join(_SANDBOX_MODES)}, got {sandbox!r}"
    env = args.get("env")
    if env is not None and (
        not isinstance(env, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        return "`env` must be an object mapping strings to strings"
    timeout = args.get("timeout_seconds")
    if timeout is not None:
        # bool subclasses int, so it has to be excluded before isinstance would accept it
        if isinstance(timeout, bool) or not isinstance(timeout, int):
            return f"`timeout_seconds` must be an integer, got {type(timeout).__name__}"
        if not 30 <= timeout <= 3600:
            return f"`timeout_seconds` must be between 30 and 3600, got {timeout}"
    return None


def _error_result(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=f"[ERROR] {text}")], is_error=True)


async def _invoke(
    arguments: dict[str, Any] | None,
    *,
    tool: str,
    report_progress: _ReportProgress | None = None,
) -> CallToolResult:
    """The body of both tools, taking a plain dict so callers need no SDK request object."""
    args = dict(arguments or {})
    invalid = _validate_args(args, tool=tool)
    if invalid is not None:
        return _error_result(f"input validation: {invalid}")

    argv = _build_argv(
        thread_id=args.get("thread_id"),
        cd=args.get("cd"),
        model=args.get("model"),
        reasoning_effort=args.get("reasoning_effort"),
        config=args.get("config"),
        sandbox=args.get("sandbox"),
        add_dir=args.get("add_dir"),
        profile=args.get("profile"),
        ephemeral=bool(args.get("ephemeral", False)),
        skip_git_repo_check=bool(args.get("skip_git_repo_check", False)),
        extra_args=args.get("extra_args"),
    )

    result = await _run_codex(
        argv=argv,
        prompt=args["prompt"],
        timeout=int(args.get("timeout_seconds") or DEFAULT_TIMEOUT),
        env_overrides=args.get("env"),
        report_progress=report_progress,
    )
    parsed = _parse_events(result.get("stdout", ""))
    structured: dict[str, Any] | None = None
    if parsed["thread_id"]:
        # The same shape the deprecated `codex mcp-server` returned, so a client that reads
        # structuredContent.threadId keeps working.
        structured = {"threadId": parsed["thread_id"], "content": _response_text(parsed)}
    return CallToolResult(
        content=[TextContent(type="text", text=_format_result(result))],
        structured_content=structured,
        is_error=_run_failed(result),
    )


async def codex(
    arguments: dict[str, Any] | None, *, report_progress: _ReportProgress | None = None
) -> CallToolResult:
    return await _invoke(arguments, tool="codex", report_progress=report_progress)


async def codex_reply(
    arguments: dict[str, Any] | None, *, report_progress: _ReportProgress | None = None
) -> CallToolResult:
    return await _invoke(arguments, tool="codex-reply", report_progress=report_progress)


def _read_only_hint_enabled() -> bool:
    """Whether $CODEX_CLI_MCP_SLIM_READ_ONLY_HINT asks for `readOnlyHint: true` on the tools.

    `1` or `true` turns it on; unset, empty, `0` or `false` leaves it off. Anything else
    raises, so a typo does not silently leave the declaration off. _amain() calls this before
    serving, so the error appears at startup rather than on the first tool listing.

    Claude Code runs adjacent tool calls concurrently only when each declares
    `readOnlyHint: true`, and the hint is off by default because it is stronger than what
    these tools do: `codex` can write inside its sandbox.
    """
    raw = os.environ.get(_READ_ONLY_HINT_ENV, "").strip().lower()
    if raw in ("", "0", "false"):
        return False
    if raw in ("1", "true"):
        return True
    raise ValueError(f"${_READ_ONLY_HINT_ENV} must be 1, true, 0 or false, not {raw!r}")


async def on_list_tools(
    ctx: ServerRequestContext, params: PaginatedRequestParams | None
) -> ListToolsResult:
    tools = [_tool("codex"), _tool("codex-reply")]
    if _read_only_hint_enabled():
        # Every tool, not just `codex`: the client groups consecutive concurrency-safe calls
        # into one run, so a `codex` call next to a `codex-reply` call that lacks the hint
        # would still run one after the other.
        annotations = ToolAnnotations(read_only_hint=True)
        tools = [tool.model_copy(update={"annotations": annotations}) for tool in tools]
    return ListToolsResult(tools=tools)


async def on_call_tool(
    ctx: ServerRequestContext | None, params: CallToolRequestParams
) -> CallToolResult:
    # An escaping exception would become a JSON-RPC error, which clients treat as a transport
    # failure rather than as something to show the model. CancelledError derives from
    # BaseException, so peer cancellation still propagates and _run_codex's killpg still runs.
    # The session is scoped to this request, so its progress goes out against this call's
    # token. Tests and direct callers pass no context; such a call simply sends no progress.
    report_progress = ctx.session.report_progress if ctx is not None else None
    try:
        if params.name == "codex":
            return await codex(params.arguments, report_progress=report_progress)
        if params.name == "codex-reply":
            return await codex_reply(params.arguments, report_progress=report_progress)
        return _error_result(f"unknown tool: {params.name}")
    except Exception as exc:
        logger.exception("%s failed", params.name)
        return _error_result(f"{type(exc).__name__}: {exc}")


server: Server = Server(
    _PKG_NAME,
    version=_pkg_version(_PKG_NAME),
    on_list_tools=on_list_tools,
    on_call_tool=on_call_tool,
)
# v2 attaches an OpenTelemetryMiddleware by default. It is a no-op without an exporter, but
# it puts a tracing layer on the path of every request and reads OTEL_* environment
# variables in-process. This file is meant to be the whole story, so the layer is dropped
# rather than left implicit; delete this line to get the SDK default back.
server.middleware.clear()


async def _amain() -> None:
    logging.basicConfig(
        level=os.environ.get("CODEX_CLI_MCP_SLIM_LOG_LEVEL", "INFO"),
        format="[codex-cli-mcp-slim] %(levelname)s %(message)s",
    )
    if SERVER_ARGS:
        logger.info("server-level codex exec flags: %s", SERVER_ARGS)
    for name in _TOOL_PARAMS:
        logger.info("%s offers: %s", name, ", ".join(_offered_params(name)))
    if _read_only_hint_enabled():
        logger.info("declaring readOnlyHint=true on every tool (%s)", _READ_ONLY_HINT_ENV)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


_USAGE = """\
usage: codex-cli-mcp-slim [CODEX_EXEC_FLAGS...]

Start the MCP server on stdio. Every argument is placed right after `codex exec`
on every tool call (for example: -c model_reasoning_effort=high -C /srv/scratch).
$CODEX_CLI_MCP_SLIM_PARAMETERS chooses the parameters the tools offer (see the README).
"""


def main() -> None:
    # Everything on the server's own command line is handed to codex exec, verbatim, on
    # every call. The two exceptions exist only so that a person who runs the command by
    # hand to see what it is does not start a stdio server waiting on a terminal.
    if sys.argv[1:] in (["--help"], ["-h"]):
        print(_USAGE, end="")
        return
    if sys.argv[1:] == ["--version"]:
        print(f"{_PKG_NAME} {_pkg_version(_PKG_NAME)}")
        return
    _set_server_args(sys.argv[1:])
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
