# Разработка

## Настройка

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # если uv ещё нет
uv sync --all-extras
uv run alembic upgrade head
uv run python -m uvicorn app.main:app --reload --port 8080
```

Локальный dev по умолчанию использует SQLite (`DATABASE_URL` в
`.env` / `app/config.py`) — поднимать сервер базы данных не нужно.

## Структура тестов

```
tests/
├── conftest.py         # только env-переменные и event loop, общий для обоих каталогов ниже
├── stateless/          # чисто юнит-тесты: без БД, без test_client
│   └── services/       # ExecutorService, scheduler, alerting, retries — всё замокано
├── stateful/           # в conftest.py фикстуры БД (test_engine, db_session,
│                       # test_client, script_factory, execution_factory, ...)
├── pg/                 # подмножество stateful-тестов, повторно гоняемых на настоящем PostgreSQL
│                       # (testcontainers или TEST_DATABASE_URL в CI) — ловит
│                       # SQLite-специфичные допущения (COPY protocol, search_path и т.д.)
└── ui/                 # Playwright e2e-сценарии с базовыми скриншотами
```

`tests/stateless` и `tests/stateful` делятся по **фактическому
использованию фикстур**, а не по конвенции каталогов, — тест, не
трогающий `db_session`/`test_client`/какие-либо DB-backed фикстуры,
принадлежит в `stateless`, точка. Это важно, потому что `tests/pg/` —
*сосед* `tests/stateful/`, а не потомок: поиск `conftest.py` у pytest
идёт только вверх по собственному дереву файла теста, поэтому
`tests/pg/conftest.py` обязан явно реэкспортировать нужные фикстуры
из `tests/stateful/conftest.py` (обычный импорт; pytest находит
фикстуры сканированием namespace модуля conftest, а не места их
первоначального определения). Если добавляете новую DB-фикстуру в
`tests/stateful/conftest.py`, которой должны пользоваться тесты
`tests/pg/`, добавьте её и в тот список реэкспорта — ровно это один
раз молча сломалось (все 36 тестов `tests/pg/`, «fixture not
found»!), потому что дефолтный запуск
`pytest tests/stateless tests/stateful` это не покрывает.

### Запуск тестов

```bash
# Быстрый путь — SQLite, без Docker
uv run pytest tests/stateless tests/stateful -v

# На настоящем PostgreSQL (нужен Docker для testcontainers или
# задайте TEST_DATABASE_URL сами)
uv run pytest tests/pg/ -v

# Полный Docker-запуск (то, что делает джоб "Tests (Docker)" в CI)
docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests
```

Горсти тестов в `tests/stateless/test_dockerfile_lint.py` и
`test_ci_workflow.py` нужны настоящие файлы `Dockerfile`/
`docker-compose.yml` по ожидаемым хостовым путям — внутри Docker
тест-контейнера они автоскипаются (`_skip_if_not_on_host()`), потому
что эти файлы исключены из build-контекста через `.dockerignore`.
Запускайте `pytest tests/stateless/ -v` прямо на хосте, чтобы их
упражнять.

### Написание тестов

- Предпочитайте настоящий баг числу покрытия. Тест, который не
  краснеет без парного фикса, ничего не доказывает, — при сомнении
  сделайте `git stash` фикса и убедитесь, что тест реально
  покраснел.
- `MagicMock(name="x", ...)` **не** задаёт атрибут `.name` (`name`
  зарезервировано под repr мока) — задавайте его явно после
  конструкции, если тесту нужно, чтобы `.name` что-то значил.
- Фикстура `event_loop` (корневой `conftest.py`) имеет session-скоуп —
  это намеренно, не «чините» её по тестам, не проверив зачем
  (autouse-фикстура в `tests/stateful/conftest.py` сбрасывает
  состояние stream-cleanup у `executor_service` между тестами
  именно для борьбы с межтестовым протеканием задач, которое это
  вызывает).
- Если тесту нужны две сессии БД, которым надо видеть закоммиченные
  записи друг друга (например, проверка состояния после фоновой
  задачи), берите свежую сессию из `test_engine` через
  `async_sessionmaker(test_engine, ...)`, а не переиспользуйте
  фикстуру `db_session` с обеих сторон, — драйвер `aiosqlite` у
  SQLite может бросать `MissingGreenlet`, когда общая сессия
  трогается конкурентно из двух разных путей кода.

## Миграции

```bash
uv run alembic revision --autogenerate -m "describe the change"
uv run alembic upgrade head
uv run alembic downgrade -1     # откатить на шаг назад
uv run alembic check            # падает, если модели и схема БД расходятся
```

`alembic check` нужно настоящее соединение с базой (он диффит живую
схему против `Base.metadata`) — направьте `DATABASE_URL` на
одноразовый инстанс PostgreSQL перед запуском; против только что
вами мигрированной свежей SQLite dev-БД он осмысленного ничего не
поймает.

**Каждая колонка `DateTime` обязана декларировать
`timezone=True`.** Всё приложение работает с aware-датами в UTC;
голая колонка `DateTime()` молча расходится с настоящим типом
колонки PostgreSQL `TIMESTAMPTZ`, и `alembic check` пометит её как
фантомную pending-миграцию. Это обеспечивает stateless-тест
(`tests/stateless/test_model_timezone_consistency.py`), проверяющий
каждую колонку в `Base.metadata` без живой базы.

## Линтинг и форматирование

```bash
uv run ruff check .      # наборы правил E, F, I, UP, длина строки 100
uv run ruff format .
uv run mypy app/         # CI гоняет это тоже
```

`tests/**` и `app/script_templates.py` освобождены от правила длины
строки (`E501`) — русские докстринги в тестах и исходники шаблонов
в виде строк там законно длинные.

## Раскладка проекта

```
app/
├── api/            # FastAPI роутеры — по одному модулю на ресурс
├── services/       # бизнес-логика: executor, scheduler, environment,
│                   # alerting, settings_service, cleanup_service
├── models/         # модели SQLAlchemy
├── schemas/        # Pydantic модели запросов/ответов
├── templates/       # Jinja2 HTML (серверно-рендеренные страницы)
├── static/          # Tailwind input.css / скомпилированный output.css, JS
└── main.py          # фабрика приложения, lifespan, настройка логов, обработчики исключений

cronator_lib/        # библиотека логирования/артефактов/уведомлений, которую импортирует каждый скрипт —
                     # работает одинаково внутри Cronator и отдельно
alembic/versions/     # миграции, одна линейная цепочка (проверяется `alembic heads`
                     # — больше одной значит ветка, которую нужно смержить)
```

Как эти части складываются в рантайме, см.
[Архитектура](architecture.md).

## Конвенции

- Чините корневую причину, а не место вызова. Если баг в функции с
  несколькими вызывающими, фикс принадлежит этой функции, а не тому
  месту, которое упомянул баг-репорт.
- Не добавляйте абстракции, ручки конфигурации и защитную кодовую
  обвязку под сценарии, которые не могут случиться при том, как код
  реально вызывается, — три похожие строки лучше преждевременного
  хелпера.
- Комментарии объясняют *почему*, а не *что*, — комментарий, который
  просто пересказывает код под ним, надо удалить, а не писать.
