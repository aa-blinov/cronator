# Система артефактов — Руководство пользователя

## Обзор

Система артефактов позволяет скриптам сохранять файлы во время
выполнения. Артефакты могут включать отчёты, логи, изображения,
файлы данных или любой другой вывод, который вы хотите сохранить
и скачать из UI.

## Возможности

-  Сохранение файлов до 10 MB каждый
-  Автоматическая генерация уникальных имён файлов с суффиксом-меткой времени
-  Валидация и санитизация имени файла
-  Проверка места на диске перед сохранением (требуется минимум 100 MB свободно)
-  Метаданные артефактов в базе данных для быстрого доступа
-  Скачивание через UI с оригинальными именами файлов
-  Удаление отдельных артефактов
-  Массовая очистка всех артефактов через Settings

## Использование в скриптах

### Базовый пример

```python
from cronator_lib import get_logger, save_artifact

log = get_logger()

data = "Hello, World!".encode("utf-8")

try:
    saved_name = save_artifact("report.txt", data)
    log.success(f"Artifact saved as {saved_name}")
except Exception as e:
    log.error(f"Failed to save artifact: {e}")
```

### CSV-отчёт

```python
import csv
from io import StringIO
from cronator_lib import save_artifact

csv_buffer = StringIO()
writer = csv.writer(csv_buffer)
writer.writerow(["Date", "Metric", "Value"])
writer.writerow(["2026-01-27", "Users", 1523])
writer.writerow(["2026-01-27", "Revenue", 45236.50])

csv_data = csv_buffer.getvalue().encode("utf-8")
save_artifact("daily_report.csv", csv_data)
```

### JSON-снимок

```python
import json
from datetime import datetime
from cronator_lib import save_artifact

config = {
    "version": "1.0",
    "timestamp": datetime.now().isoformat(),
    "settings": {"debug": False, "max_retries": 3},
}

json_data = json.dumps(config, indent=2).encode("utf-8")
save_artifact("config_backup.json", json_data)
```

### Бинарные файлы (изображения и т.д.)

```python
from cronator_lib import save_artifact

# Пример с PIL/Pillow
# from PIL import Image
# import io

# img = Image.new('RGB', (100, 100), color='red')
# buffer = io.BytesIO()
# img.save(buffer, format='PNG')
# image_data = buffer.getvalue()

# save_artifact("chart.png", image_data)
```

## Лимиты и валидация

### Размер файла
- **Максимум:** 10 MB на файл
- Превышение лимита бросает `ValueError` с описательным сообщением

### Имя файла
- **Максимальная длина:** 200 символов
- **Допустимые символы:** буквы (a-z, A-Z), цифры (0-9), точка (.), дефис (-), подчёркивание (_)
- **Заблокированные расширения:** `.exe`, `.bat`, `.sh`, `.cmd`, `.com`, `.pif`, `.scr`, `.vbs`, `.ps1`
- Пробелы автоматически заменяются подчёркиваниями
- Обход пути (`../`, абсолютные пути) отклоняется

### Место на диске
- **Минимум:** 100 MB свободного места на диске
- Проверяется перед сохранением каждого файла

### Уникальные имена
Файлы автоматически сохраняются с суффиксом-меткой времени во
избежание конфликтов:
- Входное имя: `report.csv`
- Сохранённое имя: `report_1738012345.csv`

## Управление артефактами через UI

### Просмотр артефактов выполнения

1. Перейдите на страницу **Executions**
2. Нажмите на выполнение (у выполнений с артефактами есть бейдж)
3. Прокрутите вниз до секции **Artifacts**
4. Каждый артефакт показывает:
   - Оригинальное имя файла
   - Размер файла
   - Дату создания
   - Кнопки **Download** и **Delete**

### Скачивание артефактов

Нажмите **Download** рядом с артефактом. Файл отдаётся с его
оригинальным именем.

### Удаление артефактов

- **Один артефакт:** нажмите **Delete** → подтвердить
- **Все артефакты выполнения:** удалите выполнение (артефакты
  удаляются каскадно)
- **Все артефакты в системе:** Settings → Artifacts Storage →
  **Clear All Artifacts**

### Статистика хранилища

На странице **Settings** секция **Artifacts Storage** показывает:
- Общее число артефактов
- Общий занятый объём
- Число выполнений, имеющих артефакты
- Оставшееся свободное место на диске

## API-эндпоинты

### Список артефактов выполнения
```http
GET /api/executions/{execution_id}/artifacts
```

Ответ:
```json
{
  "items": [
    {
      "id": 1,
      "execution_id": 42,
      "filename": "report_1738012345.csv",
      "original_filename": "report.csv",
      "size_bytes": 1024,
      "created_at": "2026-01-27T12:00:00Z"
    }
  ],
  "total": 1
}
```

### Скачать артефакт
```http
GET /api/executions/{execution_id}/artifacts/{artifact_id}
```

Возвращает файл с `Content-Disposition: attachment; filename="<original_filename>"`.

### Удалить артефакт
```http
DELETE /api/executions/{execution_id}/artifacts/{artifact_id}
```

### Статистика хранилища артефактов
```http
GET /api/settings/artifacts-stats
```

### Очистить все артефакты
```http
POST /api/settings/clear-artifacts
```

## Раскладка хранилища

### Структура каталогов
```
data/
└── artifacts/
    ├── 1/          # execution_id=1
    │   ├── report_1738012345.csv
    │   └── config_1738012346.json
    ├── 2/          # execution_id=2
    │   └── log_1738012347.txt
    ...
```

### Схема базы данных

Колонки таблицы `artifacts`:
- `id` — первичный ключ
- `execution_id` — внешний ключ на executions (CASCADE DELETE)
- `filename` — имя файла на диске (с суффиксом-меткой времени)
- `original_filename` — оригинальное имя, предоставленное скриптом
- `size_bytes` — размер файла в байтах
- `created_at` — метка создания

Дополнительные колонки таблицы `executions`:
- `artifacts_count` — число артефактов этого выполнения
- `artifacts_size_bytes` — суммарный размер всех артефактов

## Обработка ошибок

### ValueError
Бросается, когда:
- Имя файла превышает 200 символов
- Имя файла содержит недопустимые символы
- Размер файла превышает 10 MB
- `CRONATOR_EXECUTION_ID` не задан в окружении
- У файла заблокированное расширение

### OSError
Бросается, когда:
- Доступно меньше 100 MB места на диске
- Ошибка записи в файловую систему
- Отказано в доступе

### Пример

```python
from cronator_lib import save_artifact, get_logger

log = get_logger()

try:
    save_artifact("report.csv", data)
    log.success("Artifact saved")
except ValueError as e:
    log.error(f"Invalid artifact: {e}")
except OSError as e:
    log.error(f"Storage error: {e}")
except Exception as e:
    log.error(f"Unexpected error: {e}")
```

## Запуск миграций

Системе артефактов нужна миграция `a1b2c3d4e5f6_add_artifacts_support`:

```bash
alembic upgrade head
```

При запуске через Docker Compose миграции применяются
автоматически на старте.

Миграция:
- Создаёт таблицу `artifacts`
- Добавляет колонки `artifacts_count` и `artifacts_size_bytes` в `executions`
- Создаёт нужные индексы

## Полный пример скрипта

Полный рабочий пример, демонстрирующий следующее, см. в
`scripts/artifacts_demo/script.py`:
- Сохранение CSV-отчётов
- Сохранение JSON-снимков
- Сохранение текстовых логов
- Обработку ошибок
- Интеграцию с логгером

## Лучшие практики

1. **Размер файла:** держите артефакты маленькими (по возможности до 1 MB)
2. **Именование:** используйте описательные имена (`daily_report.csv`, а не `report.csv`)
3. **Очистка:** регулярно удаляйте старые артефакты через Settings
4. **Обработка ошибок:** всегда оборачивайте `save_artifact()` в try/except
5. **Логирование:** логируйте и успешные сохранения, и неудачи
6. **Формат:** предпочитайте текстовые форматы (CSV, JSON, TXT) бинарным, когда есть выбор

## Диагностика проблем

### Артефакт не появляется в UI
- Проверьте логи выполнения на сообщения `ARTIFACT_SAVED:`
- Убедитесь, что файл существует в `data/artifacts/{execution_id}/`
- Проверьте таблицу `artifacts` в базе данных

### «Недостаточно места на диске»
- Освободите место на диске или расширьте том
- Очистите старые артефакты через Settings → Clear All Artifacts
- Проверьте квоты диска

### «Слишком длинное имя файла»
Укоротите имя до 200 символов или меньше.

### «Файл превышает максимальный размер»
- Сжимайте данные перед сохранением (gzip, zip)
- Разбивайте на несколько меньших артефактов
- Сохраняйте только критичное подмножество данных

## Конфигурация

В `app/config.py`:
```python
# Каталог хранилища артефактов
artifacts_dir: Path = Path("./data/artifacts")

# Максимальный размер файла в MB
max_artifact_size_mb: int = 10

# Минимум свободного места на диске в MB
min_free_space_mb: int = 100

# Максимальная длина имени файла
max_filename_length: int = 200
```

## Безопасность

 **Валидация пути:** предотвращает атаки обхода пути
 **Санитизация имени файла:** срезает опасные символы
 **Блокировка расширений:** отклоняет исполняемые типы файлов
 **Изоляция выполнений:** у каждого выполнения свой подкаталог
 **Лимиты:** принудительные ограничения размера и места
