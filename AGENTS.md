# AGENTS.md — agent context for `cronator`

Cronator is a self-hosted scheduler for Python scripts: FastAPI serves a web
interface and a REST API, APScheduler fires the cron jobs, and every script
runs as its own OS process in its own `uv` virtualenv. The whole thing runs
in one process, with PostgreSQL in the Docker stack and SQLite for local
development.

This file is what you need to work on the project without reading all of it.

## Run / build / test

```bash
uv sync --all-extras                                   # install
uv run alembic upgrade head                             # migrate
uv run python -m uvicorn app.main:app --reload --port 8080   # run the app
uv run pytest tests/stateless tests/stateful -v         # fast path, SQLite
npm run test:docker                                     # what CI runs, PostgreSQL 16
uv run pytest tests/pg/ -v                             # the PostgreSQL subset
uv run pytest tests/ui/ -v                             # Playwright, against a running stack
uv run ruff check .                                    # lint
npm run build:css                                      # rebuild the Tailwind bundle
```

`npm run test:docker` is `docker compose -f docker-compose.test.yml up
--build --abort-on-container-exit --exit-code-from tests`. It builds the
`tests` service from the Dockerfile's `builder` target against a
`postgres:16-alpine` container, with `SKIP_ALEMBIC_MIGRATIONS=1` and the
schema built from the SQLAlchemy models.

The Playwright tests need `playwright==1.49.0` and a Chromium download, and
they run against the live stack at `http://localhost:8080`, so they never
run inside the Docker test container.

## Where things live

| Path | What it holds |
| --- | --- |
| `app/main.py` | The app, the lifespan, the logging setup, the exception handlers, `/health` and `/metrics`. |
| `app/api/` | One router per resource. `scripts.py` is the largest; `pages.py` renders the HTML. |
| `app/services/executor.py` | The execution engine. Read this before touching anything that runs a script. |
| `app/services/scheduler.py` | The APScheduler wrapper, plus the two internal jobs (cleanup at 03:00 UTC, backup at 02:00 UTC). |
| `app/services/environment.py` | The `uv` virtualenvs: creation, dependency resolution, installation, streaming. |
| `app/services/settings_service.py` | The settings table, the environment fallback, and the Fernet encryption of the sensitive keys. |
| `app/services/backup_service.py` | The in-app backup, in the COPY-block format the restore endpoint understands. |
| `app/models/`, `app/schemas/` | SQLAlchemy models and Pydantic schemas, one module per table. |
| `app/templates/`, `app/static/` | The Jinja2 pages and the Tailwind bundle. |
| `app/script_templates.py` | The 19 built-in templates, as source strings. |
| `cronator_lib/` | The library every script imports: logging, artifacts, notifications, timing, context. |
| `alembic/versions/` | The migrations, one linear chain. Check `alembic heads` before adding one. |
| `tests/stateless/` | Pure unit tests, no database, no client. |
| `tests/stateful/` | The fixtures and the full API surface. |
| `tests/pg/` | A subset re-run against a real PostgreSQL, to catch SQLite-only assumptions. |
| `tests/ui/` | Playwright flows and their baseline screenshots. |

## Traps

- **The test image caches the source.** After editing anything under `app/`,
  `tests/` or the `Dockerfile`, run
  `docker compose -f docker-compose.test.yml build tests` before running the
  suite. Without it the container runs the old code and the tests pass
  against the wrong version.
- **`update_job()` must be called on every path that touches the schedule.**
  Enable, disable, edit, bulk action and revert all have to reach
  `scheduler_service.update_job()`. Miss one and the database shows the new
  cron expression while the live job keeps firing on the old one.
- **`ADMIN_PASSWORD` and `SECRET_KEY` have no defaults.** The settings model
  requires them, and it raises at startup if either still holds the
  `.env.example` placeholder. `SUPPRESS_CONFIG_WARNINGS=1` silences the
  length warnings, not that check. The CI jobs set both variables in the
  workflow environment for the same reason.
- **Never use a flat `asyncio.sleep()` after triggering a run.** A test that
  starts a script and then asserts on it is flaky on a slow runner. Poll
  `last_run_status` on `/api/scripts/{id}` with an explicit set of terminal
  statuses (`success`, `failed`, `cancelled`, `timeout`, `skipped`); `None`
  compares equal to `None`, so a "any non-running" check returns at once.
- **Every `DateTime` column declares `timezone=True`.** A bare `DateTime()`
  drifts from the PostgreSQL `TIMESTAMPTZ` column and `alembic check` then
  reports a phantom migration. A stateless test enforces this across the
  whole model metadata.
- **`tests/pg/` is a sibling of `tests/stateful/`, not a descendant.** Pytest
  only walks up a test file's own directory, so `tests/pg/conftest.py` has
  to re-export the fixtures it needs from `tests/stateful/conftest.py`. A
  new DB fixture has to be added to that re-export list as well, or the
  PostgreSQL job fails with "fixture not found".
- **The failure alert throttle uses its own column.** `last_failure_alert_at`
  is separate from `last_alert_at` on purpose: a success alert writes
  `last_alert_at`, and sharing the column let a success reset the failure
  window and silence the alert for a script that is genuinely broken.
- **The child process gets a minimal, explicit environment.** Only `PATH`,
  `HOME`, `LANG`, `TZ`, the Oracle client variables, the `CRONATOR_*`
  context variables and the script's own `environment_vars` are passed. No
  ambient credential of Cronator's own reaches a script.
- **Two different registries hold the running processes.**
  `executor_service.running_processes` holds the script's own process;
  `environment_service._active_processes` holds the `uv` subprocess. The
  graceful shutdown kills both, and the executor's dictionary never contains
  an environment setup.
- **The failure path rolls the session back first.** A failed commit leaves
  the session dirty, and the next query raises the same error again, which
  skips `close_stream()` and leaves the execution stuck at `running` until
  the next restart. Keep the rollback where it is.
- **Ruff ignores `tests/**` for the line length only.** `F401`, `F841` and
  `F541` still fire on test files, and the CI lint job blocks the merge on
  them.
- **The compose validation job stubs `.env` from `.env.example`.**
  `docker compose config` exits 1 when `env_file: .env` points at a missing
  file, so that step in `.github/workflows/ci.yml` has to stay.
- **The hadolint job only fails on ERROR-level findings.**
  `failure-threshold: error` in `.github/workflows/ci.yml` means a warning
  such as SC2086 or DL3008 will not stop the build. The action itself is
  referenced by the tag `hadolint/hadolint-action@v3.1.0`, so the job can
  also break for reasons that have nothing to do with the Dockerfile.

- **The MCP mount is a catch-all and must stay last.** `app.mount("/",
  build_mcp_app())` in `app/main.py` only works because every real route
  (`/health` included) is registered before it; move it up and the MCP
  sub-app swallows them. The sub-app registers its own route at `/mcp`,
  so mounting it under a `/mcp` prefix instead would move the endpoint to
  `/mcp/mcp`. Its session manager's `run()` may be called only once per
  instance: the lifespan owns the single production call, and the stateful
  MCP tests build a fresh sub-app per test rather than re-running it.
- **MCP mutations go through the same doors as REST.** Tools delegate to
  the endpoint functions in `app/api/scripts.py` / `app/api/executions.py`
  (file writes, versions, audit log, git mirror ride along) and mutating
  tools enforce `require_admin` in-process. The only hand-rolled paths are
  `run_script` (the REST endpoint sits behind a rate-limit decorator;
  MCP runs record `triggered_by="mcp:<user>"`) and `set_script_enabled`,
  which must still call `scheduler_service.update_job()` like every other
  schedule-touching path. Never return `environment_vars` values from a
  tool — keys only.

- **Swarm and Helm must stay singletons.** `docker-stack.yml` pins
  `replicas: 1` with `order: stop-first`, and the Helm chart fails its
  own templates when `replicaCount != 1` (unless
  `allowUnsafeMultipleReplicas` is set on purpose) — two schedulers
  against one database double-fire every cron job (see "Scaling
  limits" in `docs/DEPLOYMENT.md`). The chart's image tag defaults to
  its `appVersion`; bump `version` and `appVersion` in
  `charts/cronator/Chart.yaml` together on release, and the stack
  file's `CRONATOR_IMAGE_TAG` default and `docker-compose.yml`'s
  cronator `image:` tag with them — all three pins must move together.

- **`environment_vars` values never cross the admin boundary.** REST
  script/version reads redact the field for non-admins
  (`_redact_env_vars` in `app/api/scripts.py`), the version page gates
  its env block on `is_admin`, and MCP tools return key names only.
  Any new surface that serializes a callback must apply the same rule.
- **API token modes are load-bearing strings.** `verify_token` returns
  `api-token-ro:<name>` for read-only tokens and `user_is_admin` keys
  off that prefix — rename one without the other and read-only tokens
  silently become admin. Token create/revoke must stay logged with the
  actor (`revoked_by` on the row).
- **Supply chain is pinned; bump deliberately.** Dockerfile images are
  digest-pinned and downloads (Node tarball, Oracle zip)
  checksum-verified — a red build on checksum mismatch is the pin
  working, not a bug: recompute, bump, rebuild. CI runs `pip-audit`
  over the frozen lock and blocks on findings; upgrade flagged
  packages with `uv lock --upgrade-package <name>` and re-audit
  before release.

- **Deploying Cronator itself (not developing it) follows
  `docs/AGENT_DEPLOYMENT.md`.** That runbook is written to be executed
  literally by an agent: path choice, secret generation, health gates,
  MCP token smoke test, stop conditions. Do not improvise port/secret
  handling or skip its verification steps when asked to "just deploy it".

## Style / safety rails

- **Comments explain why, never what.** The codebase holds to this, and the
  comments are usually about a failure mode that has already happened. Keep
  it that way.
- **Every endpoint that changes state takes `require_admin`,** including the
  HTML action routes in `app/api/pages.py`. The whole router is authenticated
  at the include in `app/api/__init__.py`; do not add an endpoint that
  escapes it, and do not add a second router without the dependency.
- **A new secret goes into `SENSITIVE_KEYS`** in
  `app/services/settings_service.py`, or it sits in the database in
  plaintext.
- **The interface must not promise isolation the code does not provide.**
  Scripts share the `cronator` OS user and the filesystem; there is no CPU
  or memory limit per script. `docs/SECURITY.md` says so explicitly, and
  any new copy has to agree with it.
- **The name of a script becomes a directory name.** The schema allows
  letters, digits, `_` and `-` only, and the name cannot start or end with
  `-` or `_`.
- **A run is a row in `executions`.** Any new outcome gets a status, a
  `finished_at` and a duration, or the history and the metrics drift apart.
- **The `house style` job on every push is the CI gate for the repo rules**
  (`.github/workflows/house-style.yml`, the checker lives in the
  `aa-blinov/golden-repo` action). CI being green is not enough: check
  that job before calling work done. It fails `hard` on things a rebuild
  quietly breaks — for example HS043, a generated file such as
  `app/static/output.css` that lost its trailing newline in a
  `--minify` build. After any rebuild of generated artifacts, check the
  file still ends with `\n` (`tail -c 1 | xxd`) before committing, and
  re-run the check locally when the action allows it.

## Where the product truth lives

`PRODUCT.md` holds it. Read it before changing what the product does, and
write the change there when the behaviour changes.
