"""Helpers shared by the test modules that start the server the way a client does."""

import json
import os
import subprocess
import sys
import threading

ENV_PREFIX = "CODEX_CLI_MCP_SLIM_"


def list_tools_over_stdio(env=None, args=()):
    """Start the server as a client would and return the `tools` of a tools/list reply.

    `env` sets the server's own variables (CODEX_CLI_MCP_SLIM_*) on top of an environment
    from which every one of them has been removed; `args` is the server's command line.
    """
    child_env = {k: v for k, v in os.environ.items() if not k.startswith(ENV_PREFIX)}
    child_env.update(env or {})
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    # Read the reply before closing stdin: the server stops serving at end of input, and a
    # client that has sent everything and hung up can lose the last reply.
    proc = subprocess.Popen(
        [sys.executable, "-m", "codex_cli_mcp_slim.server", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=child_env,
    )
    # A server that never answers must fail the test, not hang the run.
    watchdog = threading.Timer(60, proc.kill)
    watchdog.start()
    try:
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        for line in proc.stdout:
            reply = json.loads(line)
            if reply.get("id") == 2:
                return reply["result"]["tools"]
        raise AssertionError("the server closed stdout without answering tools/list")
    finally:
        watchdog.cancel()
        proc.stdin.close()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def start_over_stdio_without_input(env):
    """Start the server with `env` on top and no client input; return the finished process."""
    child_env = {k: v for k, v in os.environ.items() if not k.startswith(ENV_PREFIX)}
    child_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "codex_cli_mcp_slim.server"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=child_env,
        timeout=60,
    )
