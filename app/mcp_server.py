"""MCP server for Cronator: the REST API's operations, exposed for agents.

Mounted into the FastAPI app at ``/mcp`` (see app.main) so it starts and
stops with the service — there is no second process to supervise, and the
endpoint cannot be up while the app itself is down. Transport is MCP
streamable HTTP in stateless JSON mode: every request is independent,
which fits the single-process deployment and keeps the endpoint testable
with plain HTTP calls.

Auth is deliberately not MCP's OAuth flow. The deployment model is one
trusted team behind a reverse proxy, and every existing client already
authenticates with Basic Auth or a revocable API token. McpAuthMiddleware
verifies the same credentials as the REST API (check_credentials /
verify_token) before a request reaches a tool and stashes the verified
username in the request state; the client-supplied headers themselves are
never treated as identity inside the tools. Read tools accept any
authenticated user; mutating tools additionally go through require_admin —
the same dependency the REST endpoints use, so role semantics (including
"an API token acts as admin") cannot drift apart.

Tools delegate to the endpoint functions in app.api.scripts /
app.api.executions instead of reimplementing them: file writes, version
snapshots, the audit log, the git mirror and the scheduler update_job()
call all ride along. The two exceptions are run_script (its REST endpoint
sits behind a rate-limit decorator that needs a Request; MCP runs are
recorded as triggered_by="mcp:<user>" for attribution instead) and
set_script_enabled (an explicit set is idempotent for a retrying agent,
where the endpoint's toggle is not).

Outputs are trimmed for agent consumption: list views drop script source
and execution logs, log output is tail-truncated, and environment_vars
values are never returned — only their keys. The values are operator
secrets; an agent does not need them in context to operate the scheduler,
and keeping them out of transcripts is the whole point of encrypting them
at rest.
"""

import asyncio
import base64
import binascii
import logging
import time
from contextlib import asynccontextmanager

from fastapi import HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import ValidationError
from sqlalchemy import select, text
from starlette.responses import JSONResponse

from app import __version__
from app.api import executions as executions_api
from app.api import scripts as scripts_api
from app.api.dependencies import require_admin
from app.config import get_settings
from app.database import async_session_maker
from app.models.execution import ExecutionStatus
from app.models.script import Script
from app.schemas.script import ScriptCreate, ScriptUpdate

logger = logging.getLogger(__name__)

_READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)
_IDEMPOTENT_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

_LOG_TAIL_CHARS = 8000
_WAIT_POLL_SECONDS = 0.5
# Everything that is not pending/running will never change again.
_TERMINAL_STATUSES = frozenset(
    status.value
    for status in ExecutionStatus
    if status not in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING)
)

mcp_server = MCPServer(
    "cronator",
    version=__version__,
    instructions=(
        "Cronator operates scheduled Python scripts. Typical agent loop: "
        "list_scripts to find a script, run_script to trigger it, then "
        "wait_for_execution (or poll get_execution) until status is "
        "terminal and read its stdout/stderr. create_script + update_script "
        "edit scripts (new scripts are created disabled; enable with "
        "set_script_enabled); list_script_versions + revert_script undo a "
        "bad edit. Environment variable values are never returned, only "
        "their keys."
    ),
)


# ---------------------------------------------------------------------------
# Authentication: ASGI guard in front of the MCP sub-app.
# ---------------------------------------------------------------------------


def _is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


async def _authenticate(scope) -> str | None:
    """Verify the request's Basic credentials or Bearer token, REST-style.

    Returns the verified username (or the api-token actor string), or None.
    Reuses check_credentials / verify_token so lockout, the DB-users-then-
    env-admin fallback, and token revocation behave exactly as they do for
    the REST API — a second credential path would drift.
    """
    from app.api.dependencies import check_credentials
    from app.services.api_token_service import verify_token

    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers", [])
    }
    authorization = headers.get("authorization", "")
    lowered = authorization.lower()

    if lowered.startswith("bearer "):
        return await verify_token(authorization[7:].strip())

    if lowered.startswith("basic "):
        try:
            decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        username, separator, password = decoded.partition(":")
        if not separator:
            return None
        try:
            await check_credentials(username, password)
        except HTTPException:
            return None
        return username

    return None


class McpAuthMiddleware:
    """Authenticate /mcp requests; pass everything else through untouched.

    The MCP sub-app is mounted at "/" (see app.main for why), so this
    wrapper sees every request the app does — it must guard only the /mcp
    paths and let the rest fall through to the sub-app's own 404.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not _is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        username = await _authenticate(scope)
        if username is None:
            response = JSONResponse(
                {"error": "Not authenticated"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="cronator-mcp", Bearer'},
            )
            await response(scope, receive, send)
            return

        scope.setdefault("state", {})["mcp_username"] = username
        await self.app(scope, receive, send)


def _transport_security() -> TransportSecuritySettings:
    """DNS-rebinding posture for /mcp, from MCP_ALLOWED_HOSTS.

    Protection assumes a configured public hostname; Cronator behind a
    reverse proxy often has none worth pinning, and the endpoint is not
    ambient-authority (McpAuthMiddleware demands verified credentials on
    every request, and the app-wide CSRF origin guard still applies to
    browser requests) — so it stays off until the operator lists the
    hosts they serve the endpoint under, which turns it on.
    """
    hosts = [h.strip() for h in get_settings().mcp_allowed_hosts.split(",") if h.strip()]
    if not hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=["*"],
    )


def build_mcp_app() -> McpAuthMiddleware:
    """The ASGI app mounted at "/" in app.main; its route is /mcp itself."""
    streamable_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=_transport_security(),
    )
    return McpAuthMiddleware(streamable_app)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _username(ctx: Context) -> str:
    request = ctx.request_context.request if ctx.request_context is not None else None
    username = getattr(request.state, "mcp_username", None) if request is not None else None
    if not username:
        raise ToolError(
            "Not authenticated: MCP requests must carry Basic Auth credentials "
            "or a Bearer API token (see McpAuthMiddleware)."
        )
    return username


async def _admin_username(ctx: Context) -> str:
    username = _username(ctx)
    try:
        return await require_admin(username)
    except HTTPException as exc:
        raise ToolError(exc.detail or "Admin privileges required") from exc


@asynccontextmanager
async def _db():
    async with async_session_maker() as db:
        yield db


async def _delegate(coro):
    """Run an endpoint function and surface its HTTPException as a tool error."""
    try:
        return await coro
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc


def _env_var_keys(environment_vars: str) -> list[str]:
    keys = []
    for line in (environment_vars or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            keys.append(line.split("=", 1)[0].strip())
    return keys


def _script_summary(data, *, include_content: bool) -> dict:
    """ScriptRead dump minus secrets; content only when explicitly asked."""
    dump = data.model_dump(mode="json")
    if not include_content:
        dump.pop("content", None)
    dump["environment_vars_keys"] = _env_var_keys(dump.pop("environment_vars", "") or "")
    return dump


def _truncate_tail(text: str | None, limit: int = _LOG_TAIL_CHARS) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return f"[truncated: showing the last {limit} of {len(text)} chars]\n" + text[-limit:]


# ---------------------------------------------------------------------------
# Read tools (any authenticated user, viewer included)
# ---------------------------------------------------------------------------


@mcp_server.tool(annotations=_READ_ONLY)
async def list_scripts(
    ctx: Context,
    search: str | None = None,
    enabled: bool | None = None,
    page: int = 1,
    per_page: int = 20,
) -> dict:
    """List scripts with last-run status and next scheduled run.

    Source code and env values are omitted; use get_script for one
    script's code.
    """
    username = _username(ctx)
    per_page = max(1, min(per_page, 100))
    page = max(1, page)
    async with _db() as db:
        result = await _delegate(
            scripts_api.list_scripts(
                page=page,
                per_page=per_page,
                enabled=enabled,
                search=search,
                db=db,
                username=username,
            )
        )
    return {
        "items": [_script_summary(item, include_content=False) for item in result.items],
        "total": result.total,
        "page": result.page,
        "pages": result.pages,
    }


@mcp_server.tool(annotations=_READ_ONLY)
async def get_script(ctx: Context, script_id: int) -> dict:
    """Get one script including its source code.

    environment_vars values are never returned — only their keys.
    """
    username = _username(ctx)
    async with _db() as db:
        result = await _delegate(scripts_api.get_script(script_id, db=db, username=username))
    return _script_summary(result, include_content=True)


@mcp_server.tool(annotations=_READ_ONLY)
async def list_script_templates(ctx: Context, include_code: bool = False) -> dict:
    """List the built-in script templates (name, description, category, schedule).

    Pass include_code=true to also get each template's source.
    """
    _username(ctx)
    from app.script_templates import get_templates

    items = []
    for template in get_templates():
        item = {
            "id": template.id,
            "name": template.name,
            "description": template.description,
            "category": template.category,
            "cron_expression": template.cron_expression,
            "python_version": template.python_version,
            "dependencies": template.dependencies,
            "timeout": template.timeout,
        }
        if include_code:
            item["code"] = template.code
        items.append(item)
    return {"items": items, "count": len(items)}


@mcp_server.tool(annotations=_READ_ONLY)
async def list_executions(
    ctx: Context,
    script_id: int | None = None,
    status: str | None = None,
    page: int = 1,
    per_page: int = 20,
) -> dict:
    """List recent executions, newest first, without log output.

    Filter by script_id and/or status (success, failed, timeout, running,
    skipped, cancelled, missed).
    """
    _username(ctx)
    per_page = max(1, min(per_page, 100))
    page = max(1, page)
    async with _db() as db:
        result = await _delegate(
            executions_api.list_executions(
                page=page,
                per_page=per_page,
                script_id=str(script_id) if script_id is not None else None,
                status=status,
                search=None,
                db=db,
            )
        )
    items = []
    for item in result.items:
        dump = item.model_dump(mode="json")
        dump.pop("stdout", None)
        dump.pop("stderr", None)
        items.append(dump)
    return {"items": items, "total": result.total, "page": result.page, "pages": result.pages}


@mcp_server.tool(annotations=_READ_ONLY)
async def get_execution(ctx: Context, execution_id: int, include_logs: bool = True) -> dict:
    """Get one execution's status, exit code and duration.

    With include_logs, stdout/stderr are included tail-truncated to the
    last 8000 chars each.
    """
    _username(ctx)
    async with _db() as db:
        result = await _delegate(
            executions_api.get_execution(execution_id, include_logs=include_logs, db=db)
        )
    dump = result.model_dump(mode="json")
    if include_logs:
        dump["stdout"] = _truncate_tail(dump.get("stdout"))
        dump["stderr"] = _truncate_tail(dump.get("stderr"))
    return dump


@mcp_server.tool(annotations=_READ_ONLY)
async def health(ctx: Context) -> dict:
    """Report Cronator's own health: database reachability and scheduler state.

    Deliberately not app.main's /health payload — importing app.main from
    here would be circular.
    """
    _username(ctx)
    from app.services.scheduler import scheduler_service

    database = "healthy"
    try:
        async with _db() as db:
            await db.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        database = f"unhealthy: {type(exc).__name__}"

    try:
        scheduler = {
            "status": "running" if scheduler_service.scheduler.running else "stopped",
            "job_count": len(scheduler_service.scheduler.get_jobs()),
        }
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        scheduler = {"status": f"error: {type(exc).__name__}", "job_count": 0}

    status = "healthy" if database == "healthy" and scheduler["status"] == "running" else "degraded"
    return {
        "status": status,
        "version": __version__,
        "database": database,
        "scheduler": scheduler,
        "tools": len(await mcp_server.list_tools()),
    }


@mcp_server.tool(annotations=_READ_ONLY)
async def wait_for_execution(
    ctx: Context,
    execution_id: int,
    timeout_seconds: int = 120,
    include_logs: bool = True,
) -> dict:
    """Wait server-side until an execution reaches a terminal status.

    Then return it (with tail-truncated logs by default).

    Returns wait_timed_out=true with the current state if the timeout
    expires first — the execution keeps running; call again to keep
    waiting. timeout_seconds is clamped to 0..3600 (0 = single snapshot).
    """
    _username(ctx)
    timeout = max(0, min(timeout_seconds, 3600))
    deadline = time.monotonic() + timeout
    while True:
        async with _db() as db:
            result = await _delegate(
                executions_api.get_execution(execution_id, include_logs=include_logs, db=db)
            )
        dump = result.model_dump(mode="json")
        if include_logs:
            dump["stdout"] = _truncate_tail(dump.get("stdout"))
            dump["stderr"] = _truncate_tail(dump.get("stderr"))
        if result.status in _TERMINAL_STATUSES:
            return {**dump, "wait_timed_out": False}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {**dump, "wait_timed_out": True}
        await asyncio.sleep(min(_WAIT_POLL_SECONDS, remaining))


@mcp_server.tool(annotations=_READ_ONLY)
async def diagnostics(ctx: Context) -> dict:
    """Operator snapshot behind REST /api/diagnostics.

    Process, database, scheduler jobs, executor state, masked config
    and disk.

    Use it when health says degraded or a script fails to start at all.
    Secrets are masked by the endpoint itself.
    """
    from app.api.diagnostics import get_diagnostics

    username = _username(ctx)
    return await _delegate(get_diagnostics(username=username))


@mcp_server.tool(annotations=_READ_ONLY)
async def execution_stats(ctx: Context, script_id: int | None = None) -> dict:
    """Aggregate execution counts: total, successful, failed (incl. timeout).

    Also running, success rate and average duration.

    Optionally scoped to one script_id.
    """
    _username(ctx)
    async with _db() as db:
        result = await _delegate(
            executions_api.get_execution_stats(
                script_id=str(script_id) if script_id is not None else None,
                db=db,
            )
        )
    return result.model_dump(mode="json")


@mcp_server.tool(annotations=_READ_ONLY)
async def list_script_versions(ctx: Context, script_id: int) -> dict:
    """List a script's version snapshots, newest first.

    Number, timestamp, author, change summary, a 200-char content
    preview and size.

    Full content of a version is not included — revert_script restores
    a version without needing it here.
    """
    _username(ctx)
    async with _db() as db:
        result = await _delegate(scripts_api.list_script_versions(script_id, db=db))
    return result.model_dump(mode="json")


# ---------------------------------------------------------------------------
# Mutating tools (admin only)
# ---------------------------------------------------------------------------


@mcp_server.tool(annotations=_WRITE)
async def create_script(
    ctx: Context,
    name: str,
    content: str,
    cron_expression: str = "0 * * * *",
    description: str = "",
    enabled: bool = False,
    python_version: str = "3.12",
    dependencies: str = "",
    environment_vars: str = "",
    timeout: int = 3600,
    alert_on_failure: bool = True,
    alert_on_success: bool = False,
) -> dict:
    """Create a script from Python source.

    Created disabled unless enabled=true; run it manually with run_script
    or enable it with set_script_enabled. environment_vars is a
    'KEY=value' per-line string, encrypted at rest.
    """
    username = await _admin_username(ctx)
    try:
        data = ScriptCreate(
            name=name,
            content=content,
            cron_expression=cron_expression,
            description=description,
            enabled=enabled,
            python_version=python_version,
            dependencies=dependencies,
            environment_vars=environment_vars,
            timeout=timeout,
            alert_on_failure=alert_on_failure,
            alert_on_success=alert_on_success,
        )
    except ValidationError as exc:
        raise ToolError(f"Invalid script: {exc.errors(include_url=False)}") from exc

    async with _db() as db:
        result = await _delegate(scripts_api.create_script(data, db=db, username=username))
    return _script_summary(result, include_content=False)


@mcp_server.tool(annotations=_WRITE)
async def update_script(
    ctx: Context,
    script_id: int,
    content: str | None = None,
    cron_expression: str | None = None,
    description: str | None = None,
    python_version: str | None = None,
    dependencies: str | None = None,
    environment_vars: str | None = None,
    timeout: int | None = None,
    enabled: bool | None = None,
    change_summary: str | None = None,
) -> dict:
    """Update individual script fields (only the ones provided).

    Records a version snapshot and an audit entry, and reschedules the
    job when the cron expression or enabled flag changes.
    """
    username = await _admin_username(ctx)
    fields = {
        key: value
        for key, value in {
            "content": content,
            "cron_expression": cron_expression,
            "description": description,
            "python_version": python_version,
            "dependencies": dependencies,
            "environment_vars": environment_vars,
            "timeout": timeout,
            "enabled": enabled,
            "change_summary": change_summary,
        }.items()
        if value is not None
    }
    if not fields:
        raise ToolError("Nothing to update: provide at least one field.")
    try:
        data = ScriptUpdate(**fields)
    except ValidationError as exc:
        raise ToolError(f"Invalid update: {exc.errors(include_url=False)}") from exc

    async with _db() as db:
        await _delegate(scripts_api.update_script(script_id, data, db=db, username=username))
        result = await _delegate(scripts_api.get_script(script_id, db=db, username=username))
    return _script_summary(result, include_content=False)


@mcp_server.tool(annotations=_WRITE)
async def run_script(ctx: Context, script_id: int) -> dict:
    """Start a script execution now and return its execution_id.

    Poll get_execution for status and logs. Recorded as
    triggered_by='mcp:<user>'.
    """
    username = await _admin_username(ctx)
    from app.services.executor import executor_service

    # execute_script itself does not reject an unknown id (it would record
    # the run anyway) — the REST endpoint's existence check is mirrored here.
    async with _db() as db:
        script = (
            await db.execute(select(Script).where(Script.id == script_id))
        ).scalar_one_or_none()
    if script is None:
        raise ToolError("Script not found")

    execution_id = await executor_service.execute_script(script_id, triggered_by=f"mcp:{username}")
    return {"execution_id": execution_id, "script_id": script_id, "triggered_by": f"mcp:{username}"}


@mcp_server.tool(annotations=_DESTRUCTIVE)
async def cancel_execution(ctx: Context, execution_id: int) -> dict:
    """Cancel a running execution. Errors when the execution is not running."""
    username = await _admin_username(ctx)
    async with _db() as db:
        await _delegate(executions_api.cancel_execution(execution_id, db=db, username=username))
    return {"cancelled": True, "execution_id": execution_id}


@mcp_server.tool(annotations=_IDEMPOTENT_WRITE)
async def set_script_enabled(ctx: Context, script_id: int, enabled: bool) -> dict:
    """Enable or disable a script's schedule.

    Idempotent: enabling an already-enabled script changes nothing. The
    scheduler job is updated immediately.
    """
    await _admin_username(ctx)
    from app.services.scheduler import scheduler_service

    async with _db() as db:
        script = (
            await db.execute(select(Script).where(Script.id == script_id))
        ).scalar_one_or_none()
        if script is None:
            raise ToolError("Script not found")
        changed = script.enabled != enabled
        if changed:
            script.enabled = enabled
            await db.commit()
            # Same rule as every REST path that touches the schedule:
            # the live job must be updated here or the DB and the
            # scheduler silently disagree.
            await scheduler_service.update_job(script)
    return {"script_id": script_id, "enabled": enabled, "changed": changed}


@mcp_server.tool(annotations=_DESTRUCTIVE)
async def revert_script(ctx: Context, script_id: int, version_number: int) -> dict:
    """Revert a script to one of its earlier versions.

    Restores content, dependencies, python version, cron, timeout
    and env vars from the snapshot.

    The scheduler job is updated when the schedule changes, and the
    revert itself is recorded as a new version — history stays linear.
    """
    username = await _admin_username(ctx)
    async with _db() as db:
        result = await _delegate(
            scripts_api.revert_to_version(script_id, version_number, db=db, username=username)
        )
    return result


@mcp_server.tool(annotations=_DESTRUCTIVE)
async def delete_script(ctx: Context, script_id: int) -> dict:
    """Delete a script, its environment and its scheduler job.

    Fails while an execution of it is running. The git mirror keeps the
    last state with a deletion marker.
    """
    username = await _admin_username(ctx)
    async with _db() as db:
        await _delegate(scripts_api.delete_script(script_id, db=db, username=username))
    return {"deleted": True, "script_id": script_id}
