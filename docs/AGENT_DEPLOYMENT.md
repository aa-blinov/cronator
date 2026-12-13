# Agent Deployment Runbook

For an AI agent (OpenCode, Claude Code, or similar) deploying Cronator
from zero, by itself, following these steps literally. Human reference
behind this runbook: [DEPLOYMENT.md](DEPLOYMENT.md).

## Contract

- Verify every step's expected output before moving on. If an expected
  result does not appear, stop and report the actual output — do not
  improvise past a failed precondition.
- Never print secret values (`ADMIN_PASSWORD`, `SECRET_KEY`, DB
  passwords, API tokens) into chat or logs. Refer to them by name.
  Never commit `.env` or a token anywhere.
- Never overwrite an existing deployment's data directories, `.env`,
  or database without explicit human confirmation. If the target
  directory already contains a Cronator `.env` or a populated
  `data/`/`postgres_data`, stop and ask.
- Exactly one Cronator instance may run against a database (the
  scheduler is in-process — two instances double-fire every cron
  job). Never start a second copy "to test" against the same DB.

## 0. Pick the path

| Situation | Path |
| --- | --- |
| Default: single host, bundled PostgreSQL | §3 Compose |
| PostgreSQL already exists (managed/internal) | §4 Compose + external DB |
| Docker Swarm cluster available | §5 Swarm |
| Kubernetes cluster + `helm` available | §6 Helm |

## 1. Preflight

```bash
docker --version && docker compose version
curl -fsS http://localhost:8080/health || true   # must NOT answer yet (port free)
```

- Docker missing or daemon unreachable → stop, report. Do not install
  Docker yourself unless the human asked for the whole host setup.
- Something already answers on the target port → stop and ask (either
  Cronator is already deployed there, or the port is taken; pick a
  free `PORT` in `.env` instead of killing the other process).
- Helm path additionally: `helm version` and `kubectl config current-context`
  — if the context looks like production and the human did not name
  it, stop and confirm.

Generate the three secrets now (store them only in `.env` / Secret
objects, never in chat):

```bash
openssl rand -hex 32   # ADMIN_PASSWORD candidate
openssl rand -hex 32   # SECRET_KEY (keep forever; losing it loses stored secrets)
openssl rand -hex 16   # POSTGRES_PASSWORD (bundled DB only)
```

PowerShell (no openssl):
`$b=New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Fill($b); ($b|%{$_.ToString('x2')}) -join ''`

## 2. Compose: bundled PostgreSQL (default)

```bash
git clone https://github.com/aa-blinov/cronator.git && cd cronator
cp .env.example .env
# set ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD in .env to the
# generated values (edit the file; never echo them)
docker compose pull
docker compose up -d
```

`pull` fetches the last tagged release image (fast). `--build`
instead compiles this checkout (minutes; needed only when deploying
unreleased code). Wait for health (up to ~2 min on first start while
migrations run):

```bash
for i in $(seq 1 40); do curl -fsS http://localhost:8080/health && break; sleep 3; done
```

Expected: JSON with `"status":"healthy"`, `"version"` present,
`components.database` healthy, `components.migrations` current ==
head, pending false. Then:

- `curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/login` → `200`
- `docker compose ps` → `cronator` healthy, `db` healthy. `db-backup`
  has no healthcheck and only writes at ~02:00 — "running" is normal.

Placeholder secrets in `.env` make the app refuse to start with a
clear error — if `docker compose logs cronator` shows that, the
values were not actually replaced; fix `.env`, recreate
(`docker compose up -d --force-recreate cronator`), recheck.

## 3. Compose: external PostgreSQL

Use when a PostgreSQL already exists. The DB and role must pre-exist
with DDL rights (migrations run on app startup); only PostgreSQL is
supported (asyncpg is in the image).

```bash
export DATABASE_URL=postgresql+asyncpg://user:password@db.example.com:5432/cronator
docker compose -f docker-compose.yml -f docker-compose.external-db.yml up -d
```

The override excludes bundled `db`/`db-backup` entirely and guards
`DATABASE_URL`: unset, the compose command fails immediately with a
clear message. Verify `docker compose -f docker-compose.yml -f docker-compose.external-db.yml config --services`
prints only `cronator`, then health as in §2.
(PowerShell: `$env:DATABASE_URL='...'` before the same command.)

## 4. Swarm

Prerequisites: initialized swarm (`docker swarm init` on the target
host if not already), external PostgreSQL reachable from the swarm
network (see DEPLOYMENT.md for the shared-overlay recipe), and the
GHCR image pullable from the nodes (private mirror:
`CRONATOR_IMAGE=registry.example.com/cronator`).

```bash
export ADMIN_PASSWORD=... SECRET_KEY=...
export DATABASE_URL=postgresql+asyncpg://user:pass@db.example.com:5432/cronator
docker stack deploy -c docker-stack.yml cronator
docker service ls   # cronator_cronator: 1/1
```

Then health-check the published port exactly as in §2. The stack
pins `replicas: 1` with stop-first updates and node-local volumes —
single-node is the honest target; do not "scale it up" to test.

## 5. Helm

```bash
helm install cronator ./charts/cronator \
  --set auth.adminPassword='...' \
  --set auth.secretKey='...' \
  --set database.host=postgres.example.com \
  --set database.password='...'
kubectl -n default rollout status deploy/cronator
```

The chart fails fast on missing secrets/DB coords and on
`replicaCount != 1` — those failures are the guard working, fix the
values, don't bypass them. If the values contain secrets beyond a
local install, prefer a pre-created Secret + `existingSecret`.
Verify: rollout complete, pod logs clean, then
`kubectl port-forward svc/cronator 8080:80` and the §2 health check.

## 6. Verify (all paths)

1. `/health` healthy with migrations at head.
2. `/login` returns 200; signing in with the generated admin
   credentials lands on the dashboard (303 → `/`).
3. Smoke script through the MCP endpoint (also proves the token):
   mint an API token and call tools:

   ```bash
   TOKEN=$(curl -s -u admin:'<ADMIN_PASSWORD>' -X POST \
     -H 'Content-Type: application/json' \
     -d '{"name":"agent-smoke","mode":"admin"}' \
     http://localhost:8080/api/tokens | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
   curl -s -u admin:'<ADMIN_PASSWORD>' -X POST -H 'Content-Type: application/json' \
     -d '{"name":"agent-smoke-test","content":"print(12345)\n"}' \
     http://localhost:8080/api/scripts >/dev/null
   ```

   Then call MCP `tools/call` with `run_script`, then
   `wait_for_execution`. Expected: status `success`, stdout contains
   `12345`. Delete the smoke script afterwards and report the token
   NAME (never the value) so the human can revoke it in Settings.

   If `/mcp` answers 404, the running image predates the MCP server
   (the pull path serves the last tagged release; MCP landed after
   0.2.0, so pre-0.3.0 images 404 here). Verify the run through REST instead: `POST
   /api/scripts/{id}/run`, then poll `GET /api/executions/{id}` until
   a terminal status and confirm `12345` in `stdout`. Or rebuild
   from the checkout (`docker compose up -d --build`) and redo the
   MCP calls.

## 7. Connect MCP clients (optional, after §6)

OpenCode (global, header auth; `oauth:false` is required because
Cronator authenticates with Bearer tokens, not OAuth):

```bash
opencode mcp add cronator --global --url http://localhost:8080/mcp \
  --header 'Authorization=Bearer {env:CRONATOR_MCP_TOKEN}'
opencode mcp list   # expect: cronator connected
```

Set `CRONATOR_MCP_TOKEN` in the environment OpenCode runs in (a
long-running service picks env changes up only after its restart —
an inline header in the global config works live but puts the token
in that file; either is acceptable on the operator's own machine).
In the chart/secret-file setups prefer `{env:...}` / a mounted
secret. Generic MCP clients: `{"url": "http://<host>:8080/mcp",
"headers": {"Authorization": "Bearer ctk_…"}}` over streamable HTTP.

## 8. Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Health never answers; logs show placeholder error | `.env` values not replaced | Fix `.env`, recreate the service |
| `password authentication failed` (DB) | Wrong user/password, or external DB role missing | Check `DATABASE_URL` user exists on that server; recreate the DB role |
| Port already in use | Something on `PORT` | Choose another `PORT` in `.env`; never kill unknown processes |
| Compose: `invalid volume specification: 'E:\...'` | Daemon without Windows file sharing (non-Desktop engines) | Use named volumes instead: temp override with `volumes: !override` listing named volumes for the five app dirs (same snippet shape as a swarm test override) |
| Swarm deploy fails on interpolation | Missing exported variable | Export `ADMIN_PASSWORD`, `SECRET_KEY`, `DATABASE_URL` in the deploy shell (guard messages name the variable) |
| Helm template fails on secrets/replicas | Guard working as designed | Supply the values / keep `replicaCount: 1` |
| Script env install fails offline | No PyPI egress | Set `UV_INDEX_URL` to the internal mirror or `UV_NO_INDEX=true` with a pre-seeded cache (DEPLOYMENT.md) |

## 9. Rollback / teardown

- Compose: `docker compose down` (keeps bind data; add `-v` only if
  the human wants the bundled DB volume destroyed too).
- Swarm: `docker stack rm cronator`.
- Helm: `helm uninstall cronator` (PVC by default survives; delete
  it explicitly only when asked).
