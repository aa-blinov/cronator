"""API routes for scripts."""

import asyncio
import hashlib
import json
import logging
from pathlib import Path

import aiofiles
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_admin, user_is_admin, verify_credentials
from app.api.rate_limit import rate_limit
from app.config import get_settings
from app.database import get_db
from app.models.execution import Execution
from app.models.script import Script
from app.models.script_version import ScriptVersion
from app.schemas.script import (
    ScriptCreate,
    ScriptList,
    ScriptRead,
    ScriptReadWithInstallStatus,
    ScriptUpdate,
)
from app.schemas.script_version import (
    ScriptVersionList,
    ScriptVersionRead,
)
from app.script_templates import get_templates
from app.services.environment import environment_service
from app.services.executor import executor_service
from app.services.scheduler import scheduler_service

logger = logging.getLogger(__name__)
router = APIRouter()
settings = get_settings()


async def _redact_env_vars(items, username: object) -> None:
    """Blank environment_vars on read models for non-admin callers.

    Script env vars hold operator secrets (DB passwords, API keys) —
    encrypted at rest, but a viewer-role login must not be able to read
    the decrypted values back through the API, same rule the MCP
    get_script tool already applies (keys only, never values). The
    isinstance guard covers direct in-process calls (tests, internal
    services) where FastAPI never injected the Depends sentinel: those
    callers are trusted code, and MCP additionally strips env itself.
    """
    if not isinstance(username, str):
        return
    if await user_is_admin(username):
        return
    for item in items:
        item.environment_vars = ""


@router.get("/templates")
async def list_script_templates():
    """Return built-in script templates for the new-script picker."""
    return {"items": get_templates()}


@router.get("", response_model=ScriptList)
async def list_scripts(
    page: int = 1,
    per_page: int = 20,
    enabled: bool | None = None,
    search: str | None = None,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(verify_credentials),
):
    """List all scripts with pagination."""
    query = select(Script)

    if enabled is not None:
        query = query.where(Script.enabled == enabled)

    if search:
        # Q2: search across name + description + cron_expression + content
        like = f"%{search}%"
        query = query.where(
            or_(
                Script.name.ilike(like),
                Script.description.ilike(like),
                Script.cron_expression.ilike(like),
                Script.content.ilike(like),
            )
        )

    # Count total
    count_query = select(func.count()).select_from(query.subquery())
    total = await db.scalar(count_query) or 0

    # Paginate
    query = query.order_by(Script.name).offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(query)
    scripts = result.scalars().all()

    # Enrich with last run info and next run time
    items = []
    for script in scripts:
        script_data = ScriptRead.model_validate(script)

        # Get last execution
        last_exec_query = (
            select(Execution)
            .where(Execution.script_id == script.id)
            .order_by(Execution.started_at.desc())
            .limit(1)
        )
        last_exec_result = await db.execute(last_exec_query)
        last_exec = last_exec_result.scalar_one_or_none()

        if last_exec:
            script_data.last_run_status = last_exec.status
            script_data.last_run_at = last_exec.started_at

        # Get next run time
        script_data.next_run_at = scheduler_service.get_next_run_time(script.id)

        items.append(script_data)

    await _redact_env_vars(items, username)

    return ScriptList(
        items=items,
        total=total,
        page=page,
        per_page=per_page,
        pages=(total + per_page - 1) // per_page,
    )


@router.get("/{script_id}", response_model=ScriptRead)
async def get_script(
    script_id: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(verify_credentials),
):
    """Get a script by ID."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    script_data = ScriptRead.model_validate(script)

    # Get last execution
    last_exec_query = (
        select(Execution)
        .where(Execution.script_id == script.id)
        .order_by(Execution.started_at.desc())
        .limit(1)
    )
    last_exec_result = await db.execute(last_exec_query)
    last_exec = last_exec_result.scalar_one_or_none()

    if last_exec:
        script_data.last_run_status = last_exec.status
        script_data.last_run_at = last_exec.started_at

    script_data.next_run_at = scheduler_service.get_next_run_time(script.id)
    script_data.last_alert_at = script.last_alert_at

    await _redact_env_vars([script_data], username)

    return script_data


@router.post("", response_model=ScriptReadWithInstallStatus, status_code=status.HTTP_201_CREATED)
async def create_script(
    data: ScriptCreate,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Create a new script."""
    # Check if name already exists
    existing = await db.execute(select(Script).where(Script.name == data.name))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Script with this name already exists")

    # Validate dependencies if provided
    if data.dependencies:
        is_valid, error_msg, _ = await environment_service.validate_dependencies(data.dependencies)
        if not is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid dependencies: {error_msg}",
            )

    # Determine script path
    if data.path:
        path = data.path
    else:
        # Create script in scripts directory
        script_dir = settings.scripts_dir / data.name
        try:
            script_dir.mkdir(parents=True, exist_ok=True)
        except (PermissionError, OSError) as e:
            logger.error(f"Could not create script directory {script_dir}: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Could not create script directory: {e}",
            )
        script_file = script_dir / "script.py"

        # Save relative path (without scripts_dir prefix)
        path = f"{data.name}/script.py"

        # Write script content
        async with aiofiles.open(script_file, "w") as f:
            content = data.content or "# New script\nprint('Hello from Cronator!')\n"
            await f.write(content)
            # Ensure file is flushed to disk before proceeding
            await f.flush()

        # Verify file exists and is readable (ensures filesystem sync)
        if not script_file.exists():
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Script file was not created: {script_file}",
            )

    script = Script(
        name=data.name,
        description=data.description,
        path=path,
        content=data.content,
        cron_expression=data.cron_expression,
        enabled=data.enabled,
        python_version=data.python_version,
        dependencies=data.dependencies,
        alert_on_failure=data.alert_on_failure,
        alert_on_success=data.alert_on_success,
        timeout=data.timeout,
        working_directory=data.working_directory,
        environment_vars=data.environment_vars,
        retry_count=data.retry_count,
        retry_delay=data.retry_delay,
        max_retry_window=data.max_retry_window,
        prevent_overlap=data.prevent_overlap,
    )

    db.add(script)
    await db.commit()
    await db.refresh(script)

    # Register script in environment service for coordination
    environment_service.register_script(script.name, script.id)

    # Create initial version (v1) — and mirror it into the git repo
    version = await _create_version(db, script, change_summary="Initial version")
    await _mirror(script, "created", version)

    # NOTE: Environment setup is now done separately via /scripts/{id}/install
    # to allow streaming of installation logs

    # Add to scheduler
    if script.enabled:
        await scheduler_service.add_job(script)

    # Build response with installation status
    return ScriptReadWithInstallStatus(
        **ScriptRead.model_validate(script).model_dump(),
        needs_install=bool(data.dependencies),
    )


# Q5: Duplicate script — creates a new Script row copying all editable
# fields from the original. The new script is always disabled so it doesn't
# start running on the same schedule. If "<name>-copy" already exists we
# fall through to "<name>-copy-2", "-copy-3", etc.
@router.post(
    "/{script_id}/duplicate",
    response_model=ScriptReadWithInstallStatus,
    status_code=status.HTTP_201_CREATED,
)
async def duplicate_script(
    script_id: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Duplicate a script. Returns 201 with the new script body."""
    original = await db.get(Script, script_id)
    if not original:
        raise HTTPException(status_code=404, detail="Script not found")

    # Find a free name like "orig-copy", "orig-copy-2", "orig-copy-3"...
    base = f"{original.name}-copy"
    candidate = base
    suffix = 2
    while True:
        existing = await db.execute(select(Script.id).where(Script.name == candidate))
        if existing.scalar_one_or_none() is None:
            break
        candidate = f"{base}-{suffix}"
        suffix += 1

    # Write the duplicated content to disk, same layout as create_script
    script_dir = settings.scripts_dir / candidate
    try:
        script_dir.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError) as e:
        logger.error(f"Could not create script directory {script_dir}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not create script directory: {e}",
        )
    script_file = script_dir / "script.py"
    async with aiofiles.open(script_file, "w") as f:
        await f.write(original.content or "")

    dup = Script(
        name=candidate,
        description=original.description,
        content=original.content,
        cron_expression=original.cron_expression,
        enabled=False,  # never auto-enable the duplicate
        python_version=original.python_version,
        timeout=original.timeout,
        dependencies=original.dependencies,
        environment_vars=original.environment_vars,
        path=f"{candidate}/script.py",
        retry_count=original.retry_count,
        retry_delay=original.retry_delay,
        max_retry_window=original.max_retry_window,
        prevent_overlap=original.prevent_overlap,
        misfire_grace_time=original.misfire_grace_time,
        working_directory=original.working_directory,
        alert_on_failure=original.alert_on_failure,
        alert_on_success=original.alert_on_success,
    )
    db.add(dup)
    await db.commit()
    await db.refresh(dup)

    # Create initial ScriptVersion so the new script appears in history
    dup_version = await _create_version(db, dup, change_summary=f"Duplicated from {original.name}")
    await _mirror(dup, "created", dup_version)

    return ScriptReadWithInstallStatus(
        **ScriptRead.model_validate(dup).model_dump(),
        needs_install=bool(dup.dependencies),
    )


@router.put("/{script_id}", response_model=ScriptReadWithInstallStatus)
async def update_script(
    script_id: int,
    data: ScriptUpdate,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Update a script."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Check if name already exists (when renaming)
    if data.name is not None and data.name != script.name:
        existing = await db.execute(select(Script).where(Script.name == data.name))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Script with this name already exists")

    # Validate dependencies if provided
    if data.dependencies is not None:
        is_valid, error_msg, _ = await environment_service.validate_dependencies(data.dependencies)
        if not is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid dependencies: {error_msg}",
            )

    # Track what changed for environment/scheduler updates
    deps_changed = False
    python_changed = False
    schedule_changed = False
    enabled_changed = False

    update_data = data.model_dump(exclude_unset=True)

    # Track old name for environment service update
    old_name = script.name

    # F11: Audit log — capture old/new value of each field for the audit trail.
    audit_changes: list[tuple[str, str | None, str | None]] = []
    AUDITABLE_FIELDS = {
        "name",
        "description",
        "cron_expression",
        "enabled",
        "python_version",
        "dependencies",
        "alert_on_failure",
        "alert_on_success",
        "timeout",
        "misfire_grace_time",
        "working_directory",
        "environment_vars",
        "retry_count",
        "retry_delay",
        "max_retry_window",
        "prevent_overlap",
    }
    for field in AUDITABLE_FIELDS:
        if field in update_data:
            old = getattr(script, field)
            new = update_data[field]
            if old != new:
                # environment_vars holds operator secrets — the audit trail
                # must not become a second plaintext copy of them.
                if field == "environment_vars":
                    audit_changes.append((field, "<redacted>", "<redacted>"))
                    continue
                audit_changes.append(
                    (
                        field,
                        str(old) if old is not None else None,
                        str(new) if new is not None else None,
                    )
                )

    # Update fields
    for field, value in update_data.items():
        if field == "dependencies":
            # Normalize empty strings and None for comparison
            old_deps = (script.dependencies or "").strip()
            new_deps = (value or "").strip()
            if new_deps != old_deps:
                deps_changed = True
        if field == "python_version" and value != script.python_version:
            python_changed = True
        if field == "cron_expression" and value != script.cron_expression:
            schedule_changed = True
        if field == "enabled" and value != script.enabled:
            enabled_changed = True

        setattr(script, field, value)

    # Update environment service mapping if name changed
    if script.name != old_name:
        environment_service.unregister_script(old_name)
        environment_service.register_script(script.name, script.id)

    needs_install = deps_changed or python_changed

    # Update script file if content changed
    if data.content is not None:
        script_path = settings.scripts_dir / script.name / "script.py"
        try:
            script_path.parent.mkdir(parents=True, exist_ok=True)
        except (PermissionError, OSError) as e:
            logger.error(f"Could not create script directory {script_path.parent}: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Could not create script directory: {e}",
            )
        async with aiofiles.open(script_path, "w") as f:
            await f.write(data.content)
        # Save relative path (without scripts_dir prefix)
        script.path = f"{script.name}/script.py"

    await db.commit()
    await db.refresh(script)

    # Create version snapshot if content/deps/python changed
    if data.content is not None or deps_changed or python_changed:
        new_version = await _create_version(db, script, data.change_summary)
        await _mirror(script, "updated", new_version)

    # F11: Write audit log entries for each changed field
    if audit_changes:
        from app.models.audit_log import ScriptAuditLog

        for field_name, old_v, new_v in audit_changes:
            entry = ScriptAuditLog(
                script_id=script.id,
                field_name=field_name,
                old_value=old_v,
                new_value=new_v,
                changed_by=username,
            )
            db.add(entry)
        await db.commit()

    # NOTE: Environment setup is now done separately via /scripts/{id}/install
    # to allow streaming of installation logs

    # Update scheduler
    if schedule_changed or enabled_changed:
        await scheduler_service.update_job(script)

    # Build response with installation status
    return ScriptReadWithInstallStatus(
        **ScriptRead.model_validate(script).model_dump(),
        needs_install=needs_install,
    )


@router.delete("/{script_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_script(
    script_id: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Delete a script."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Check if script is currently running
    if executor_service.is_script_running(script_id):
        raise HTTPException(
            status_code=409,
            detail="Cannot delete script while it is running. Stop the execution first.",
        )

    # Remove from scheduler
    await scheduler_service.remove_job(script_id)

    # Delete environment
    success, message = await environment_service.delete_env(script.name)
    if not success:
        logger.warning(f"Failed to delete environment for {script.name}: {message}")
        # Continue with script deletion anyway

    # Delete script — the mirror keeps the last state and records the deletion
    last_known_version = await db.scalar(
        select(ScriptVersion.version_number)
        .where(ScriptVersion.script_id == script.id)
        .order_by(ScriptVersion.version_number.desc())
        .limit(1)
    )
    await db.delete(script)
    await db.commit()

    from app.services.script_git import mirror_script

    mirror_script(
        script.name,
        "deleted",
        version_number=last_known_version,
        metadata={"script_id": script.id},
    )


@router.post("/{script_id}/run")
@rate_limit(max_calls=5, period=60)  # Max 5 runs per minute
async def run_script(
    script_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Manually trigger a script execution."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    execution_id = await executor_service.execute_script(
        script_id, triggered_by=f"manual:{username}"
    )

    return {"execution_id": execution_id, "message": "Script execution started"}


@router.post("/{script_id}/test")
@rate_limit(max_calls=10, period=60)  # Max 10 tests per minute
async def test_script(
    script_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Run a test execution (marked as test in database)."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Check if script is already running
    if executor_service.is_script_running(script_id):
        raise HTTPException(status_code=409, detail="Script is already running")

    # Create execution with is_test=True
    execution_id = await executor_service.execute_script(
        script_id, triggered_by=f"test:{username}", is_test=True
    )

    return {"execution_id": execution_id, "message": "Test execution started"}


@router.post("/{script_id}/toggle")
async def toggle_script(
    script_id: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Toggle script enabled/disabled."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    script.enabled = not script.enabled
    await db.commit()

    # Update scheduler
    await scheduler_service.update_job(script)

    return {"enabled": script.enabled}


@router.post("/{script_id}/rebuild-env")
@rate_limit(max_calls=3, period=60)  # Max 3 rebuilds per minute (expensive operation)
async def rebuild_environment(
    script_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Rebuild the script's virtual environment."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Check if script is currently running
    if executor_service.is_script_running(script_id):
        raise HTTPException(
            status_code=409,
            detail="Cannot rebuild environment while script is running. Stop the execution first.",
        )

    success, message = await environment_service.setup_environment(
        script.name,
        script.python_version,
        script.dependencies,
    )

    if not success:
        raise HTTPException(status_code=500, detail=message)

    return {"message": message}


@router.post("/{script_id}/install")
async def start_install(
    script_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Start environment setup in background with streaming support."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Check if script is currently running
    if executor_service.is_script_running(script_id):
        raise HTTPException(
            status_code=409,
            detail="Cannot install dependencies while script is running. Stop the execution first.",
        )

    if environment_service.is_installing(script_id):
        raise HTTPException(status_code=409, detail="Installation already in progress")

    # Create queue for streaming
    environment_service.install_queues[script_id] = asyncio.Queue()

    # Start installation in background
    background_tasks.add_task(
        environment_service.setup_environment_streaming,
        script_id,
        script.name,
        script.python_version,
        script.dependencies or "",
    )

    return {"message": "Installation started", "script_id": script_id}


@router.get("/{script_id}/install-stream")
async def install_stream(
    script_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Stream installation logs via SSE."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    queue = environment_service.install_queues.get(script_id)
    if not queue:
        # No active installation, return immediately
        async def no_install():
            yield 'event: error\ndata: {"message": "No installation in progress"}\n\n'

        return StreamingResponse(
            no_install(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )

    async def event_generator():
        """Generate SSE events from install queue."""
        try:
            while True:
                try:
                    event_type, message = await asyncio.wait_for(
                        queue.get(),
                        timeout=60.0,
                    )

                    if event_type == "done":
                        done_payload = json.dumps({"success": message == "true"})
                        yield f"event: done\ndata: {done_payload}\n\n"
                        break
                    elif event_type == "error":
                        yield f"data: {message}\n\n"
                    else:
                        yield f"data: {message}\n\n"

                except TimeoutError:
                    # Keep-alive
                    yield ": keep-alive\n\n"
                    continue

        finally:
            # Cleanup queue
            if script_id in environment_service.install_queues:
                del environment_service.install_queues[script_id]

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{script_id}/packages")
async def get_script_packages(
    script_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Get list of installed packages in the script's virtual environment."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    packages = await environment_service.get_installed_packages(script.name)
    return {"packages": packages}


@router.post(
    "/validate-dependencies",
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                    "example": {"dependencies": "requests>=2.31\npandas>=2.0\n"},
                }
            }
        }
    },
)
async def validate_dependencies(
    dependencies: dict,
):
    """Validate dependencies format and resolvability."""
    deps_string = dependencies.get("dependencies", "")

    if not deps_string:
        return {
            "valid": True,
            "message": "No dependencies to validate",
            "packages": [],
        }

    is_valid, error_msg, packages = await environment_service.validate_dependencies(deps_string)

    return {
        "valid": is_valid,
        "message": error_msg if not is_valid else "Dependencies are valid",
        "packages": packages,
    }


@router.post(
    "/validate-script",
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                    "example": {"code": "def main():\n    print('hello')\n    return 0\n"},
                }
            }
        }
    },
)
async def validate_script(
    data: dict,
):
    """Validate Python script syntax and code quality using Ruff."""
    import ast
    import asyncio
    import json
    import tempfile

    code = data.get("code", "")

    if not code.strip():
        return {
            "valid": True,
            "errors": [],
            "message": "No code to validate",
        }

    errors = []

    # Step 1: Check Python syntax
    try:
        ast.parse(code)
    except SyntaxError as e:
        errors.append(
            {
                "line": e.lineno or 0,
                "column": e.offset or 0,
                "code": "E999",
                "message": f"SyntaxError: {e.msg}",
            }
        )
        return {
            "valid": False,
            "errors": errors,
            "message": "Syntax errors found",
        }

    # Step 2: Run Ruff for critical errors only
    # E9: Syntax errors, F63: Invalid print, F7: Syntax errors, F82: Undefined names
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            temp_file = f.name

        try:
            process = await asyncio.create_subprocess_exec(
                "ruff",
                "check",
                "--select=E9,F63,F7,F82",
                "--output-format=json",
                temp_file,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()

            if stdout:
                ruff_results = json.loads(stdout.decode())
                for result in ruff_results:
                    errors.append(
                        {
                            "line": result.get("location", {}).get("row", 0),
                            "column": result.get("location", {}).get("column", 0),
                            "code": result.get("code", ""),
                            "message": result.get("message", ""),
                        }
                    )
        finally:
            Path(temp_file).unlink(missing_ok=True)

    except Exception:
        # If Ruff fails, just return syntax check result
        pass

    if errors:
        return {
            "valid": False,
            "errors": errors,
            "message": f"Found {len(errors)} error(s)",
        }

    return {
        "valid": True,
        "errors": [],
        "message": "Code is valid",
    }


# ==================== Script Versioning ====================


async def _get_next_version_number(db: AsyncSession, script_id: int) -> int:
    """Get the next version number for a script."""

    result = await db.execute(
        select(func.max(ScriptVersion.version_number)).where(ScriptVersion.script_id == script_id)
    )
    max_version = result.scalar()
    return (max_version or 0) + 1


async def _mirror(script: Script, action: str, version: ScriptVersion | None) -> None:
    """Hand one committed script state to the git mirror (see script_git).

    Async, inside the request: the caller has just committed, and the
    mirror is a side effect of a successful save. Fail-open by contract —
    mirror_script never raises past a warning. Config comes from the
    Settings (UI-editable); the .env values are only the fallback.
    """
    from app.services.script_git import mirror_script
    from app.services.settings_service import settings_service

    settings_remote = await settings_service.get("script_git_remote", "")
    settings_repo_dir = await settings_service.get("script_git_repo_dir", "")

    mirror_script(
        script.name,
        action,
        content=script.content,
        version_number=version.version_number if version else None,
        metadata={
            "script_id": script.id,
            "description": script.description,
            "cron_expression": script.cron_expression,
            "python_version": script.python_version,
            "dependencies": script.dependencies,
            "enabled": script.enabled,
            "path": script.path,
            "timeout": script.timeout,
        },
        remote=settings_remote or None,
        repo_dir=settings_repo_dir or None,
    )


async def _create_version(
    db: AsyncSession,
    script: Script,
    change_summary: str | None = None,
) -> ScriptVersion | None:
    """Create a new version snapshot of the script, or None if unchanged."""

    # Calculate hash of current state (content + dependencies + python_version)
    current_state = f"{script.content}|{script.dependencies or ''}|{script.python_version}"
    current_hash = hashlib.sha256(current_state.encode()).hexdigest()

    # Get last version to compare hash
    last_version_result = await db.execute(
        select(ScriptVersion)
        .where(ScriptVersion.script_id == script.id)
        .order_by(ScriptVersion.version_number.desc())
        .limit(1)
    )
    last_version = last_version_result.scalar_one_or_none()

    # If last version exists, check if content actually changed
    if last_version:
        last_state = (
            f"{last_version.content}|"
            f"{last_version.dependencies or ''}|"
            f"{last_version.python_version}"
        )
        last_hash = hashlib.sha256(last_state.encode()).hexdigest()

        if current_hash == last_hash:
            # Content hasn't actually changed, skip version creation
            logging.info(
                f"Skipping version creation for script {script.id}: content hash unchanged"
            )
            return None

    version_number = await _get_next_version_number(db, script.id)

    version = ScriptVersion(
        script_id=script.id,
        version_number=version_number,
        content=script.content,
        dependencies=script.dependencies,
        python_version=script.python_version,
        cron_expression=script.cron_expression,
        timeout=script.timeout,
        environment_vars=script.environment_vars,
        created_by="manual",
        change_summary=change_summary,
    )

    db.add(version)
    await db.commit()
    logging.info(
        f"Created version {version_number} for script {script.id} (hash: {current_hash[:8]}...)"
    )
    return version


@router.get("/{script_id}/audit")
async def list_script_audit_log(
    script_id: int,
    page: int = 1,
    per_page: int = 50,
    db: AsyncSession = Depends(get_db),
):
    """List audit-log entries for a script (F11)."""
    from app.models.audit_log import ScriptAuditLog
    from app.schemas.audit_log import AuditLogList

    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()
    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Count total
    total = await db.scalar(
        select(func.count())
        .select_from(ScriptAuditLog)
        .where(ScriptAuditLog.script_id == script_id)
    )
    total = total or 0

    # Page
    offset = max(0, (page - 1) * per_page)
    entries_result = await db.execute(
        select(ScriptAuditLog)
        .where(ScriptAuditLog.script_id == script_id)
        .order_by(ScriptAuditLog.changed_at.desc(), ScriptAuditLog.id.desc())
        .offset(offset)
        .limit(per_page)
    )
    entries = entries_result.scalars().all()

    return AuditLogList(
        items=list(entries),
        total=total,
        page=page,
        per_page=per_page,
        pages=(total + per_page - 1) // per_page if total else 0,
    )


@router.get("/{script_id}/versions", response_model=ScriptVersionList)
async def list_script_versions(
    script_id: int,
    db: AsyncSession = Depends(get_db),
):
    """List all versions of a script."""

    from app.schemas.script_version import ScriptVersionListItem

    # Check script exists
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()
    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Get versions
    versions_result = await db.execute(
        select(ScriptVersion)
        .where(ScriptVersion.script_id == script_id)
        .order_by(ScriptVersion.version_number.desc())
    )
    versions = versions_result.scalars().all()

    # Build list items
    items = []
    for v in versions:
        content_preview = v.content[:200] if len(v.content) > 200 else v.content
        items.append(
            ScriptVersionListItem(
                id=v.id,
                script_id=v.script_id,
                version_number=v.version_number,
                created_at=v.created_at,
                created_by=v.created_by,
                change_summary=v.change_summary,
                content_preview=content_preview,
                content_size=len(v.content.encode("utf-8")),
            )
        )

    return ScriptVersionList(items=items, total=len(items))


@router.get("/{script_id}/versions/{version_number}", response_model=ScriptVersionRead)
async def get_script_version(
    script_id: int,
    version_number: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(verify_credentials),
):
    """Get a specific version of a script."""

    result = await db.execute(
        select(ScriptVersion).where(
            ScriptVersion.script_id == script_id,
            ScriptVersion.version_number == version_number,
        )
    )
    version = result.scalar_one_or_none()

    if not version:
        raise HTTPException(status_code=404, detail="Version not found")

    result = ScriptVersionRead.model_validate(version)
    await _redact_env_vars([result], username)
    return result


@router.post("/{script_id}/revert/{version_number}")
async def revert_to_version(
    script_id: int,
    version_number: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Revert script to a specific version."""

    # Get the version to revert to
    version_result = await db.execute(
        select(ScriptVersion).where(
            ScriptVersion.script_id == script_id,
            ScriptVersion.version_number == version_number,
        )
    )
    version = version_result.scalar_one_or_none()

    if not version:
        raise HTTPException(status_code=404, detail="Version not found")

    # Get the script
    script_result = await db.execute(select(Script).where(Script.id == script_id))
    script = script_result.scalar_one_or_none()

    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    # Track what changed
    deps_changed = script.dependencies != version.dependencies
    python_changed = script.python_version != version.python_version
    needs_install = deps_changed or python_changed

    # Revert the script
    script.content = version.content
    script.dependencies = version.dependencies
    script.python_version = version.python_version
    script.cron_expression = version.cron_expression
    script.timeout = version.timeout
    script.environment_vars = version.environment_vars

    # Update script file
    script_path = settings.scripts_dir / script.name / "script.py"
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError) as e:
        logger.error(f"Could not create script directory {script_path.parent}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not create script directory: {e}",
        )
    async with aiofiles.open(script_path, "w") as f:
        await f.write(version.content)

    await db.commit()
    await db.refresh(script)

    # The scheduler must be rescheduled too — cron_expression may have just
    # been reverted, and update_script's equivalent schedule_changed branch
    # would otherwise be the only path that keeps APScheduler's job in sync.
    await scheduler_service.update_job(script)

    # Create new version for the revert
    revert_version = await _create_version(
        db,
        script,
        change_summary=f"Reverted to version {version_number}",
    )
    await _mirror(script, "updated", revert_version)

    return {
        "message": f"Script reverted to version {version_number}",
        "needs_install": needs_install,
    }


@router.post("/{script_id}/rerun")
async def rerun_script(
    script_id: int,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Re-run the script immediately (same as manual run)."""
    result = await db.execute(select(Script).where(Script.id == script_id))
    script = result.scalar_one_or_none()
    if not script:
        raise HTTPException(status_code=404, detail="Script not found")
    execution_id = await executor_service.execute_script(
        script_id, triggered_by=f"manual:{username}"
    )
    return {"execution_id": execution_id}


# ----------------------------------------------------------------------------
# Q1: Bulk script actions (enable / disable / delete)
# ----------------------------------------------------------------------------


class BulkScriptIds(BaseModel):
    """Body for bulk operations. `ids` must be non-empty."""

    ids: list[int] = Field(..., min_length=1)


class BulkFailure(BaseModel):
    id: int
    error: str


class BulkResult(BaseModel):
    succeeded: list[int]
    failed: list[BulkFailure]


async def _bulk_dispatch(action: str, payload: BulkScriptIds, db: AsyncSession) -> BulkResult:
    """Shared body for enable/disable/delete. Never all-or-nothing — a single
    failure (e.g. can't delete a running script) is reported in `failed`
    while the rest succeed.
    """
    succeeded: list[int] = []
    failed: list[BulkFailure] = []

    for sid in payload.ids:
        script = await db.get(Script, sid)
        if not script:
            failed.append(BulkFailure(id=sid, error=f"Script {sid} not found"))
            continue
        try:
            if action == "enable":
                script.enabled = True
                await scheduler_service.add_job(script)
            elif action == "disable":
                script.enabled = False
                await scheduler_service.remove_job(script.id)
            elif action == "delete":
                if executor_service.is_script_running(sid):
                    raise RuntimeError(f"Cannot delete script {sid} while it is running")
                await scheduler_service.remove_job(script.id)
                success, message = await environment_service.delete_env(script.name)
                if not success:
                    logger.warning(f"Failed to delete environment for {script.name}: {message}")
                await db.delete(script)
            else:  # pragma: no cover — FastAPI path validation prevents this
                raise RuntimeError(f"Unknown bulk action {action!r}")
            succeeded.append(sid)
        except Exception as exc:
            failed.append(BulkFailure(id=sid, error=str(exc) or exc.__class__.__name__))

    await db.commit()
    return BulkResult(succeeded=succeeded, failed=failed)


@router.post(
    "/bulk/{action}",
    response_model=BulkResult,
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "example": {"ids": [1, 2, 3]},
                    "examples": {
                        "disable": {"summary": "Disable", "value": {"ids": [1, 2, 3]}},
                        "enable": {"summary": "Enable", "value": {"ids": [1, 2, 3]}},
                        "delete": {"summary": "Delete", "value": {"ids": [1, 2, 3]}},
                    },
                }
            }
        }
    },
)
async def bulk_action(
    action: str,
    payload: BulkScriptIds,
    db: AsyncSession = Depends(get_db),
    username: str = Depends(require_admin),
):
    """Bulk enable / disable / delete scripts. `action` is one of
    `enable`, `disable`, `delete`. Returns the per-id result so the UI
    can surface partial failures (e.g. a running script blocking a
    delete)."""
    if action not in {"enable", "disable", "delete"}:
        raise HTTPException(status_code=400, detail=f"Unknown bulk action: {action!r}")
    return await _bulk_dispatch(action, payload, db)
