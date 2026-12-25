# Svitlo Bot (Home Power Monitor)

Telegram-бот и FastAPI-сервис для мониторинга электроснабжения через ESP-heartbeat, отслеживания графиков отключений ДТЭК, воздушных тревог и ежедневной статистики с постоянным хранением в **Neon PostgreSQL**.

## Возможности

- **Мониторинг света по ESP:** приём heartbeat-пингов (`POST /esp-ping`) и автоматическое определение отключения по таймауту с рассылкой в личный (`CHAT_ID`, RU) и домовой (`HOUSE_CHAT_ID`, UK) чаты.
- **Графики ДТЭК:** проверка обновлений каждые 5 минут, отправка картинок графиков (с авто-фолбэком на генерацию PNG через Pillow), учёт экстренных отключений и переходов через полночь.
- **Напоминания и итоги дня:** предупреждение за 15 минут до планового отключения и ежедневный отчёт в 23:58 (факт против графика + количество отключений).
- **Воздушные тревоги:** мониторинг через `alerts.in.ua` с фолбэком на `ubilling.net.ua` и определением свежего типа угрозы из `@k_dvizh`.
- **Постоянное хранилище (Neon PostgreSQL):** все отключения, графики, состояние тревог, последний пинг ESP и отправленные напоминания сохраняются в БД и не теряются при редеплое на Render. Встроенный in-memory кэш минимизирует обращения к БД, чтобы Neon Free спокойно уходил в auto-suspend.
- **API для дашборда:** публичные read-only эндпоинты `/api/status` и `/api/history`.

## Структура проекта

```text
.
├── main.py                     # FastAPI-приложение, lifespan и планировщик APScheduler
├── config.py                   # Конфигурация из переменных окружения
├── state.py                    # In-memory кэш состояния и lock переходов
├── storage.py                  # Слой БД: Neon PostgreSQL (psycopg pool) + локальный SQLite fallback
├── routes/
│   ├── auth.py                 # Проверка SECRET_KEY и ESP_TOKEN (constant-time)
│   ├── system.py               # /, /api/status, /api/history, /api/export, /reload-cache
│   ├── power.py                # /esp-ping, /power, /force-on, /set-outage-start, /set-daily-minutes, /api/import-outages
│   ├── schedule.py             # /dtek-check, /schedule-img-test, /schedule
│   └── alerts.py               # /alert-test, /stats-day
├── services/
│   ├── http_client.py          # Общий httpx.AsyncClient
│   ├── telegram.py             # Отправка сообщений/фото в Telegram с ретраями и фолбэком
│   ├── power.py                # Атомарная фиксация отключений/включений и проверка таймаута ESP
│   ├── schedule.py             # Парсинг графиков, поиск слотов, 15-мин напоминания
│   ├── schedule_image.py       # Локальная генерация PNG-графика (RU/UK)
│   ├── alerts.py               # Мониторинг воздушных тревог и свежести угроз
│   └── stats.py                # Подсчёт и отправка ежедневных итогов
├── scripts/
│   └── import_outages.py       # Импорт истории отключений из JSON или экспорта Telegram Desktop
├── .env.example                # Шаблон переменных окружения
├── Procfile                    # Команда запуска для Render / PaaS
└── requirements.txt
```

## Переменные окружения

Скопируйте `.env.example` в `.env` и заполните значения (файл `.env` добавлен в `.gitignore` и не должен попадать в Git):

| Переменная | Обязательна | Описание |
| --- | :---: | --- |
| `BOT_TOKEN` | Да | Токен Telegram-бота от `@BotFather` |
| `CHAT_ID` | Да | ID личного чата (уведомления на русском + тревоги) |
| `HOUSE_CHAT_ID` | Нет | ID домового чата (уведомления на украинском) |
| `SECRET_KEY` | Да | Секретный ключ для административных эндпоинтов |
| `ESP_TOKEN` | Да | Токен для heartbeat-запросов ESP (`POST /esp-ping`) |
| `DATABASE_URL` | Для прода | Строка подключения Neon PostgreSQL (`postgresql://...?sslmode=require`). Если пусто — локальный SQLite |
| `ESP_TIMEOUT_SECONDS` | Нет | Таймаут отсутствия пинга ESP в секундах (по умолчанию `60`) |
| `DTEK_GROUP` | Нет | Группа отключений (по умолчанию `46.1`) |
| `DTEK_REGION` | Нет | Регион в репозитории графиков (по умолчанию `kyiv`) |
| `DTEK_REGION_LABEL_RU` | Нет | Подпись оператора на русском (по умолчанию `ДТЕК Киев`) |
| `DTEK_REGION_LABEL_UK` | Нет | Подпись оператора на украинском (по умолчанию `ДТЕК Київ`) |
| `ALERTS_TOKEN` | Нет | API-токен `alerts.in.ua` (без него работает фолбэк `ubilling.net.ua`) |
| `ALERTS_REGION_UID` | Нет | UID региона в `alerts.in.ua` (по умолчанию `31` — г. Киев) |
| `ALERT_REGION_NAME` | Нет | Название региона в `/api/status` (по умолчанию `Київ`) |
| `TIMEZONE` | Нет | Часовой пояс (по умолчанию `Europe/Kyiv`) |

## Локальный запуск

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## Деплой на Render + Neon

1. Создайте бесплатную базу в [Neon](https://neon.tech) и скопируйте pooled **Connection string** (`postgresql://...`).
2. В Render (`Web Service`) добавьте переменные окружения из таблицы выше, включая `DATABASE_URL`, `SECRET_KEY` и `ESP_TOKEN`.
3. Команда старта берётся из `Procfile`:
   ```bash
   uvicorn main:app --host 0.0.0.0 --port $PORT
   ```
4. При первом старте таблицы `outages`, `schedules`, `bot_state` и `sent_warnings` создадутся автоматически.
5. Для Render Free рекомендуется настроить внешний пингер (например, UptimeRobot) на `GET /` раз в 5 минут — этот эндпоинт не дёргает Neon, поэтому база всё равно уходит в спящий режим и не расходует лимит CU-hours.

## Импорт истории отключений

Если нужно перенести историю отключений за последние дни (из экспорта Telegram Desktop `result.json` или собственного JSON-списка):

```bash
# Предпросмотр без записи в БД
python scripts/import_outages.py path/to/result.json --days 4 --dry-run

# Запись в БД (дубликаты автоматически пропускаются)
python scripts/import_outages.py path/to/result.json --days 4
```

Формат простого JSON-файла:

```json
[
  {
    "start_time": "2026-12-23T14:10:00+02:00",
    "end_time": "2026-12-23T17:45:00+02:00"
  },
  {
    "start_time": "2026-12-25T16:00:00+02:00",
    "end_time": null
  }
]
```

## API эндпоинты

### Публичные (read-only)
- `GET /` — healthcheck, текущий бэкенд БД, время по Киеву, последний пинг ESP и слоты на сегодня.
- `GET /api/status` — текущее состояние света, ближайшего слота графика и воздушной тревоги для дашборда.
- `GET /api/history?days=7` — история отключений за последние `1–30` дней.

### ESP
- `POST /esp-ping?token=<ESP_TOKEN>&boot=0` (или заголовок `X-ESP-Token`) — heartbeat от ESP.

### Административные (требуют `?secret=<SECRET_KEY>` или заголовок `X-Secret-Key`)
- `POST /power` — ручная отправка `{"status": "on" | "off", "secret": "..."}`.
- `GET` / `POST /force-on` — вручную закрыть активное отключение.
- `GET` / `POST /set-outage-start?time=HH:MM&date=YYYY-MM-DD` — скорректировать или задать старт текущего отключения.
- `GET` / `POST /set-daily-minutes?minutes=180` — ручное переопределение минут за сегодня (`-1` возвращает авто-расчёт).
- `GET /dtek-check` — принудительно запросить и разослать график ДТЭК.
- `GET /stats-day` — отправить итоги дня.
- `GET /alert-test` — проверить модуль тревог.
- `GET /schedule-img-test` — сгенерировать и отправить тестовую картинку графика.
- `POST /schedule` — вручную сохранить слоты графика (`{"slots": ["10:00-13:00"], "date": "2026-12-25"}`).
- `GET /api/export` — экспорт всей истории отключений в JSON.
- `POST /api/import-outages` — пакетный импорт отключений.
- `GET` / `POST /reload-cache` — перечитать состояние из БД в кэш (после ручных правок в SQL).
