"""Stateful tests for the MCP endpoint (/mcp).

These go through real HTTP and real credential checking: the test_client
fixture's dependency_overrides do not apply to McpAuthMiddleware (an ASGI
guard, not a FastAPI dependency), so every request here carries genuine
Basic/Bearer credentials for users created in the test database — the
same situation as a real MCP client. The app's lifespan does not run
under ASGITransport, so the MCP session manager is entered explicitly
(the unit tests' equivalent of app.main's lifespan doing it).
"""

import asyncio
import base64
import json

import pytest_asyncio

TERMINAL_STATUSES = {"success", "failed", "cancelled", "timeout", "skipped"}


@pytest_asyncio.fixture
async def mcp_session(test_client):
    """Give this test's event loop a runnable MCP session manager.

    StreamableHTTPSessionManager.run() may only be called once per
    manager instance, and each test runs on a fresh event loop — so the
    fixture builds a fresh MCP sub-app (which creates a fresh manager on
    the same MCPServer, tools intact), swaps it into the "/" mount for
    the duration of the test, and runs that manager. Production never
    does this: app.main builds once and its lifespan runs the manager
    once for the process's life.
    """
    from starlette.routing import Mount

    from app.main import app as fastapi_app
    from app.mcp_server import build_mcp_app, mcp_server

    # Starlette stores Mount("/").path as "" (trailing slash stripped).
    mount = next(
        (
            route
            for route in fastapi_app.router.routes
            if isinstance(route, Mount) and route.path == ""
        ),
        None,
    )
    assert mount is not None, "root mount not found — did app.main stop mounting the MCP app?"
    original_app = mount.app
    mount.app = build_mcp_app()
    manager_run = mcp_server.session_manager.run()
    await manager_run.__aenter__()
    try:
        yield test_client
    finally:
        mount.app = original_app
        try:
            await manager_run.__aexit__(None, None, None)
        except RuntimeError:
            # anyio cancel scopes must exit in the task that entered them,
            # but pytest-asyncio tears async fixtures down in a different
            # task. The manager is rebuilt per test and dies with this
            # test's event loop anyway, so a failed exit here is inert —
            # the same dangling-task situation the executor cleanup
            # fixture in conftest.py already absorbs.
            pass


@pytest_asyncio.fixture
async def mcp_admin():
    from app.services.user_service import create_user

    await create_user("mcp_admin", "mcp-admin-password", role="admin")
    return "Basic " + base64.b64encode(b"mcp_admin:mcp-admin-password").decode()


@pytest_asyncio.fixture
async def mcp_viewer():
    from app.services.user_service import create_user

    await create_user("mcp_viewer", "mcp-viewer-password", role="viewer")
    return "Basic " + base64.b64encode(b"mcp_viewer:mcp-viewer-password").decode()


def _rpc_payload(request_id, method, params=None):
    payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


async def _call(test_client, auth, request_id, name, arguments):
    """tools/call → (is_error, parsed). Tool errors are HTTP 200 + isError."""
    response = await test_client.post(
        "/mcp",
        json=_rpc_payload(request_id, "tools/call", {"name": name, "arguments": arguments}),
        headers={"Authorization": auth},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = text
    return result.get("isError", False), parsed


async def _initialize(test_client, auth):
    response = await test_client.post(
        "/mcp",
        json=_rpc_payload(
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        ),
        headers={"Authorization": auth},
    )
    assert response.status_code == 200, response.text
    await test_client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={"Authorization": auth},
    )
    return response.json()["result"]


async def _poll_execution(test_client, auth, execution_id, request_id=900):
    """Poll get_execution until a terminal status — never a flat sleep."""
    for _ in range(240):
        is_error, execution = await _call(
            test_client, auth, request_id, "get_execution", {"execution_id": execution_id}
        )
        assert not is_error, execution
        if execution["status"] in TERMINAL_STATUSES:
            return execution
        await asyncio.sleep(0.5)
    raise AssertionError(f"execution {execution_id} never reached a terminal status")


async def test_mcp_requires_authentication(test_client, mcp_session):
    """No/invalid credentials → 401 before any tool runs."""
    initialize = _rpc_payload(
        1,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "p", "version": "0"},
        },
    )

    # Empty Authorization overrides the fixture's default test header.
    response = await test_client.post("/mcp", json=initialize, headers={"Authorization": ""})
    assert response.status_code == 401

    wrong = "Basic " + base64.b64encode(b"mcp_admin:wrong-password").decode()
    response = await test_client.post("/mcp", json=initialize, headers={"Authorization": wrong})
    assert response.status_code == 401


async def test_mcp_initialize_and_tool_list(test_client, mcp_session, mcp_admin):
    from app import __version__

    result = await _initialize(test_client, mcp_admin)
    assert result["serverInfo"] == {"name": "cronator", "version": __version__}

    response = await test_client.post(
        "/mcp",
        json=_rpc_payload(2, "tools/list", {}),
        headers={"Authorization": mcp_admin},
    )
    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names == {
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


async def test_mcp_health_tool(test_client, mcp_session, mcp_admin):
    from app import __version__

    is_error, health = await _call(test_client, mcp_admin, 3, "health", {})
    assert not is_error, health
    assert health["version"] == __version__
    assert health["database"] == "healthy"
    assert health["tools"] == 17
    # The scheduler is not started under ASGITransport (no lifespan), so
    # the tool must report degraded rather than pretend otherwise.
    assert health["status"] == "degraded"
    assert health["scheduler"]["status"] == "stopped"


async def test_mcp_viewer_can_read_but_not_mutate(
    test_client, mcp_session, mcp_admin, mcp_viewer, script_factory
):
    await script_factory(name="mcp-viewer-visible")

    is_error, listed = await _call(test_client, mcp_viewer, 4, "list_scripts", {})
    assert not is_error, listed
    assert any(item["name"] == "mcp-viewer-visible" for item in listed["items"])

    is_error, payload = await _call(
        test_client,
        mcp_viewer,
        5,
        "create_script",
        {"name": "mcp-viewer-script", "content": "print('nope')\n"},
    )
    assert is_error
    assert "Admin privileges required" in payload

    is_error, payload = await _call(test_client, mcp_viewer, 6, "run_script", {"script_id": 1})
    assert is_error
    assert "Admin privileges required" in payload


async def test_mcp_agent_loop_create_run_logs_update_delete(
    test_client, mcp_session, mcp_admin, tmp_path, monkeypatch
):
    """The full agentic loop: create → run → read logs → update → rerun → delete."""
    from app.api import scripts as scripts_api

    # The create endpoint writes the script file under settings.scripts_dir;
    # keep the test's files out of the repo checkout.
    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")

    script_id = None
    try:
        is_error, created = await _call(
            test_client,
            mcp_admin,
            10,
            "create_script",
            {
                "name": "mcp-loop-script",
                "content": "print('hello from the mcp loop')\n",
                "cron_expression": "0 * * * *",
                "enabled": False,
                "environment_vars": "LOOP_SECRET=do-not-leak-me\nOTHER=1\n",
            },
        )
        assert not is_error, created
        script_id = created["id"]
        assert created["enabled"] is False, "agent-created scripts start disabled"
        assert created["environment_vars_keys"] == ["LOOP_SECRET", "OTHER"]
        assert "do-not-leak-me" not in json.dumps(created), (
            "env values must never reach tool output"
        )
        assert "content" not in created, "list-style summaries omit the source"

        is_error, run = await _call(
            test_client, mcp_admin, 11, "run_script", {"script_id": script_id}
        )
        assert not is_error, run
        assert run["triggered_by"] == "mcp:mcp_admin"

        execution = await _poll_execution(test_client, mcp_admin, run["execution_id"])
        assert execution["status"] == "success", execution
        assert "hello from the mcp loop" in execution["stdout"]

        # get_script includes the source but still never the env values.
        is_error, fetched = await _call(
            test_client, mcp_admin, 12, "get_script", {"script_id": script_id}
        )
        assert not is_error, fetched
        assert "hello from the mcp loop" in fetched["content"]
        assert "do-not-leak-me" not in json.dumps(fetched)
        assert fetched["environment_vars_keys"] == ["LOOP_SECRET", "OTHER"]

        # Update the source, rerun, and confirm the new output.
        is_error, updated = await _call(
            test_client,
            mcp_admin,
            13,
            "update_script",
            {
                "script_id": script_id,
                "content": "print('second version output')\n",
                "change_summary": "mcp loop update",
            },
        )
        assert not is_error, updated

        is_error, run2 = await _call(
            test_client, mcp_admin, 14, "run_script", {"script_id": script_id}
        )
        assert not is_error, run2
        execution2 = await _poll_execution(test_client, mcp_admin, run2["execution_id"])
        assert execution2["status"] == "success", execution2
        assert "second version output" in execution2["stdout"]

        # Explicit enable is idempotent (unlike the REST toggle).
        is_error, enabled = await _call(
            test_client,
            mcp_admin,
            15,
            "set_script_enabled",
            {"script_id": script_id, "enabled": True},
        )
        assert not is_error and enabled["changed"] is True
        is_error, enabled_again = await _call(
            test_client,
            mcp_admin,
            16,
            "set_script_enabled",
            {"script_id": script_id, "enabled": True},
        )
        assert not is_error and enabled_again["changed"] is False
    finally:
        if script_id is not None:
            await _call(test_client, mcp_admin, 17, "delete_script", {"script_id": script_id})

    is_error, listed = await _call(
        test_client, mcp_admin, 18, "list_scripts", {"search": "mcp-loop-script"}
    )
    assert not is_error
    assert listed["total"] == 0


async def test_mcp_run_and_cancel(test_client, mcp_session, mcp_admin, tmp_path, monkeypatch):
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")

    is_error, created = await _call(
        test_client,
        mcp_admin,
        20,
        "create_script",
        {"name": "mcp-slow-script", "content": "import time\ntime.sleep(60)\nprint('done')\n"},
    )
    assert not is_error, created
    script_id = created["id"]
    try:
        is_error, run = await _call(
            test_client, mcp_admin, 21, "run_script", {"script_id": script_id}
        )
        assert not is_error, run

        is_error, cancelled = await _call(
            test_client, mcp_admin, 22, "cancel_execution", {"execution_id": run["execution_id"]}
        )
        assert not is_error, cancelled

        execution = await _poll_execution(test_client, mcp_admin, run["execution_id"])
        assert execution["status"] == "cancelled", execution

        # Cancelling a finished execution is a tool error, not a silent no-op.
        is_error, payload = await _call(
            test_client, mcp_admin, 23, "cancel_execution", {"execution_id": run["execution_id"]}
        )
        assert is_error
        assert "not running" in payload
    finally:
        await _call(test_client, mcp_admin, 24, "delete_script", {"script_id": script_id})


async def test_mcp_validation_and_missing_script_errors(test_client, mcp_session, mcp_admin):
    is_error, payload = await _call(
        test_client,
        mcp_admin,
        30,
        "create_script",
        {"name": "mcp-bad-cron", "content": "print(1)\n", "cron_expression": "not a cron"},
    )
    assert is_error
    assert "Invalid script" in payload

    # ToolError surfaces as "Error executing tool <name>: <message>".
    is_error, payload = await _call(test_client, mcp_admin, 31, "run_script", {"script_id": 424242})
    assert is_error
    assert "Script not found" in payload

    is_error, payload = await _call(test_client, mcp_admin, 32, "get_script", {"script_id": 424242})
    assert is_error
    assert "Script not found" in payload


async def test_mcp_bearer_token_acts_as_admin(test_client, mcp_session, script_factory):
    from app.services.api_token_service import create_token

    _, plain = await create_token("mcp-test-token", created_by="test")
    auth = f"Bearer {plain}"
    script = await script_factory(name="mcp-token-script", enabled=True)

    is_error, result = await _call(
        test_client, auth, 40, "set_script_enabled", {"script_id": script.id, "enabled": False}
    )
    assert not is_error, result
    assert result["changed"] is True

    # A revoked/unknown token is indistinguishable from a missing one.
    raw = await test_client.post(
        "/mcp",
        json=_rpc_payload(41, "tools/list", {}),
        headers={"Authorization": "Bearer ctk_revoked-or-never-existed"},
    )
    assert raw.status_code == 401


async def test_mcp_readonly_token_reads_but_cannot_mutate(test_client, mcp_session):
    """A read-only scoped token authenticates for read tools and is
    refused by require_admin inside the mutating ones."""
    from app.services.api_token_service import create_token

    _, plain = await create_token("mcp-ro-monitor", created_by="test", mode="read-only")
    auth = f"Bearer {plain}"

    is_error, listed = await _call(test_client, auth, 42, "list_scripts", {})
    assert not is_error, listed

    is_error, payload = await _call(
        test_client,
        auth,
        43,
        "create_script",
        {"name": "ro-must-fail", "content": "print(1)\n"},
    )
    assert is_error
    assert "Admin privileges required" in payload


async def test_mcp_wait_for_execution(test_client, mcp_session, mcp_admin, tmp_path, monkeypatch):
    """wait_for_execution returns the finished run in one call, and reports
    wait_timed_out instead of raising when the budget expires."""
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")

    is_error, created = await _call(
        test_client,
        mcp_admin,
        50,
        "create_script",
        {"name": "mcp-wait-script", "content": "print('waited for it')\n"},
    )
    assert not is_error, created
    try:
        is_error, run = await _call(
            test_client, mcp_admin, 51, "run_script", {"script_id": created["id"]}
        )
        assert not is_error, run

        is_error, finished = await _call(
            test_client,
            mcp_admin,
            52,
            "wait_for_execution",
            {"execution_id": run["execution_id"], "timeout_seconds": 120},
        )
        assert not is_error, finished
        assert finished["status"] == "success", finished
        assert finished["wait_timed_out"] is False
        assert "waited for it" in finished["stdout"]
    finally:
        await _call(test_client, mcp_admin, 53, "delete_script", {"script_id": created["id"]})

    is_error, payload = await _call(
        test_client,
        mcp_admin,
        54,
        "wait_for_execution",
        {"execution_id": 424242, "timeout_seconds": 1},
    )
    assert is_error
    assert "Execution not found" in payload


async def test_mcp_wait_timeout_then_cancel(
    test_client, mcp_session, mcp_admin, tmp_path, monkeypatch
):
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")

    is_error, created = await _call(
        test_client,
        mcp_admin,
        60,
        "create_script",
        {"name": "mcp-wait-slow", "content": "import time\ntime.sleep(60)\n"},
    )
    assert not is_error, created
    try:
        is_error, run = await _call(
            test_client, mcp_admin, 61, "run_script", {"script_id": created["id"]}
        )
        assert not is_error, run

        is_error, pending = await _call(
            test_client,
            mcp_admin,
            62,
            "wait_for_execution",
            {"execution_id": run["execution_id"], "timeout_seconds": 1},
        )
        assert not is_error, pending
        assert pending["wait_timed_out"] is True
        assert pending["status"] in ("pending", "running")

        is_error, cancelled = await _call(
            test_client, mcp_admin, 63, "cancel_execution", {"execution_id": run["execution_id"]}
        )
        assert not is_error, cancelled

        is_error, finished = await _call(
            test_client,
            mcp_admin,
            64,
            "wait_for_execution",
            {"execution_id": run["execution_id"], "timeout_seconds": 60},
        )
        assert not is_error, finished
        assert finished["status"] == "cancelled", finished
        assert finished["wait_timed_out"] is False
    finally:
        await _call(test_client, mcp_admin, 65, "delete_script", {"script_id": created["id"]})


async def test_mcp_diagnostics_and_execution_stats(
    test_client, mcp_session, mcp_admin, script_factory, execution_factory
):
    script = await script_factory(name="mcp-stats-script")
    await execution_factory(script_id=script.id, status="success")
    await execution_factory(script_id=script.id, status="success")
    await execution_factory(script_id=script.id, status="failed", exit_code=1)

    is_error, stats = await _call(
        test_client, mcp_admin, 70, "execution_stats", {"script_id": script.id}
    )
    assert not is_error, stats
    assert stats["total_executions"] == 3
    assert stats["successful"] == 2
    assert stats["failed"] == 1

    is_error, diag = await _call(test_client, mcp_admin, 71, "diagnostics", {})
    assert not is_error, diag
    assert diag["database"]["reachable"] is True
    assert diag["database"]["script_count"] >= 1
    # Secrets stay masked through MCP exactly as through REST.
    assert diag["config"]["secret_key"] == "***"
    assert "scheduler" in diag and "executor" in diag


async def test_mcp_versions_and_revert(
    test_client, mcp_session, mcp_admin, mcp_viewer, tmp_path, monkeypatch
):
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")

    is_error, created = await _call(
        test_client,
        mcp_admin,
        80,
        "create_script",
        {
            "name": "mcp-versioned-script",
            "content": "print('version one')\n",
            "environment_vars": "VERSION_SECRET=never-returned\n",
        },
    )
    assert not is_error, created
    script_id = created["id"]
    try:
        is_error, updated = await _call(
            test_client,
            mcp_admin,
            81,
            "update_script",
            {
                "script_id": script_id,
                "content": "print('version two')\n",
                "change_summary": "second",
            },
        )
        assert not is_error, updated

        is_error, versions = await _call(
            test_client, mcp_admin, 82, "list_script_versions", {"script_id": script_id}
        )
        assert not is_error, versions
        assert versions["total"] == 2
        assert [item["version_number"] for item in versions["items"]] == [2, 1]
        assert "never-returned" not in json.dumps(versions)
        for item in versions["items"]:
            assert "content" not in item and "environment_vars" not in item

        # A viewer may list versions but must not revert.
        is_error, viewer_versions = await _call(
            test_client, mcp_viewer, 83, "list_script_versions", {"script_id": script_id}
        )
        assert not is_error, viewer_versions
        is_error, payload = await _call(
            test_client,
            mcp_viewer,
            84,
            "revert_script",
            {"script_id": script_id, "version_number": 1},
        )
        assert is_error
        assert "Admin privileges required" in payload

        is_error, reverted = await _call(
            test_client,
            mcp_admin,
            85,
            "revert_script",
            {"script_id": script_id, "version_number": 1},
        )
        assert not is_error, reverted

        is_error, fetched = await _call(
            test_client, mcp_admin, 86, "get_script", {"script_id": script_id}
        )
        assert not is_error, fetched
        assert "version one" in fetched["content"]
        assert "never-returned" not in json.dumps(fetched)
    finally:
        await _call(test_client, mcp_admin, 87, "delete_script", {"script_id": script_id})
