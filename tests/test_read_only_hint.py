"""The opt-in `readOnlyHint` declaration on the listed tools.

Claude Code runs adjacent MCP tool calls concurrently only when each tool declares
`readOnlyHint: true`. The declaration is stronger than what `codex` does, so the server
makes it only when `$CODEX_CLI_MCP_SLIM_READ_ONLY_HINT` asks for it, and otherwise lists
exactly the tools it always has.
"""

import pytest
from conftest import list_tools_over_stdio, start_over_stdio_without_input

from codex_cli_mcp_slim import server

ENV = "CODEX_CLI_MCP_SLIM_READ_ONLY_HINT"


def _wire(tool):
    return tool.model_dump(by_alias=True, exclude_none=True)


async def test_unset_lists_the_tools_without_annotations(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    listed = await server.on_list_tools(None, None)
    assert [tool.name for tool in listed.tools] == ["codex", "codex-reply"]
    assert all("annotations" not in _wire(tool) for tool in listed.tools)


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
async def test_enabled_declares_read_only_on_codex_and_codex_reply(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    listed = await server.on_list_tools(None, None)
    assert [tool.name for tool in listed.tools] == ["codex", "codex-reply"]
    # Only readOnlyHint is declared: destructiveHint and idempotentHint mean nothing next to
    # it, and openWorldHint is about something else.
    assert [_wire(tool)["annotations"] for tool in listed.tools] == [{"readOnlyHint": True}] * 2


@pytest.mark.parametrize("value", ["", "0", "false"])
async def test_disabled_values_list_the_tools_without_annotations(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    listed = await server.on_list_tools(None, None)
    assert all(tool.annotations is None for tool in listed.tools)


async def test_enabled_changes_nothing_but_the_annotation(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    original = (await server.on_list_tools(None, None)).tools
    monkeypatch.setenv(ENV, "1")
    listed = await server.on_list_tools(None, None)
    for tool, before in zip(listed.tools, original, strict=True):
        assert {k: v for k, v in _wire(tool).items() if k != "annotations"} == _wire(before)


async def test_enabled_also_covers_a_schema_narrowed_by_server_level_flags(monkeypatch):
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(server, "SERVER_ARGS", server.SERVER_ARGS)
    monkeypatch.setattr(server, "_SERVER_SET", server._SERVER_SET)
    server._set_server_args(["-C", "/srv"])
    listed = await server.on_list_tools(None, None)
    assert "cd" not in listed.tools[0].input_schema["properties"]
    assert [tool.annotations.read_only_hint for tool in listed.tools] == [True, True]


@pytest.mark.parametrize("value", ["yes", "2", "on", "tru"])
def test_an_unrecognised_value_is_an_error_not_off(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    with pytest.raises(ValueError, match=ENV):
        server._read_only_hint_enabled()


def test_over_stdio_the_hint_reaches_the_client_only_when_asked_for():
    asked = list_tools_over_stdio({ENV: "1"})
    assert {t["name"]: t["annotations"] for t in asked} == {
        "codex": {"readOnlyHint": True},
        "codex-reply": {"readOnlyHint": True},
    }
    default = list_tools_over_stdio()
    assert [t["name"] for t in default] == ["codex", "codex-reply"]
    assert all("annotations" not in t for t in default)


def test_over_stdio_an_unrecognised_value_stops_the_server_at_startup():
    # The documented failure is that the process exits, not that tools/list fails later.
    done = start_over_stdio_without_input({ENV: "yes"})
    assert done.returncode != 0
    assert ENV in done.stderr
