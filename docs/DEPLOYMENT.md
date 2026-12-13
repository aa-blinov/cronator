# Deployment

## Production: Docker Compose

```bash
git clone https://github.com/aa-blinov/cronator.git
cd cronator
cp .env.example .env
# set ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD in .env — see
# CONFIGURATION.md for what each one does and why the app refuses to
# start on the placeholder values

docker compose up -d
```

`docker compose up -d` brings up three services:

| Service    | Image                | Role |
| ----------- | --------------------- | ------ |
| `db`        | `postgres:16-alpine`  | Not exposed to the host (no `ports:` mapping) — reachable only from `cronator-network` |
| `cronator`  | built from `Dockerfile` | The app itself; waits for `db`'s healthcheck before starting |
| `db-backup` | `postgres:16-alpine`  | A shell loop that `pg_dump`s daily at ~02:00 and prunes backups older than `BACKUP_RETENTION_DAYS` |

Alembic migrations run automatically as part of the app's startup
(`lifespan` in `app/main.py`), before uvicorn starts accepting connections
— so the container healthcheck passing already implies migrations
succeeded.

## External PostgreSQL (Compose)

`docker-compose.yml` defaults `DATABASE_URL` to the bundled `db`
service, but the value is overridable: set `DATABASE_URL` in `.env` (or
export it in the shell) and Compose uses yours instead:

```bash
export DATABASE_URL=postgresql+asyncpg://user:password@db.example.com:5432/cronator
docker compose up -d
```

Two ways to run it, from strictest to loosest:

```bash
# Bundled services excluded entirely (recommended for external DBs):
export DATABASE_URL=postgresql+asyncpg://user:password@db.example.com:5432/cronator
docker compose -f docker-compose.yml -f docker-compose.external-db.yml up -d

# Or just point DATABASE_URL at the external server and let the
# bundled db sit idle: docker compose up -d --no-deps cronator
```

The override profiles `db`/`db-backup` out and resets cronator's
`depends_on`, so the stack is exactly one service; its `DATABASE_URL`
is guarded, so forgetting to set it fails the compose command instead
of silently falling back to the bundled database. Only
PostgreSQL is a supported external database — `asyncpg` is the driver
in the image. The database and role must already exist, and the role
needs rights to create the schema: migrations run automatically on
app startup, exactly as with the bundled service. The in-app backup
job and the `db-backup` sidecar's `pg_dump` behave the same against an
external server; restoring a `pg_dump` file into it works through the
usual restore endpoint rules (see [Operations](OPERATIONS.md)).

## Docker Swarm

For a small single-host cluster, `docker-stack.yml` (repository root)
deploys the published GHCR image against an **external** PostgreSQL —
there is deliberately no database service in the stack:

```bash
export ADMIN_PASSWORD=... SECRET_KEY=...
export DATABASE_URL=postgresql+asyncpg://user:pass@db.example.com:5432/cronator
docker stack deploy -c docker-stack.yml cronator
```

(PowerShell: the same three as `$env:ADMIN_PASSWORD='...'`, etc.)

The three variables are guarded in the stack file, so forgetting one
fails the deploy instead of crashlooping the service; substitution
happens in the deploy shell (Docker ≥ 23 `docker stack deploy`). The
image tag is pinned via `CRONATOR_IMAGE_TAG` (default `0.3.0` — bump
it per release) and the published port via `CRONATOR_PORT`.

Two properties are load-bearing, not tuning knobs:

- **`replicas: 1` with `order: stop-first`.** The scheduler is
  in-process (see [Scaling limits](#scaling-limits) below); a second
  task — even briefly, during a rolling update — would fire every cron
  job twice. Upgrades therefore stop the old task before starting the
  new one.
- **Node-local volumes.** `scripts`, `envs`, `logs`, `data` and
  `backups` are named volumes, which live on one node. Treat the
  swarm target as a single bigger host; on a multi-node cluster pin
  the service with a placement constraint (e.g.
  `placement.constraints: [node.labels.cronator == true]`) so the
  volumes stay where the task is.

If your PostgreSQL already runs as a swarm service in another stack,
join both stacks to one pre-existing attachable overlay network (the
commented block in `docker-stack.yml` shows how) and use its service
name as the `DATABASE_URL` host.

## Kubernetes (Helm)

`charts/cronator/` deploys the same single instance to Kubernetes,
again against an external PostgreSQL — the chart ships no database:

```bash
helm install cronator ./charts/cronator \
  --set auth.adminPassword='...' \
  --set auth.secretKey='...' \
  --set database.host=postgres.example.com \
  --set database.password='...'
```

The same singleton constraints apply and are enforced by the chart:
`replicaCount` must be 1 (the template fails otherwise unless
`allowUnsafeMultipleReplicas` is set knowingly), upgrades use a
`Recreate` strategy, and `scripts`/`envs`/`logs`/`data`/`backups` are
five `subPath` mounts of one `ReadWriteOnce` PVC. Credentials land in
a chart-managed Secret (`existingSecret` switches to one you manage,
which is the right choice beyond local installs); the chart refuses
to render with empty passwords rather than deploying an instance that
would refuse to start. Ingress is off by default — enable it and
terminate TLS there, same as with the reverse proxy below. Full
value list: `charts/cronator/README.md`.

Verification notes: the Swarm stack was exercised on a single-node
local swarm (deploy, health, and a stop-first service update where
the new task provably started only after the old one shut down).
The Helm chart is render-verified (lint + template matrix) but has
not yet run on a real cluster — no cluster was available to the
development environment; treat the first real deploy accordingly.

## Closed perimeter (no egress)

For air-gapped or otherwise egress-free networks, the moving parts are:
bring the image in, keep package installs inside, and keep secrets out
of plain environment variables where your platform supports files.

**Image.** Build (or pull the GHCR release) in a connected zone, then
transfer it: `docker save cronator:<version> | <transfer> | docker load`
on the perimeter host, or mirror it into your private registry. Point
the deployment at the mirror — Swarm via `CRONATOR_IMAGE` (see
`docker-stack.yml`), Helm via `image.repository`, Compose by tagging
the loaded image `cronator:...` per your build. The Dockerfile pins
every base/tool image by digest and verifies SHA-256 for the Node.js
and Oracle downloads, so a mirrored build is reproducible; a checksum
mismatch failing the build is the pin working. Release images carry
SBOM/provenance attestations (`docker buildx imagetools inspect`).

**Package installs.** Script virtualenvs are built by `uv` at first
run. With no egress, either point `UV_INDEX_URL` at your internal
mirror (Nexus/Artifactory/devpi/…) so installs resolve inside, or set
`UV_NO_INDEX=true` and pre-seed the uv cache / existing `envs` volume
in the transfer bundle. Python interpreters for non-default script
versions download on first use into `envs/.python` — pre-seed by
running each version once before cutting egress, or stick to the
image's Python 3.12. The app itself needs no egress at runtime: no
telemetry, no update checks, fonts/editor are vendored. Optional
outbound integrations (SMTP, webhook URLs, the scripts git remote)
are operator-configured endpoints — point them at internal services
or disable them.

**Secrets.** `ADMIN_PASSWORD`, `SECRET_KEY` and `DATABASE_URL` can be
supplied from files (`*_FILE`) for Docker secrets / Kubernetes secret
volumes instead of plain env — see
[Configuration](CONFIGURATION.md#logging). Issue **read-only** API
tokens to monitoring integrations instead of full-access ones
(Settings → API Tokens); creation and revocation record the actor.
`SECRET_KEY` stays outside the database by design: backup dumps carry
only Fernet ciphertext, so protect the key itself separately.

**Hardened Compose.** `docker-compose.hardened.yml` layers a
read-only root filesystem, `cap_drop: ALL` (keeping only the
entrypoint's CHOWN/SETUID/SETGID/FOWNER), `no-new-privileges` and a
tmpfs `/tmp` over the standard stack — bind-mounted data stays
writable, everything else is immutable at runtime. Note the limits
honestly: scripts still run as the app user with the app's filesystem
view. Combine with the Landlock sandbox in Settings for filesystem
isolation of script processes; network/CPU/memory per script remain
unrestricted regardless (see [Security](SECURITY.md#script-execution-model)).

**TLS.** Terminate at your internal proxy as usual; the session
cookie turns `Secure` automatically behind `X-Forwarded-Proto: https`,
and HSTS applies. For the MCP endpoint, set `MCP_ALLOWED_HOSTS` when
the public hostname is fixed to enable DNS-rebinding protection.

## Reverse proxy / TLS

Cronator doesn't terminate TLS itself. Put it behind nginx, Caddy, or
Traefik, and forward to `http://<host>:${PORT}`. The app already sets HSTS
and a restrictive CSP via `SecurityHeadersMiddleware`, so once TLS is
terminated upstream, no further header configuration is needed on the proxy
side for those.

## Log rotation

Two independent layers are capped, and both need attention if you change
how logging is configured:

1. **`cronator.log`** (`RotatingFileHandler`, `app/main.py`) — 10MB × 5
   backups, 60MB max. Bind-mounted to `./logs` on the host.
2. **Container stdout** (`docker-compose.yml`'s `logging:` block per
   service) — `json-file` driver, capped at 10MB × 5 files for `cronator`
   and `db`, 5MB × 3 for `db-backup`. Without this, Docker's default
   json-file driver has **no size cap at all**, and
   `/var/lib/docker/containers/<id>/<id>-json.log` on the host grows
   unbounded — this got more relevant once uvicorn's access logs were
   repointed at the same handlers as the rest of the app (see
   [Configuration → Logging](CONFIGURATION.md#logging)), since that's more
   volume flowing to stdout than before.

A test (`tests/stateless/test_dockerfile_lint.py::test_all_services_cap_container_log_growth`)
asserts every service in `docker-compose.yml` has a `logging` block with
`max-size` set, so a future service added without one fails CI locally
(it's skipped inside the Docker test container itself, since
`docker-compose.yml` is excluded from the build context by `.dockerignore`
— run `pytest tests/stateless/ -v` on the host to exercise it).

## Resource sizing

- **PostgreSQL**: ships with defaults (`max_connections=100`,
  `shared_buffers=128MB`). The app's own pool caps out at 30 connections
  (`DB_POOL_SIZE` + `DB_MAX_OVERFLOW`), leaving headroom for manual
  `psql` access or a second reader. `data_checksums` is off by default
  (the postgres image's own default) — enabling it requires re-initializing
  the data directory (`--data-checksums` at `initdb` time), so it can't be
  turned on after the fact without a dump/restore.
- **Disk**: `MIN_FREE_SPACE_MB` (default 100MB) gates new script
  executions — see [Operations → Disk space](OPERATIONS.md#disk-space).
  Size the `data`/`envs`/`scripts` volumes for your actual workload: every
  script gets its own virtualenv (tens of MB each), and artifacts +
  execution history accumulate until the daily cleanup job prunes them
  (see [Operations → Retention](OPERATIONS.md#execution-retention)).
- **CPU/memory**: no per-script resource limits exist yet — every script's
  subprocess can use as much CPU/memory as the container has. See
  [Security → Script execution model](SECURITY.md#script-execution-model)
  before running untrusted or unbounded scripts on a shared host.

## Upgrades

```bash
git pull
docker compose up -d --build
```

Migrations run automatically on the new container's startup. There is no
zero-downtime rolling upgrade path — `docker compose up -d --build`
recreates the `cronator` container, so in-flight executions are interrupted
(the container's `CMD exec uvicorn ...` means SIGTERM reaches uvicorn
directly, which runs the FastAPI lifespan shutdown — but a running script
subprocess isn't automatically resumed after restart, and its execution
record needs to be checked/re-run manually if the app didn't get to mark
it finished before shutdown completed).

## Scaling limits

Cronator is designed to run as a single process. Things that would break if
you ran two instances against the same database:

- **APScheduler jobs**: each instance would independently fire every
  enabled script on its own schedule — no leader election, no distributed
  lock across instances (the per-script `asyncio.Lock` in
  `executor_service` only prevents overlap *within one process*).
- **In-memory SSE state**: live log streaming state
  (`ExecutionStreamState`) lives in the process that ran the script; a
  second instance's `/stream` endpoint wouldn't have it and would fall back
  to stored (non-live) output.
- **Install queues**: `environment_service.install_queues` (for streaming
  dependency-install logs) is per-process in-memory state too.

If you need more throughput than one instance provides, the honest answer
today is a bigger single instance, not horizontal scaling — see
[Architecture](architecture.md) for why (no queue/broker, no distributed
state by design).
