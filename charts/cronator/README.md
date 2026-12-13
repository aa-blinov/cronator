# Cronator Helm chart

Deploys Cronator — the single-process Python script scheduler — as one
pod against an **external PostgreSQL** you provide.

Verification status: `helm lint` clean and `helm template` exercised
for defaults, `database.url`, `existingSecret`, Ingress,
persistence-off and both replica guards. **Not yet deployed to a real
cluster** — no cluster was available in the development environment
(kind/kubeadm attempts failed on nested-container limits, unrelated
to the chart). First real-cluster deploy should treat the chart as
render-verified only: watch the first rollout and health probes. The chart ships no
database: bring RDS / Cloud SQL / CNPG / a plain PostgreSQL workload of
your own. The image carries `asyncpg`, so PostgreSQL is the supported
external database.

## Singleton by design

Cronator's scheduler, executor locks and live-stream state are
in-process. `replicaCount` is therefore enforced to 1 (set
`allowUnsafeMultipleReplicas=true` only to accept duplicate cron
executions), upgrades use a `Recreate` strategy, and persistence is a
single `ReadWriteOnce` PVC mounted into the five directories the app
writes to (`scripts`, `envs`, `logs`, `data`, `backups`). See
"Scaling limits" in `docs/DEPLOYMENT.md` in the repository.

## Install

```bash
helm install cronator ./charts/cronator \
  --set auth.adminPassword='...' \
  --set auth.secretKey='...' \
  --set database.host=postgres.example.com \
  --set database.password='...'
```

The chart is installed from a repository checkout (it is not yet
published to a chart registry). Upgrade with the same values:

```bash
helm upgrade cronator ./charts/cronator \
  --set auth.adminPassword='...' \
  --set auth.secretKey='...' \
  --set database.host=postgres.example.com \
  --set database.password='...'
```

`auth.adminPassword`, `auth.secretKey` and the database coordinates
are required — the chart fails fast without them rather than deploying
an instance that refuses to start on placeholder secrets. Prefer
`existingSecret` (a Secret you manage with `ADMIN_PASSWORD`,
`SECRET_KEY`, `DATABASE_URL`) in real clusters, and keep the chart's
own Secret for local installs only.

`database.url` overrides the composed URL (use it when the password
needs URL-encoding). `image.tag` empty means `Chart.appVersion`; the
default repository is the published `ghcr.io/aa-blinov/cronator`.

Ingress is off by default; enable with `ingress.enabled=true` and set
`ingress.hosts` / `ingress.tls` for your domain. Cronator does not
terminate TLS — the Ingress (or whatever fronts the Service) should.

## Values

| Key | Default | Purpose |
| --- | --- | --- |
| `replicaCount` | `1` | Enforced singleton; >1 needs `allowUnsafeMultipleReplicas` |
| `image.repository` / `image.tag` | `ghcr.io/aa-blinov/cronator` / chart appVersion | Published release image |
| `port` | `8080` | Container port (`PORT` env) |
| `service.type` / `service.port` | `ClusterIP` / `80` | Front door to the pod |
| `ingress.enabled` | `false` | Optional Ingress (TLS terminated upstream) |
| `database.host` / `port` / `name` / `username` / `password` | — | External PostgreSQL coordinates |
| `database.url` | `""` | Full `DATABASE_URL` override |
| `auth.adminUsername` | `admin` | Seeded admin user name |
| `auth.adminPassword` | **required** | Seeded admin password (Secret) |
| `auth.secretKey` | **required** | Encrypts stored secrets (Secret); losing it loses them |
| `existingSecret` | `""` | Bring-your-own Secret instead of the chart's |
| `env` | `{}` | Extra non-secret env vars (e.g. `LOG_FORMAT: json`) |
| `persistence.enabled` / `size` | `true` / `5Gi` | Single RWO PVC across the five writable dirs |
| `resources` | 250m–2 CPU, 512Mi–2Gi | Pod requests/limits (scripts share the budget) |
| `strategy.type` | `Recreate` | Singleton-safe upgrades |

The entrypoint starts as root to fix volume ownership, then drops to
the `cronator` user (uid 1000) itself — hence `fsGroup: 1000` and no
`runAsNonRoot` in the defaults.
