"""Which parameters the tools offer, and what happens to a call that passes one they do not.

A tool lists its required parameters, plus the optional ones that are enabled
(`_DEFAULT_PARAMS`, or `$CODEX_CLI_MCP_SLIM_PARAMETERS`) and whose flag the server's own
command line does not already carry. A parameter the tool does not list is refused by name,
never dropped: a call that ran without a value it passed would look like one that used it.
"""

import pytest
from conftest import list_tools_over_stdio, start_over_stdio_without_input

from codex_cli_mcp_slim import server

ENV = "CODEX_CLI_MCP_SLIM_PARAMETERS"
EVERY_PARAMETER = ",".join(server._PARAMS)


@pytest.fixture(autouse=True)
def default_server(monkeypatch):
    """No parameter variable and no server-level flags, restored after each test."""
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(server, "SERVER_ARGS", [])
    monkeypatch.setattr(server, "_SERVER_SET", {})


@pytest.fixture
def codex_runs(monkeypatch):
    """Replace _run_codex with a stub; the list it returns holds every argv it was handed."""
    seen = []

    async def fake_run(**kwargs):
        seen.append(kwargs["argv"])
        stdout = '{"type": "thread.started", "thread_id": "t"}\n'
        return {"ok": True, "returncode": 0, "stdout": stdout, "stderr": "", "argv": []}

    monkeypatch.setattr(server, "_run_codex", fake_run)
    return seen


async def _listed():
    listed = await server.on_list_tools(None, None)
    return {tool.name: tool.input_schema for tool in listed.tools}


# Without the variable


async def test_by_default_the_tools_offer_what_a_caller_decides_per_call():
    schemas = await _listed()
    assert list(schemas["codex"]["properties"]) == [
        *("prompt", "cd", "add_dir", "model", "reasoning_effort", "timeout_seconds"),
    ]
    assert list(schemas["codex-reply"]["properties"]) == [
        *("thread_id", "prompt", "model", "reasoning_effort", "timeout_seconds"),
    ]
    assert schemas["codex"]["required"] == ["prompt"]
    assert schemas["codex-reply"]["required"] == ["thread_id", "prompt"]


@pytest.mark.parametrize(
    ("param", "value"),
    [
        ("sandbox", "danger-full-access"),
        # Any configuration key: the sandbox mode, or a command codex starts as an MCP server.
        ("config", ['sandbox_mode="danger-full-access"']),
        ("profile", "p"),
        ("ephemeral", True),
        ("skip_git_repo_check", True),
        ("extra_args", ["--dangerously-bypass-approvals-and-sandbox"]),
        ("env", {"CODEX_HOME": "/elsewhere"}),
    ],
)
async def test_by_default_a_parameter_that_changes_what_codex_may_do_is_refused(
    codex_runs, param, value
):
    result = await server.codex({"prompt": "p", param: value})
    assert result.is_error is True
    assert result.content[0].text == (
        f"[ERROR] input validation: `{param}` is not offered by this server (${ENV} can enable it)"
    )
    assert codex_runs == []


async def test_an_empty_variable_means_the_default(monkeypatch):
    default = await _listed()
    monkeypatch.setenv(ENV, " ")
    assert await _listed() == default


async def test_cd_names_the_directory_codex_runs_in_without_it(monkeypatch, tmp_path):
    # "The server's working directory" would tell the caller nothing.
    monkeypatch.chdir(tmp_path)
    description = (await _listed())["codex"]["properties"]["cd"]["description"]
    assert description.endswith(f"Defaults to {tmp_path}.")


# With $CODEX_CLI_MCP_SLIM_PARAMETERS


async def test_the_variable_replaces_the_default_set(monkeypatch, codex_runs):
    monkeypatch.setenv(ENV, " model , sandbox ")
    schemas = await _listed()
    assert list(schemas["codex"]["properties"]) == ["prompt", "model", "sandbox"]
    assert list(schemas["codex-reply"]["properties"]) == ["thread_id", "prompt", "model"]

    refused = await server.codex({"prompt": "p", "cd": "/repo"})
    assert "`cd` is not offered by this server" in refused.content[0].text
    ran = await server.codex({"prompt": "p", "sandbox": "read-only"})
    assert ran.is_error is False
    assert codex_runs == [[server.CODEX_CMD, "exec", "--sandbox", "read-only", "--json", "-"]]


async def test_naming_a_required_parameter_offers_only_the_required_ones(monkeypatch):
    monkeypatch.setenv(ENV, "prompt")
    schemas = await _listed()
    assert list(schemas["codex"]["properties"]) == ["prompt"]
    assert list(schemas["codex-reply"]["properties"]) == ["thread_id", "prompt"]


async def test_enabling_a_parameter_a_tool_does_not_take_leaves_that_tool_alone(monkeypatch):
    # `codex exec resume` takes no -C, so codex-reply has no `cd` to offer.
    monkeypatch.setenv(ENV, "cd")
    assert "cd" not in (await _listed())["codex-reply"]["properties"]
    result = await server.codex_reply({"thread_id": "t", "prompt": "p", "cd": "/repo"})
    assert result.content[0].text == "[ERROR] input validation: unknown parameter `cd`"


def test_an_unknown_name_is_an_error_not_a_hidden_parameter(monkeypatch):
    monkeypatch.setenv(ENV, "model,sandbx")
    with pytest.raises(ValueError, match=r"CODEX_CLI_MCP_SLIM_PARAMETERS .* sandbx"):
        server._enabled_params()


def test_over_stdio_an_unknown_name_stops_the_server_at_startup():
    done = start_over_stdio_without_input({ENV: "sandbx"})
    assert done.returncode != 0
    assert ENV in done.stderr


# Flags on the server's own command line


@pytest.mark.parametrize(
    ("server_args", "param"),
    [
        (["-C", "/srv"], "cd"),
        (["--cd", "/srv"], "cd"),
        (["--cd=/srv"], "cd"),
        (["-C/srv"], "cd"),
        (["-C=/srv"], "cd"),
        (["-m", "a"], "model"),
        (["--model=a"], "model"),
        (["-ma"], "model"),
        (["-s", "read-only"], "sandbox"),
        (["--sandbox=read-only"], "sandbox"),
        (["-p", "a"], "profile"),
        (["--profile", "a"], "profile"),
        (["--ephemeral"], "ephemeral"),
        (["--skip-git-repo-check"], "skip_git_repo_check"),
    ],
)
async def test_a_parameter_the_server_command_line_sets_is_not_offered(
    monkeypatch, server_args, param
):
    # codex exits 2 on a second -C, -m, -s, -p, --ephemeral or --skip-git-repo-check, and
    # whoever started the server fixed the value, so neither tool offers the parameter.
    monkeypatch.setenv(ENV, EVERY_PARAMETER)
    server._set_server_args(server_args)
    for schema in (await _listed()).values():
        assert param not in schema["properties"]


async def test_a_call_passing_a_parameter_the_server_sets_is_refused_with_the_flag(
    monkeypatch, codex_runs
):
    server._set_server_args(["-c", "k=v", "-C", "/my dir"])
    result = await server.codex({"prompt": "p", "cd": "/other"})
    assert result.content[0].text == (
        "[ERROR] input validation: `cd` is fixed by this server's command line (-C '/my dir')"
    )
    monkeypatch.setenv(ENV, EVERY_PARAMETER)
    server._set_server_args(["-m", "a"])
    result = await server.codex_reply({"thread_id": "t", "prompt": "p", "model": "b"})
    assert "`model` is fixed by this server's command line (-m a)" in result.content[0].text
    assert codex_runs == []


@pytest.mark.parametrize(
    "server_args",
    [
        ["-c", "-model=1"],  # the value of -c, not the model flag
        ["--", "-m"],  # past the end of the flags
        ["-c", "model_reasoning_effort=high"],  # -c is not -C
    ],
)
async def test_a_value_or_a_token_after_double_dash_does_not_count_as_a_flag(server_args):
    server._set_server_args(server_args)
    assert {"cd", "model"} <= set((await _listed())["codex"]["properties"])


def test_over_stdio_the_variable_and_the_command_line_shape_what_the_client_sees():
    tools = list_tools_over_stdio({ENV: "cd,add_dir,sandbox"}, args=["-C", "/srv"])
    assert {t["name"]: list(t["inputSchema"]["properties"]) for t in tools} == {
        "codex": ["prompt", "add_dir", "sandbox"],
        "codex-reply": ["thread_id", "prompt"],
    }
