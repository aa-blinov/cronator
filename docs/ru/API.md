# Справочник API

Каждый эндпоинт ниже требует HTTP Basic Auth
(`Authorization: Basic base64(username:password)`), кроме
`/api/locale`, `/health` и `/metrics`. Сверху на этом каждый
`POST`/`PUT`/`DELETE` эндпоинт требует роль `admin` — учётка
`viewer` получает `403` на всех них и `200` на каждом `GET`
(см. [Безопасность → RBAC](SECURITY.md#rbac)). FastAPI также
отдаёт интерактивные доки на `/docs` (Swagger UI) и `/redoc` —
эта страница их curl-ориентированный компаньон, организованный
по ресурсам, с «почему», не очевидным из одной схемы.

```bash
curl -u admin:password http://localhost:8080/api/scripts
```

## Скрипты (`/api/scripts`)

| Метод и путь | Назначение |
| ------------ | ---------- |
| `GET /`                              | Список скриптов (пагинация, `?enabled=`, `?search=` по имени/описанию/крону/содержимому) |
| `GET /{id}`                          | Полная карточка скрипта, включая `last_run_status`, `next_run_at`, `last_alert_at` |
| `POST /`                             | Создать. Если `path` опущен, пишет `content` в `scripts/<name>/script.py`; если задан `dependencies`, в ответе `needs_install: true` — следом вызовите `POST /{id}/install` |
| `PUT /{id}`                          | Обновить. Переименование, смена зависимостей/python_version или содержимого/крона имеют побочные эффекты — см. ниже |
| `DELETE /{id}`                       | Блокируется с `409`, пока скрипт выполняется |
| `POST /{id}/duplicate`               | Копирует все редактируемые поля, форсит `enabled=false`, автоматически суффиксит имя (`-copy`, `-copy-2`, ...) |
| `POST /{id}/run`                     | Ручной запуск (rate-limited: 5/мин). Возвращает `execution_id` сразу — запуск идёт в фоне |
| `POST /{id}/test`                    | То же, что `/run`, но помечает выполнение `is_test=true`; `409`, если уже выполняется (rate-limited: 10/мин) |
| `POST /{id}/rerun`                   | То же, что `/run`, семантически «снова» из истории UI |
| `POST /{id}/toggle`                  | Переключить `enabled`, перепланировать (или снять) задачу APScheduler |
| `POST /{id}/rebuild-env`             | Пересоздаёт venv с нуля (rate-limited: 3/мин — дорого) |
| `POST /{id}/install`                 | Стартует установку зависимостей в фоне; вывод смотрите через `GET /{id}/install-stream` (SSE) |
| `GET /{id}/packages`                 | Установленные пакеты в venv скрипта |
| `POST /validate-dependencies`        | Сухой прогон разрешения зависимостей без сохранения |
| `POST /validate-script`              | Проверка синтаксиса + Ruff (только `E9,F63,F7,F82` — неопределённые имена, синтаксические ошибки) — удобство UI, а не граница безопасности (см. [Безопасность](SECURITY.md#модель-выполнения-скриптов)) |
| `GET /{id}/versions` / `/{id}/versions/{n}` | История содержимого, дедуплицированная по хэшу, — сохранение, не меняющее содержимое/deps/python_version, новую версию не создаёт |
| `POST /{id}/revert/{version_number}` | Восстанавливает содержимое/deps/cron/timeout старой версии и **перепланирует задачу APScheduler**, если cron-выражение изменилось |
| `GET /{id}/audit`                    | По-полевый журнал изменений (старое значение → новое, кто) |
| `POST /bulk/{action}`                | `action` — одно из `enable`/`disable`/`delete`. Результат по ID (`succeeded`/`failed`) — никогда не всё-или-ничего, поэтому один выполняющийся скрипт, блокирующий удаление, не останавливает остальные |
| `GET /templates`                     | 19 встроенных шаблонов (см. главный [README](../../README.md#templates)) |

**Побочные эффекты на `PUT /{id}`:** смена `cron_expression`
или `enabled` вызывает `scheduler_service.update_job()`
(перепланирует живую задачу APScheduler). Смена `content`,
`dependencies` или `python_version` создаёт снимок
`ScriptVersion` и ставит `needs_install: true` в ответе.
Смена `name` перерегистрирует скрипт под новым именем во
внутреннем маппинге `environment_service`. Каждое изменение
поля записывается в аудит-лог (`/api/scripts/{id}/audit`).

## Выполнения (`/api/executions`)

| Метод и путь | Назначение |
| ------------ | ---------- |
| `GET /`                                  | Список (пагинация, `?script_id=`, `?status=`, `?search=` по stdout/stderr/имени скрипта) |
| `GET /stats`                             | Агрегатные счётчики + success rate + средняя длительность, опционально скоуп `?script_id=` |
| `GET /{id}`                              | Карточка; `?include_logs=false` убирает stdout/stderr из ответа |
| `GET /{id}/logs/{stdout\|stderr}`        | Plain text, `?tail_lines=N`, `?download=true` для ответа `Content-Disposition: attachment`. Читает из живого in-memory буфера, пока выполнение идёт, иначе откатывается на сохранённое значение в БД |
| `GET /{id}/stream`                       | Server-Sent Events, живой вывод во время выполнения. Поддерживает `Last-Event-ID` для переподключения и продолжения |
| `POST /{id}/cancel`                      | Работает, только если выполнение всё ещё `RUNNING` и приложение всё ещё держит живой хэндл процесса на него |
| `DELETE /{id}`                           | Блокируется с `400`, пока `RUNNING` |
| `DELETE /` (bulk, по возрасту)           | `?days=30&script_id=` — удаляет не запущенные выполнения старше N дней |
| `GET /{id}/artifacts` / `/{id}/artifacts/{artifact_id}` | Список / скачивание сохранённого файла артефакта |
| `DELETE /{id}/artifacts/{artifact_id}`   | Также декрементит счётчики `artifacts_count`/`artifacts_size_bytes` выполнения |

## Настройки (`/api/settings`)

| Метод и путь | Назначение |
| ------------ | ---------- |
| `GET /`                          | Текущие нечувствительные настройки (пароли/URL вебхука никогда не возвращаются открытым текстом в модели ответа этого эндпоинта) |
| `POST /update`                   | Частичное обновление — меняются только поля, присутствующие в теле. Пишет в БД (см. [Конфигурация → Приоритет](CONFIGURATION.md#приоритет)), а не в `.env` |
| `GET /scheduler-status`          | Состояние APScheduler + список задач |
| `POST /reload-scheduler`         | Перестраивает каждую задачу из БД с нуля |
| `POST /test-email` / `/test-webhook` | Отправляет тестовое уведомление через текущий настроенный канал, не дожидаясь настоящей неудачи |
| `GET /download-db`               | Скачивание SQLite-файла (только dev — эквивалента для PostgreSQL нет, используйте `pg_dump`) |
| `GET /artifacts-stats`           | Общее число/размер артефактов + свободно/всего на томе артефактов |
| `GET /execution-stats`           | Счётчики выполнений по статусам + дата старейшей записи, для страницы Settings |
| `POST /cleanup-executions?days=N`| Ручная чистка по возрасту (1–3650 дней), независимо от ежедневной per-status задачи очистки |
| `POST /clear-artifacts`          | Удаляет **все** артефакты, строки БД и файлы — без отката |
| `GET /backups`                   | Список файлов `.sql.gz`, произведённых сервисом `db-backup` |
| `POST /restore-backup`           | Что это на самом деле делает под капотом, см. [Эксплуатация → Восстановление](OPERATIONS.md#восстановление--через-ui-post-apisettingsrestore-backup) — стоит прочитать, прежде чем на это полагаться |

## Пользователи (`/api/users`)

| Метод и путь | Auth | Назначение |
| ------------ | ---- | ---------- |
| `GET /users`             | admin | Список |
| `POST /users`            | admin | Создать; `409`, если имя уже существует, `422`, если пароль короче 8 символов |
| `PATCH /users/{id}`      | admin | Сменить `password` и/или `role`; `400`, если это понизило бы последнего оставшегося админа, `400`, если не дано ни одного поля |
| `DELETE /users/{id}`     | admin | Блокируется с `400`, если удалит последнего оставшегося админа |
| `POST /users/me/password` | любой аутентифицированный | Самообслуживающая смена пароля; тело — `current_password` + `new_password`, `401`, если текущий пароль неверен, `400` для env-fallback админ-аккаунта (нет DB-строки для обновления) |

## API-токены (`/api/tokens`)

| Метод и путь | Auth | Назначение |
| ------------ | ---- | ---------- |
| `GET /api/tokens`        | admin | Список токенов (только префикс, никогда открытый текст) |
| `POST /api/tokens`       | admin | Создать `{ "name": "ci-nightly" }`; ответ включает открытый токен **один раз** |
| `DELETE /api/tokens/{id}`| admin | Отозвать; строка остаётся с установленным `revoked_at` |

Используйте токен на любом REST-эндпоинте с
`Authorization: Bearer ctk_…` вместо `-u admin:password`.
Токены создаются в `mode: "admin"` (полные права, дефолт) или
`mode: "read-only"` (чтение проходит, каждая мутация отвечает
403 — для мониторинговых интеграций), и хранятся только
SHA-256 хэши. Создание и отзыв записывают действующего
пользователя. См. [Безопасность](SECURITY.md#аутентификация).

## MCP-сервер (`/mcp`)

Те же операции в виде MCP-тулов, для агентов, — монтируется в
само приложение, поэтому стартует и останавливается вместе с
сервисом (streamable HTTP, stateless JSON; `MCP_ENABLED=false`
размонтирует его). Аутентификация та же, что у REST: Basic или
`Authorization: Bearer ctk_…`. Read-тулы (`list_scripts`,
`get_script`, `list_script_templates`, `list_executions`,
`get_execution`, `wait_for_execution`, `health`,
`diagnostics`, `execution_stats`, `list_script_versions`)
принимают любого аутентифицированного пользователя;
мутирующие тулы (`create_script`, `update_script`,
`run_script`, `cancel_execution`, `set_script_enabled`,
`revert_script`, `delete_script`) требуют admin, включая
токены. `wait_for_execution` ждёт терминального статуса на
стороне сервера вместо клиентского поллинга; `revert_script`
восстанавливает версию скрипта. Значения environment_vars
никогда не возвращаются — только их ключи, — а логи
обрезаются по хвосту. Пример клиентской конфигурации см. в
[README](../../README.md#mcp-server-for-agents).

## Диагностика и локаль

| Метод и путь | Auth | Назначение |
| ------------ | ---- | ---------- |
| `GET /api/diagnostics` | требуется | См. [Эксплуатация](OPERATIONS.md#эндпоинты-здоровья-и-диагностики) |
| `GET /api/locale` / `POST /api/locale` | нет | Предпочтение языка UI, сохраняется в Settings |
| `GET /api/locales`     | нет | Поддерживаемые коды локалей |
| `GET /health`          | нет | См. [Эксплуатация](OPERATIONS.md#эндпоинты-здоровья-и-диагностики) |
| `GET /metrics`         | нет | Формат экспозиции Prometheus |

## Общие паттерны

**Пагинация**: `?page=1&per_page=20` (у выполнений дефолт 50),
форма ответа — `{"items": [...], "total": N, "page": N,
"per_page": N, "pages": N}`.

**Ошибки валидации** возвращают `422` со стандартной формой
FastAPI (`{"detail": "Validation error", "errors": [...],
"body": {...}}`) — включая кастомные валидаторы полей (длина
имени, формат cron-выражения), бросающие обычный
`ValueError`, что является нормальным ожидаемым `422`, а не
серверной ошибкой.

**Not-found** стабильно `404` с `{"detail": "... not found"}`
по всем ресурсам.

```bash
# Создать скрипт
curl -u admin:password -X POST http://localhost:8080/api/scripts \
  -H "Content-Type: application/json" \
  -d '{"name":"my-script","content":"print(1)","cron_expression":"0 * * * *"}'

# Смотреть живой запуск
curl -u admin:password -N http://localhost:8080/api/executions/1/stream

# Восстановить из бэкапа, загруженного через file picker UI, — через curl:
curl -u admin:password -X POST http://localhost:8080/api/settings/restore-backup \
  -F "file=@backups/cronator_20260125_020000.sql.gz"
```
