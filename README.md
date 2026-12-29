# Svitlo Bot (Home Power Monitor)

Telegram-бот і FastAPI-сервіс для моніторингу електропостачання через ESP-heartbeat, відстеження графіків відключень ДТЕК, повітряних тривог і щоденної статистики з постійним зберіганням у **Neon PostgreSQL**.

## Можливості

- **Моніторинг світла через ESP:** прийом heartbeat-пінгів (`POST /esp-ping`), автоматичне визначення зникнення світла за таймаутом та авто-відкат хибних відключень через обрив інтернету (`boot=0` або короткий збій ≤ `FALSE_OUTAGE_MAX_SECONDS`) із видаленням помилкового поста з Telegram і запису з БД.
- **Графіки ДТЕК:** перевірка оновлень кожні 2 хвилини через GitHub ETag + commit SHA (без 5-хвилинного кешу CDN), надсилання компактних одноденних карток `bubbles` (з авто-фолбеком на генерацію PNG через Pillow), підтримка екстрених відключень і переходів через опівніч.
- **Нагадування та підсумки дня:** попередження за 15 хвилин до планового відключення, сповіщення якщо планове відключення не відбулося (за 30 хв до наступного слота або через 5–10 хв після останнього слота дня), та щоденний звіт о 23:58 (фактичний час без світла проти графіка + кількість відключень).
- **Повітряні тривоги:** моніторинг через `alerts.in.ua` із фолбеком на `ubilling.net.ua` та визначенням актуального типу загрози з `@kyivoperat` (фолбек `@k_dvizh`).
- **Постійне сховище (Neon PostgreSQL):** усі відключення, графіки, стан тривог, останній пінг ESP та надіслані нагадування зберігаються в БД і не зникають після редеплою на Render. Вбудований in-memory кеш мінімізує запити до БД, щоб Neon Free коректно переходив у режим auto-suspend.
- **API для дашборду:** публічні read-only ендпоінти `/api/status` та `/api/history`.

## Структура проєкту

```text
.
├── main.py                     # FastAPI-застосунок, lifespan і планувальник APScheduler
├── config.py                   # Конфігурація зі змінних середовища
├── state.py                    # In-memory кеш стану та lock переходів
├── storage.py                  # Шар БД: Neon PostgreSQL (psycopg pool) + локальний SQLite fallback
├── routes/
│   ├── auth.py                 # Перевірка SECRET_KEY та ESP_TOKEN (constant-time)
│   ├── system.py               # /, /api/status, /api/history, /api/export, /reload-cache
│   ├── power.py                # /esp-ping, /power, /force-on, /set-outage-start, /set-daily-minutes, /api/import-outages
│   ├── schedule.py             # /dtek-check, /schedule-img-test, /schedule
│   └── alerts.py               # /alert-test, /stats-day
├── services/
│   ├── http_client.py          # Спільний httpx.AsyncClient
│   ├── telegram.py             # Надсилання повідомлень і фото в Telegram із ретраями та фолбеком
│   ├── power.py                # Атомарна фіксація відключень/увімкнень і перевірка таймауту ESP
│   ├── schedule.py             # Парсинг графіків, пошук слотів, 15-хв нагадування
│   ├── schedule_image.py       # Локальна генерація PNG-графіка (RU/UK)
│   ├── alerts.py               # Моніторинг повітряних тривог і актуальності загроз
│   └── stats.py                # Підрахунок і надсилання щоденних підсумків
├── scripts/
│   └── import_outages.py       # Імпорт історії відключень із JSON або експорту Telegram Desktop
├── .env.example                # Шаблон змінних середовища
├── Procfile                    # Команда запуску для Render / PaaS
└── requirements.txt
```

## Змінні середовища

Скопіюйте `.env.example` у `.env` та заповніть значення (файл `.env` додано в `.gitignore` і не повинен потрапляти в Git):

| Змінна | Обов'язкова | Опис |
| --- | :---: | --- |
| `BOT_TOKEN` | Так | Токен Telegram-бота від `@BotFather` |
| `CHAT_ID` | Так | ID особистого чату (сповіщення та тривоги) |
| `HOUSE_CHAT_ID` | Ні | ID будинкового чату (сповіщення українською) |
| `SECRET_KEY` | Так | Секретний ключ для адміністративних ендпоінтів |
| `ESP_TOKEN` | Так | Токен для heartbeat-запитів ESP (`POST /esp-ping`) |
| `DATABASE_URL` | Для проду | Рядок підключення Neon PostgreSQL (`postgresql://...?sslmode=require`). Якщо порожньо — локальний SQLite |
| `ESP_TIMEOUT_SECONDS` | Ні | Таймаут відсутності пінгу ESP у секундах (за замовчуванням `60`) |
| `FALSE_OUTAGE_MAX_SECONDS` | Ні | Макс. тривалість короткого збою ESP для авто-відкату хибного відключення (за замовчуванням `180` сек; при `boot=0` відкатується завжди) |
| `DTEK_GROUP` | Ні | Група відключень (за замовчуванням `46.1`) |
| `DTEK_REGION` | Ні | Регіон у репозиторії графіків (за замовчуванням `kyiv`) |
| `DTEK_REGION_LABEL_RU` | Ні | Підпис оператора російською (за замовчуванням `ДТЕК Киев`) |
| `DTEK_REGION_LABEL_UK` | Ні | Підпис оператора українською (за замовчуванням `ДТЕК Київ`) |
| `ALERTS_TOKEN` | Ні | API-токен `alerts.in.ua` (без нього працює фолбек `ubilling.net.ua`) |
| `ALERTS_REGION_UID` | Ні | UID регіону в `alerts.in.ua` (за замовчуванням `31` — м. Київ) |
| `ALERT_REGION_NAME` | Ні | Назва регіону в `/api/status` (за замовчуванням `Київ`) |
| `ALERT_THREAT_CHANNELS` | Ні | Список Telegram-каналів через кому для визначення рівня загрози (за замовчуванням `kyivoperat,k_dvizh`) |
| `TIMEZONE` | Ні | Часовий пояс (за замовчуванням `Europe/Kyiv`) |

## Локальний запуск

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## Деплой на Render + Neon

1. Створіть безкоштовну базу в [Neon](https://neon.tech) і скопіюйте pooled **Connection string** (`postgresql://...`).
2. У Render (`Web Service`) додайте змінні середовища з таблиці вище, включно з `DATABASE_URL`, `SECRET_KEY` та `ESP_TOKEN`.
3. Команда запуску береться з `Procfile`:
   ```bash
   uvicorn main:app --host 0.0.0.0 --port $PORT
   ```
4. Під час першого запуску таблиці `outages`, `schedules`, `bot_state` та `sent_warnings` створюються автоматично.
5. Для Render Free варто налаштувати зовнішній пінгер (наприклад, UptimeRobot) на `GET /` кожні 5 хвилин — цей ендпоінт не звертається до Neon, тому база продовжує засинати й не витрачає безкоштовний ліміт CU-hours.

## Імпорт історії відключень

Щоб перенести історію відключень за останні дні (з експорту Telegram Desktop `result.json` або власного JSON-списку):

```bash
# Попередній перегляд без запису в БД (файл має лежати в корені проєкту)
python scripts/import_outages.py result.json --days 4 --dry-run

# Запис у БД (дублікати автоматично пропускаються)
python scripts/import_outages.py result.json --days 4
```

Формат простого JSON-файлу:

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

## API ендпоінти

### Публічні (read-only)
- `GET /` — healthcheck, поточний бекенд БД, час за Києвом, останній пінг ESP і слоти на сьогодні.
- `GET /api/status` — поточний стан світла, найближчого слота графіка та повітряної тривоги для дашборду.
- `GET /api/history?days=7` — історія відключень за останні `1–30` днів.

### ESP
- `POST /esp-ping?token=<ESP_TOKEN>&boot=0` (або заголовок `X-ESP-Token`) — heartbeat від ESP.

### Адміністративні (вимагають `?secret=<SECRET_KEY>` або заголовок `X-Secret-Key`)
- `POST /power` — ручне надсилання `{"status": "on" | "off", "secret": "..."}`.
- `GET` / `POST /force-on?time=HH:MM&notify=1` — вручну закрити активне відключення (з опційним точним часом `time` та `date`).
- `GET` / `POST /set-outage-start?time=HH:MM&date=YYYY-MM-DD` — скоригувати або задати початок поточного відключення.
- `GET` / `POST /set-outage-end?time=HH:MM&date=YYYY-MM-DD` — скоригувати час завершення останнього (або вказаного через `outage_id`) відключення.
- `GET` / `POST` / `DELETE /delete-outage?limit=2&max_minutes=15` — видалити короткі хибні відключення (або конкретний запис за `outage_id`) з автооновленням кешу.
- `GET` / `POST /set-daily-minutes?minutes=180` — ручне перевизначення хвилин за сьогодні (`-1` повертає авто-підрахунок).
- `GET /dtek-check` — примусово перевірити та надіслати графік ДТЕК.
- `GET /stats-day` — надіслати підсумки дня.
- `GET /alert-test` — перевірити модуль тривог.
- `GET /schedule-img-test` — згенерувати та надіслати тестове зображення графіка.
- `POST /schedule` — вручну зберегти слоти графіка (`{"slots": ["10:00-13:00"], "date": "2026-12-25"}`).
- `GET /api/export` — експорт усієї історії відключень у JSON.
- `POST /api/import-outages` — пакетний імпорт відключень.
- `GET` / `POST /reload-cache` — перечитати стан із БД у кеш (після ручних правок у SQL).
