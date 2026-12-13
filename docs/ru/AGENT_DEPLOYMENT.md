# Ранбук деплоя для агента

Для ИИ-агента (OpenCode, Claude Code или подобного), деплоящего
Cronator с нуля, самостоятельно, дословно следуя этим шагам.
Человеческая справка за этим ранбуком: [DEPLOYMENT.md](DEPLOYMENT.md).

## Контракт

- Проверяйте ожидаемый вывод каждого шага, прежде чем двигаться
  дальше. Если ожидаемый результат не появился, остановитесь и
  доложите фактический вывод, — не импровизируйте мимо
  проваленного предусловия.
- Никогда не печатайте значения секретов (`ADMIN_PASSWORD`,
  `SECRET_KEY`, пароли БД, API-токены) в чат или логи.
  Ссылайтесь на них по имени. Никогда не коммитьте `.env` или
  токен куда-либо.
- Никогда не перезаписывайте данные существующего деплоя,
  каталоги данных, `.env` или базу без явного подтверждения
  человека. Если в целевом каталоге уже есть Cronator `.env`
  или заполненные `data/`/`postgres_data`, остановитесь и
  спросите.
- Ровно один инстанс Cronator может работать против базы данных
  (планировщик живёт в процессе — два инстанса дважды
  срабатывают на каждую cron-задачу). Никогда не запускайте
  вторую копию «для теста» против той же БД.

## 0. Выбор пути

| Ситуация | Путь |
| --- | --- |
| По умолчанию: один хост, bundled PostgreSQL | §3 Compose |
| PostgreSQL уже существует (управляемая/внутренняя) | §4 Compose + внешняя БД |
| Доступен кластер Docker Swarm | §5 Swarm |
| Доступен кластер Kubernetes + `helm` | §6 Helm |

## 1. Предпроверка

```bash
docker --version && docker compose version
curl -fsS http://localhost:8080/health || true   # ещё НЕ должен отвечать (порт свободен)
```

- Docker отсутствует или демон недоступен → остановитесь,
  доложите. Не устанавливайте Docker сами, если человек не
  просил всю хост-настройку.
- Что-то уже отвечает на целевом порту → остановитесь и
  спросите (либо Cronator там уже развёрнут, либо порт занят;
  выберите свободный `PORT` в `.env`, а не убивайте чужой
  процесс).
- Helm-путь дополнительно: `helm version` и
  `kubectl config current-context` — если контекст выглядит
  как продакшн, а человек его не называл, остановитесь и
  подтвердите.

Сгенерируйте три секрета сейчас (храните только в `.env` /
объектах Secret, никогда в чате):

```bash
openssl rand -hex 32   # кандидат в ADMIN_PASSWORD
openssl rand -hex 32   # SECRET_KEY (хранить вечно; потеря = потеря сохранённых секретов)
openssl rand -hex 16   # POSTGRES_PASSWORD (только bundled БД)
```

PowerShell (без openssl):
`$b=New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Fill($b); ($b|%{$_.ToString('x2')}) -join ''`

## 2. Compose: bundled PostgreSQL (по умолчанию)

```bash
git clone https://github.com/aa-blinov/cronator.git && cd cronator
cp .env.example .env
# задайте ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD в .env
# сгенерированными значениями (правьте файл; никогда не эхотьте их)
docker compose pull
docker compose up -d
```

`pull` тянет последний тегированный релизный образ (быстро).
`--build` вместо этого собирает этот чекаут (минуты; нужно
только при деплое нерелизного кода). Дождитесь health (до ~2 мин
на первом старте, пока идут миграции):

```bash
for i in $(seq 1 40); do curl -fsS http://localhost:8080/health && break; sleep 3; done
```

Ожидается: JSON со `"status":"healthy"`, присутствующим
`"version"`, `components.database` healthy,
`components.migrations` current == head, pending false. Затем:

- `curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/login` → `200`
- `docker compose ps` → `cronator` healthy, `db` healthy. У
  `db-backup` нет healthcheck, и пишет он только около 02:00 —
  «running» это нормально.

Плейсхолдерные секреты в `.env` заставляют приложение
отказаться стартовать с понятной ошибкой — если
`docker compose logs cronator` это показывает, значения на
самом деле не заменены; поправьте `.env`, пересоздайте
(`docker compose up -d --force-recreate cronator`), перепроверьте.

## 3. Compose: внешний PostgreSQL

Используйте, когда PostgreSQL уже существует. База и роль
должны существовать заранее с правами DDL (миграции запускаются
при старте приложения); поддерживается только PostgreSQL
(asyncpg в образе).

```bash
export DATABASE_URL=postgresql+asyncpg://user:password@db.example.com:5432/cronator
docker compose -f docker-compose.yml -f docker-compose.external-db.yml up -d
```

Override исключает bundled `db`/`db-backup` целиком и гейтит
`DATABASE_URL`: не задан — compose-команда падает сразу с
понятным сообщением. Убедитесь, что
`docker compose -f docker-compose.yml -f docker-compose.external-db.yml config --services`
печатает только `cronator`, затем health как в §2.
(PowerShell: `$env:DATABASE_URL='...'` перед той же командой.)

## 4. Swarm

Предусловия: инициализированный swarm (`docker swarm init` на
целевом хосте, если ещё не он), внешний PostgreSQL, достижимый
из swarm-сети (рецепт общей overlay-сети см. в DEPLOYMENT.md),
и GHCR-образ, доступный для pull с узлов (приватное зеркало:
`CRONATOR_IMAGE=registry.example.com/cronator`).

```bash
export ADMIN_PASSWORD=... SECRET_KEY=...
export DATABASE_URL=postgresql+asyncpg://user:pass@db.example.com:5432/cronator
docker stack deploy -c docker-stack.yml cronator
docker service ls   # cronator_cronator: 1/1
```

Затем health-check опубликованного порта ровно как в §2. Стек
пинит `replicas: 1` со stop-first апдейтами и node-local томами —
одноузловость это честная цель; не «масштабируйте» его для теста.

## 5. Helm

```bash
helm install cronator ./charts/cronator \
  --set auth.adminPassword='...' \
  --set auth.secretKey='...' \
  --set database.host=postgres.example.com \
  --set database.password='...'
kubectl -n default rollout status deploy/cronator
```

Чарт падает быстро на отсутствующих секретах/координатах БД и
на `replicaCount != 1`, — эти падения означают, что гард
работает, поправьте значения, не обходите их. Если значения
содержат секреты за пределами локальной установки,
предпочитайте предсозданный Secret + `existingSecret`.
Проверка: rollout завершён, логи пода чисты, затем
`kubectl port-forward svc/cronator 8080:80` и health-check из §2.

## 6. Проверка (все пути)

1. `/health` healthy с миграциями в голове.
2. `/login` возвращает 200; вход сгенерированными
   админ-кредами ведёт на дашборд (303 → `/`).
3. Smoke-скрипт через MCP-эндпоинт (также доказывает токен):
   выпустите API-токен и вызовите тулы:

   ```bash
   TOKEN=$(curl -s -u admin:'<ADMIN_PASSWORD>' -X POST \
     -H 'Content-Type: application/json' \
     -d '{"name":"agent-smoke","mode":"admin"}' \
     http://localhost:8080/api/tokens | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
   curl -s -u admin:'<ADMIN_PASSWORD>' -X POST -H 'Content-Type: application/json' \
     -d '{"name":"agent-smoke-test","content":"print(12345)\n"}' \
     http://localhost:8080/api/scripts >/dev/null
   ```

   Затем вызовите MCP `tools/call` с `run_script`, затем
   `wait_for_execution`. Ожидается: статус `success`, stdout
   содержит `12345`. Удалите smoke-скрипт после и доложите
   ИМЯ токена (никогда значение), чтобы человек мог отозвать
   его в Settings.

   Если `/mcp` отвечает 404, запущенный образ старше
   MCP-сервера (pull-путь отдаёт последний тегированный релиз;
   MCP появился после 0.2.0, поэтому образы до 0.3.0 здесь дают
   404). Проверьте запуск через REST вместо этого: `POST
   /api/scripts/{id}/run`, затем опрашивайте
   `GET /api/executions/{id}` до терминального статуса и
   подтвердите `12345` в `stdout`. Или пересоберите из чекаута
   (`docker compose up -d --build`) и повторите MCP-вызовы.

## 7. Подключение MCP-клиентов (опционально, после §6)

OpenCode (глобально, хедерная аутентификация; `oauth:false`
обязателен, потому что Cronator аутентифицируется
Bearer-токенами, а не OAuth):

```bash
opencode mcp add cronator --global --url http://localhost:8080/mcp \
  --header 'Authorization=Bearer {env:CRONATOR_MCP_TOKEN}'
opencode mcp list   # ожидается: cronator connected
```

Задайте `CRONATOR_MCP_TOKEN` в окружении, в котором работает
OpenCode (долговременный сервис подхватывает изменения env
только после своего рестарта, — инлайн-хедер в глобальном
конфиге работает вживую, но кладёт токен в этот файл; на машине
оператора приемлемо и то и другое). В сетапах с чартом/
секрет-файлами предпочитайте `{env:...}` / примонтированный
секрет. Обобщённые MCP-клиенты: `{"url":
"http://<host>:8080/mcp", "headers": {"Authorization": "Bearer
ctk_…"}}` по streamable HTTP.

## 8. Диагностика проблем

| Симптом | Вероятная причина | Действие |
| --- | --- | --- |
| Health никогда не отвечает; логи показывают плейсхолдерную ошибку | Значения в `.env` не заменены | Поправьте `.env`, пересоздайте сервис |
| `password authentication failed` (БД) | Неверные юзер/пароль или отсутствует роль внешней БД | Проверьте, что пользователь из `DATABASE_URL` существует на том сервере; пересоздайте роль БД |
| Порт уже занят | Что-то на `PORT` | Выберите другой `PORT` в `.env`; никогда не убивайте неизвестные процессы |
| Compose: `invalid volume specification: 'E:\...'` | Демон без Windows file sharing (не-Desktop движки) | Используйте named volumes вместо этого: временный override с `volumes: !override` со списком именованных томов для пяти каталогов приложения (та же форма сниппета, что тестовый swarm override) |
| Swarm-деплой падает на интерполяции | Не экспортирована переменная | Экспортируйте `ADMIN_PASSWORD`, `SECRET_KEY`, `DATABASE_URL` в шелле деплоя (сообщения гвардов называют переменную) |
| Helm-шаблон падает на секретах/репликах | Гард работает как спроектирован | Дайте значения / держите `replicaCount: 1` |
| Установка окружения скрипта падает офлайн | Нет egress на PyPI | Задайте `UV_INDEX_URL` на внутреннее зеркало или `UV_NO_INDEX=true` с предзаполненным кэшем (DEPLOYMENT.md) |

## 9. Откат / снос

- Compose: `docker compose down` (bind-данные остаются; `-v`
  добавляйте, только если человек хочет ещё и том bundled-БД
  уничтожить).
- Swarm: `docker stack rm cronator`.
- Helm: `helm uninstall cronator` (PVC по умолчанию выживает;
  удаляйте его явно только по просьбе).
