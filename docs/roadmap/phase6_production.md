# Фаза 6 — Готовность к эксплуатации

Порядок выполнения: 8.1 → 8.2 → (8.3, 8.4 по желанию). Прочитать сначала:
`docs/roadmap/README.md` §4–§6.

---

## Stage 8.1 — Наблюдаемость

Сложность 🟡 · Приоритет P1 · После 6.5.2. Жёлтая из-за окружения: Docker
на машине разработки нет, стек Prometheus + Grafana проверяется только
job-ом CI.

### Зачем

Метрики HTTP и LLM есть, бизнес-метрик нет; регламента действий при аварии нет. Наблюдаемость — это когда по дашборду видно, что сломалось, а в регламенте написано, что делать.

### Задачи

**1. Бизнес-метрики.** Счётчики в `app/core/metrics.py` (без меток — так
устроен модуль): `lessons_started_total`, `lessons_completed_total`,
`reviews_answered_total`, `quiz_answers_total`, `quiz_correct_total`,
`reminders_sent_total`, `tg_updates_total`, `tg_errors_total`,
`tg_update_duration_ms` (гистограмма). Точка инкремента — одна:
`AnalyticsService.track` (`app/services/analytics.py`) по белому списку
«событие → счётчик»; события вне списка метрик не создают.

**2. Корреляция.** Идентификатор `tg-{update_id}` в логах Telegram-пути
появился в 6.4.10. Здесь — проверить, что `logger.exception` в
`BotRunner` и ошибки хендлеров логируются с ним, и описать это в
оперативном документе.

**3. `docs/OPERATIONS.md`** — оперативный регламент:

- устройство: один процесс, что внутри lifespan, что означают `/health` и
  `/ready`;
- словарь лог-строк: `http_request`, `tg_update`, `llm call ok/failed`,
  `storage error`, `chat claim lost` — и что делать, если их много;
- сценарии: БД недоступна (503, `storage error`); LLM недоступна
  (честные сообщения пользователю, предохранитель, метрики);
  polling остановился (`/ready` → 503, перезапуск); исчерпание пула
  (`QueuePool limit` — поднять `DB_POOL_*`, проверить утечки сессий);
  исчерпан дневной бюджет; пользователь заблокировал бота;
  неудачная миграция;
- резервные копии: `pg_dump --format=custom` и `pg_restore`, пример cron;
- ротация секретов: токен бота (BotFather), ключ LLM; что произойдёт со
  старыми сессиями.

**4. Стек в Compose — профиль `observability`** (обычный `docker compose
up` не меняется): `deploy/prometheus/prometheus.yml` (сбор с
`app:8000/metrics`), `deploy/prometheus/alerts.yml` (доля 5xx > 5% за
5 минут; доля ошибок LLM > 25% за 10 минут; `up == 0`; нет прироста
`tg_updates_total` 30 минут при включённом боте), `deploy/grafana/` —
провижининг источника данных и один дашборд (`lexi-loop.json`: запросы,
латентность LLM, ошибки, уроки/повторения, бюджет).

**5. CI job `compose-observability`:** `docker compose --profile
observability up -d` → `curl --retry 30 --retry-delay 2 --retry-connrefused
-fsS http://localhost:9090/-/ready` → `curl -fsS
http://localhost:3000/api/health` → `docker compose down -v`. `.dockerignore`
дополнить `data/`, `eval_reports/`.

### DoD

- [ ] `/metrics` отдаёт новые счётчики (unit-тест на белый список).
- [ ] CI job зелёный после пуша. `docs/OPERATIONS.md` написан.
- [ ] Полный прогон; README: ссылка на регламент; отчёт; реестр.

### Эскалация

Job `compose-observability` падает два раза подряд по неясной причине —
лог 5.4.

---

## Stage 8.2 — Релиз и деплой

Сложность 🔴 · Приоритет P1 · После 8.1. Красная и **требует
пользователя**: лицензия, аккаунты хостинга, первый запуск с реальным
токеном. Модель готовит артефакты; решения и действия — за пользователем.

### Зачем

Проект сильный только тогда, когда он запущен. Релиз-процесс и инструкция деплоя превращают репозиторий в работающий продукт; первый запуск с реальным токеном — единственная проверка, которую нельзя заменить тестами.

### Задачи

**1. Лицензия** — только если пользователь решил (Д3). Не выбирать за
него.

**2. Укрепление образа.** `Dockerfile`: непривилегированный пользователь
(`USER app`), `HEALTHCHECK` на `/health`. Шаблон боевых переменных —
`deploy/.env.production.example` (пустые секреты).

**3. `.github/workflows/release.yml`** по тегу `v*`: сборка образа
(`linux/amd64`), публикация в `ghcr.io/lyakoway/ai-lexi-loop:<версия>` и
`:latest` через `GITHUB_TOKEN` (`permissions: packages: write`), релиз
GitHub с заметками из `CHANGELOG.md`. Actions закреплены за SHA (правило
6.5.2).

**4. Версии.** Теги ставит пользователь. Схема: `0.<номер закрытой
фазы>.<стейдж>`; таблица «тег → содержание» — в `CHANGELOG.md`.

**5. `docs/DEPLOYMENT.md`** — два пути:

- **VPS + Docker Compose:** `git clone` → `cp deploy/.env.production.example
  .env` → заполнить → `docker compose up -d` (сервис `migrate` применяет
  миграции и импортирует контент) → reverse proxy с TLS (Caddy или nginx).
- **PaaS (Railway и подобные):** команда старта
  `sh -c "alembic upgrade head && python -m app.content import && python -m
  app.main"`, управляемый PostgreSQL, **одна реплика** (polling и
  in-process предохранитель рассчитаны на это).

Чек-лист боевых переменных (обязательные, рекомендуемые) и правило sizing
пула: `реплики × (DB_POOL_SIZE + DB_MAX_OVERFLOW) + запас < max_connections
PostgreSQL`.

**6. Чек-лист первого реального запуска** (выполняет пользователь с
настоящим токеном): `/start` → onboarding → `/lesson` → «Объяснить» →
`/chat` → «Послушать» → `/quiz` → `/generate` → перезапуск процесса →
диалог и прогресс на месте → `/token` → один запрос к API. Результат — в
README, раздел «Что проверено и как»: строку «с реальным токеном бот не
запускался» убирать **только** после подтверждения пользователя.

### DoD

- [ ] Workflow `release` зелёный на тестовом теге (решение о теге — за
      пользователем).
- [ ] `docs/DEPLOYMENT.md` прочитан пользователем; вопросы вынесены в
      отчёт. Полный прогон; CHANGELOG; отчёт; реестр.

---

## Stage 8.3 — Webhook вместо polling

Сложность 🔴 · Приоритет P2 · После 8.2. Нужен публичный HTTPS для
настоящей проверки — выполняется вместе с пользователем.

### Зачем

Polling держит одно соединение и плохо масштабируется на несколько реплик; webhook — штатный production-режим Telegram-ботов. Стейдж необязательный: без публичного HTTPS его не проверить.

### Дизайн

- Конфиг: `telegram_webhook_url: str = ""`,
  `telegram_webhook_secret: SecretStr` (обязателен при заданном URL;
  валидация на старте).
- Маршрут `POST /telegram/webhook`: сверка заголовка
  `X-Telegram-Bot-Api-Secret-Token` через `hmac.compare_digest`; при
  несовпадении — 404 (не раскрываем существование). Тело → `Update` →
  `dispatcher.feed_update`. Ответ 200 сразу после обработки.
- Lifespan: задан URL → `set_webhook(url, secret_token, drop_pending_updates=
  False)` при старте, `delete_webhook` при остановке; polling не
  запускается. `/ready` отражает режим.
- Идемпотентность: для чата ключи уже есть; прочие операции идемпотентны
  или защищены FSM-токенами. Честно в README: доставка — at-least-once.
- Rate limit на маршрут webhook (по IP, в памяти) — от злоупотреблений.

### Тесты

Сквозные через харнесс + `ASGITransport`: верный секрет → обновление
обработано; неверный → 404 и обработчиков нет; lifespan с webhook не
запускает polling (в записанных вызовах есть `SetWebhook`).

### DoD

- [ ] Снимок OpenAPI обновлён аддитивно. Полный прогон ×3. README; отчёт;
      реестр.

---

## Stage 8.4 — Property-тесты чистой логики

Сложность 🟢 · Приоритет P2 · После 6.7.1. Новая зависимость — только та,
что названа здесь.

### Зачем

Примеры-тесты проверяют отдельные случаи; property-тесты — инварианты на случайных входах. Для чистой доменной логики (SRS, нормализация, бюджеты) это дёшево и ловит крайние случаи, до которых руки не доходят.

### Задачи

- `uv add --dev hypothesis`.
- `tests/unit/property/` (свой `conftest.py`: `settings(max_examples=200,
  deadline=None)`) для:
  - `app/domain/srs.py` — интервалы растут при успехах, сбрасываются при
    провале, `ease` не покидает `[1.3, …]`;
  - `app/domain/placement.py` — `recommend_level` всегда валидный уровень;
    monotonic: больше верных → уровень не ниже;
  - `normalize_expression` (`app/services/tutor/generation.py:55`) —
    идемпотентность, симметричность равенства;
  - `cache_audio_key` (`app/services/tts.py`) — детерминизм; разные
    входы дают разные ключи;
  - `select_history_window` (`app/services/tutor/chat_context.py`) —
    результат — суффикс входа, порядок сохранён, не длиннее
    `max_messages`;
  - guardrails (`app/domain/guardrails.py`) — функции без исключений на
    произвольном юникоде;
  - `suggested_new_cards` (`app/domain/daily.py`, если 7.1 сделан) —
    границы `0 … new_items_per_day`.

### DoD

- [ ] Полный прогон ×3 без флака. Отчёт; реестр.
