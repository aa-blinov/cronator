"""Stateless tests for the MCP server (app/mcp_server.py).

No database, no HTTP server: the tool registry, the value-trimming helpers
and the auth middleware's rejection paths. The end-to-end behavior over
HTTP (auth, role checks, the create/run/logs loop) lives in
tests/stateful/test_mcp_server.py.
"""

import base64

import pytest

EXPECTED_TOOLS = {
    "list_scripts",
    "get_script",
    "list_script_templates",
    "list_executions",
    "get_execution",
    "health",
    "wait_for_execution",
    "diagnostics",
    "execution_stats",
    "list_script_versions",
    "create_script",
    "update_script",
    "run_script",
    "cancel_execution",
    "set_script_enabled",
    "revert_script",
    "delete_script",
}
READ_TOOLS = {
    "list_scripts",
    "get_script",
    "list_script_templates",
    "list_executions",
    "get_execution",
    "health",
    "wait_for_execution",
    "diagnostics",
    "execution_stats",
    "list_script_versions",
}


@pytest.mark.asyncio
async def test_mcp_tool_registry():
    from app.mcp_server import mcp_server

    tools = await mcp_server.list_tools()
    names = {tool.name for tool in tools}

    assert names == EXPECTED_TOOLS, (
        f"tool registry drifted: missing={EXPECTED_TOOLS - names}, extra={names - EXPECTED_TOOLS}"
    )

    by_name = {tool.name: tool for tool in tools}
    for name in READ_TOOLS:
        annotations = by_name[name].annotations
        assert annotations is not None and annotations.read_only_hint is True, (
            f"{name} must be annotated read-only"
        )
    for name in EXPECTED_TOOLS - READ_TOOLS:
        annotations = by_name[name].annotations
        assert annotations is not None and annotations.read_only_hint is not True, (
            f"{name} mutates state and must not be annotated read-only"
        )


@pytest.mark.asyncio
async def test_mcp_create_script_defaults_to_disabled():
    """An agent-created script must not land on the schedule by surprise —
    the same lesson as the editor's Run Test auto-save (see CHANGELOG)."""
    from app.mcp_server import mcp_server

    tools = {tool.name: tool for tool in await mcp_server.list_tools()}
    schema = tools["create_script"].input_schema
    assert schema["properties"]["enabled"]["default"] is False
    assert set(schema["required"]) >= {"name", "content"}


@pytest.mark.asyncio
async def test_mcp_authenticate_rejects_missing_and_garbage_without_db():
    """Header shapes that can be rejected before any DB lookup."""
    from app.mcp_server import _authenticate

    assert await _authenticate({"headers": []}) is None
    assert await _authenticate({"headers": [(b"authorization", b"Token abc")]}) is None
    # Bearer values without the ctk_ prefix short-circuit in verify_token.
    assert await _authenticate({"headers": [(b"authorization", b"Bearer not-a-token")]}) is None
    # Malformed Basic payloads.
    assert await _authenticate({"headers": [(b"authorization", b"Basic !!!not-base64!!!")]}) is None
    no_colon = base64.b64encode(b"usernameonly").decode()
    assert (
        await _authenticate({"headers": [(b"authorization", f"Basic {no_colon}".encode())]}) is None
    )


def _echo_app(calls):
    async def app(scope, receive, send):
        calls.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"inner"})

    return app


async def _call_asgi(app, scope):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


@pytest.mark.asyncio
async def test_mcp_auth_middleware_passes_non_mcp_paths_through():
    """The sub-app is mounted at "/" as a catch-all; the guard must not
    start demanding credentials for the app's ordinary pages."""
    from app.mcp_server import McpAuthMiddleware

    calls = []
    wrapped = McpAuthMiddleware(_echo_app(calls))
    sent = await _call_asgi(wrapped, {"type": "http", "path": "/scripts", "headers": []})

    assert len(calls) == 1, "non-/mcp request must reach the inner app untouched"
    assert sent[0]["status"] == 200


@pytest.mark.asyncio
async def test_mcp_auth_middleware_rejects_unauthenticated_mcp_request():
    from app.mcp_server import McpAuthMiddleware

    calls = []
    wrapped = McpAuthMiddleware(_echo_app(calls))
    sent = await _call_asgi(wrapped, {"type": "http", "path": "/mcp", "headers": []})

    assert calls == [], "unauthenticated /mcp request must not reach the inner app"
    assert sent[0]["status"] == 401


def test_mcp_env_var_keys_never_include_values():
    from app.mcp_server import _env_var_keys

    assert _env_var_keys("API_KEY=secret\nEMPTY=\n# comment\nPLAIN\nSPACED = value\n") == [
        "API_KEY",
        "EMPTY",
        "SPACED",
    ]
    assert _env_var_keys("") == []
    assert _env_var_keys(None) == []


def test_mcp_truncate_tail_keeps_the_end_and_says_so():
    from app.mcp_server import _truncate_tail

    assert _truncate_tail("short") == "short"
    assert _truncate_tail(None) == ""
    truncated = _truncate_tail("x" * 100, limit=10)
    assert truncated.endswith("x" * 10)
    assert "truncated: showing the last 10 of 100 chars" in truncated
