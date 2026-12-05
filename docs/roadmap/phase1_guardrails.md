# Фаза 1 — Правда и защита от дрейфа

Три стейджа. После них проект «не врёт» о себе и защищён от тихого
расхождения документации, контрактов и кода. Прочитать сначала:
`docs/roadmap/README.md` §4–§6.

---

## Stage 6.5.1 — Правдивая документация + защита от дрейфа

Сложность 🟢 · Приоритет P0 · После 6.4.10. Кода почти не трогает.

### Зачем

README — первый экран портфолио, и сегодня он расходится с кодом:
вступление описывает «этапы 1–5», каталог `integrations/` «пока не
создан» (он есть), в таблице команд меньше половины, в таблице API 7
маршрутов из 16, в таблице переменных 5 ключей из 33. `.env.example`
содержит 15 ключей из 33. `docs/STAGE_6_4_PLAN.md` заявлен как «план,
ждёт согласования», хотя Stage 6.4.1–6.4.9 сданы.

### Задачи

**1. `.env.example` — все ключи.** Каждое поле `Settings`
(`app/core/config.py`) получает строку `ИМЯ_ПОЛЕМ_ВЕРХНИМ_РЕГИСТРОМ=`
со значением по умолчанию и комментарием в одну-две строки. Секретные
ключи (`TELEGRAM_BOT_TOKEN`, `LLM_API_KEY`, `TTS_API_KEY`) — с пустым
значением. Группировать по смыслу: приложение, LLM, чат, TTS, пул БД,
квиз. Отсутствующие сейчас ключи (18): `LLM_CHAT_MIN_INTERVAL_SECONDS`,
`CHAT_HISTORY_LAST_N`, `PHONETIC_HINT_FADE_WEEKS`, `DB_POOL_SIZE`,
`DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_SECONDS`, `QUIZ_LEVEL_STREAK_NEEDED`,
`FORGOTTEN_REPORT_INTERVAL_DAYS`, `TTS_ENABLED`, `TTS_PROVIDER`,
`TTS_BASE_URL`, `TTS_API_KEY`, `TTS_MODEL`, `TTS_VOICE`,
`TTS_TIMEOUT_SECONDS`, `TTS_RETRY_ATTEMPTS`, `TTS_CACHE_DIR`,
`LLM_CHAT_CLAIM_TIMEOUT_SECONDS`. `TEST_DATABASE_URL` — не поле
`Settings`; упомянуть закомментированной строкой.

**2. Защита от дрейфа — `tests/unit/test_env_example.py`.** Два теста:

- множество ключей `.env.example` (строки по шаблону
  `^[A-Z][A-Z0-9_]*=`) **равно** `{name.upper() for name in
  Settings.model_fields}`;
- значения ключей, содержащих `KEY` или `TOKEN`, пустые.

pydantic-settings сопоставляет имена полей с переменными окружения без
учёта регистра, поэтому правило «поле ↔ ключ» точное.

**3. README — переписать устаревшее, сохранить точное.** Структура:

1. Заголовок и три предложения: что это, для кого, чем отличается.
2. «Что умеет бот» — таблица **всех** команд (снять фактический список с
   `app/bot/handlers/`: `/start /help /lesson /review /quiz /forgotten
   /generate /chat /close /history /profile /settings /stats /token
   /cancel`) с колонками «команда — что делает — когда доступна».
3. «HTTP API» — полная таблица: `GET /health`, `GET /ready` и 16
   маршрутов `/api/v1/...` (фактический список — `app/api/routes/v1.py`).
4. «Как это устроено» — дерево `app/` со **всеми** каталогами
   (`integrations/`, `eval/` тоже) и принципы: один процесс — два
   компонента; хендлеры без бизнес-логики; никаких глобальных сессий;
   миграции отдельно от приложения; LLM — композиция слоёв.
5. «AI-инженерия» — обязательная секция портфолио: structured output и
   repair, версии промптов, claim и fencing, идемпотентность, TTS
   single-flight, eval-слой, сквозные тесты бота. 10–15 строк со
   ссылками на файлы.
6. Быстрый старт (без Docker и с Docker), таблица переменных (все
   ключи).
7. «Проверки качества» — команды gate и **фактические** числа тестов из
   последнего прогона (после 6.4.10).
8. «Что проверено и как» — честно: unit; integration на реальном
   PostgreSQL; сквозные тесты через диспетчер aiogram с подменённым
   Telegram API; **с реальным Telegram-токеном бот не запускался**
   (оставить, пока это правда — и убрать, когда пользователь запустит).
9. «Известные ограничения» — один список вместо разбросанных оговорок:
   single-flight TTS — на процесс; rate limit — фиксированное окно; LLM —
   at-least-once; модерации контента нет; ES — задел без гарантий;
   delayed recall — n/a без реальных попыток; Docker-образ проверяется
   только в CI.
10. Существующие секции этапов (профиль, уроки, SRS, 6.1, 6.4.x)
    сохранить, убрав утверждения, которые перестали быть правдой.

Числа брать из кода и прогонов, не из памяти: тесты — из вывода pytest,
выражения — из сида.

**4. `docs/STAGE_6_4_PLAN.md`.** Не удалять (это дизайн-запись). В
начало — блок статуса: «Реализовано в Stage 6.4.1–6.4.9 (см. `git log`);
документ сохранён как исторический план; актуальное состояние — в
README и `docs/roadmap/README.md`». Исправить строки 1–6.

**5. `CHANGELOG.md`** (формат Keep a Changelog, язык русский). Раздел
`Unreleased` + записи по коммитам из `git log` (`627dc27` Stage 1;
`d852d9e` Stages 2–5; `075af04` Stages 6.1–6.3; `ed58c4b`…`0bf458f`
Stage 6.4.x; далее — Stage 6.4.10). Не придумывать: только то, что
следует из сообщений коммитов и README.

**6.** Вписать в реестр `docs/roadmap/README.md` §11 фактическое число
тестов после 6.4.10.

### DoD

- [ ] `tests/unit/test_env_example.py` зелёный; в `.env.example` все
      ключи `Settings`.
- [ ] В README нет устаревших фраз: `grep -n "этапы 1–5\|пока не создан\|
      Скоро:" README.md` — пусто.
- [ ] Таблицы команд и API полные (сверить с кодом).
- [ ] `CHANGELOG.md` есть; статус `docs/STAGE_6_4_PLAN.md` исправлен.
- [ ] Полный прогон ≥ N; pre-commit — все хуки; отчёт; реестр.

### Не делать

Код не менять (кроме нового теста). Честные ограничения не удалять.
Не писать «production-ready», «измеренное качество», «любой язык».

---

## Stage 6.5.2 — Контракты и CI

Сложность 🟡 · Приоритет P0 · После 6.5.1. Жёлтая из-за CI: локально
Docker нет, поэтому job сборки образа проверяется только пушем.

### Зачем

Контракты и качество сегодня держатся на дисциплине: удалённый маршрут или упавшее покрытие ничем не заметно, кроме внимания ревьюера. Снимок схемы, храповик покрытия и сборка образа в CI превращают это в механические проверки.

### Задачи

**1. Снимок OpenAPI — `tests/contract/test_openapi_snapshot.py`.**

- Снимок: `tests/contract/openapi.json` — `json.dumps(app.openapi(),
  indent=2, ensure_ascii=False, sort_keys=True)`, приложение строится
  `create_app(make_settings())` (без lifespan — БД не нужна).
- Тест: текущая схема **равна** снимку.
- Пересоздание: переменная `UPDATE_API_SNAPSHOT=1` — тест записывает
  файл и проходит. Файл пишется через `Path.write_text` (без `print`).
- Добавить `tests/contract/__init__.py` (как в `tests/unit`).

Правило на все следующие стейджи: снимок меняется только **аддитивно**
(новый маршрут, новый необязательный параметр или поле). Удаление,
переименование, сужение типа, новый обязательный параметр — запрещены без
явного разрешения в ТЗ. Изменение снимка — в том же коммите, что и
маршрут.

**2. Coverage-храповик.**

- `uv add --dev pytest-cov` (обновит `pyproject.toml` и `uv.lock`).
- В `pyproject.toml` (сначала без `fail_under`):

  ```toml
  [tool.coverage.run]
  branch = true
  source = ["app"]

  [tool.coverage.report]
  show_missing = true
  ```

- С этим конфигом замерить базу: `uv run pytest -q --cov
  --cov-report=term`.
- Вписать `fail_under = <база, округлённая вниз до целого>`.

- CI и `scripts/check_all.sh`: `uv run pytest -q --cov
  --cov-report=term-missing`.
- Политика: `fail_under` только растёт. Стейдж, который его уменьшает, не принимается.

**3. CI — `.github/workflows/ci.yml`.**

- `concurrency: { group: "ci-${{ github.workflow }}-${{ github.ref }}",
  cancel-in-progress: true }`, `timeout-minutes: 25` на job.
- Job `pre-commit`: `uv sync` → `uv run pre-commit run --all-files`.
- Job `docker` (Postgres — service container, как в `checks`):
  `docker build -t ai-lexi-loop:ci .` → `docker compose config -q` →
  `docker run --rm --network host -e DATABASE_URL=<тестовый DSN>
  ai-lexi-loop:ci alembic upgrade head` → `docker run -d --name app
  --network host -e DATABASE_URL=<…> -e TESTING=true -e PORT=8000
  ai-lexi-loop:ci` → `curl --retry 20 --retry-delay 1 --retry-connrefused
  -fsS http://localhost:8000/health` и `/ready` (ожидание 200) → в конце
  `docker logs app` (в логах job).
- Закрепить actions за SHA коммита. SHA брать **только** из команды,
  не из памяти: `git ls-remote https://github.com/actions/checkout
  "refs/tags/v4^{}"` (для annotated tag; если вывод пуст — `refs/tags/v4`),
  так же для `astral-sh/setup-uv` (`v5`). Рядом — комментарий `# vX.Y.Z`.
  Если сети нет — оставить теги и отметить это в отчёте.
- Матрица Python остаётся 3.12 и 3.13.

**4. `.github/dependabot.yml`:** `uv` (еженедельно, `directory: "/"`),
`github-actions`, `docker`. Зависимость `uv` обновляет только `uv.lock`.

**5.** `scripts/check_all.sh`: добавить `pre-commit run --all-files` и
`--cov`. README «Проверки качества» обновить.

### DoD

- [ ] Снимок OpenAPI зафиксирован, тест зелёный.
- [ ] `fail_under` равен измеренной базе; три полных прогона с `--cov`
      зелёные.
- [ ] YAML прочитать внимательно (PyYAML в проекте нет, локального
      валидатора тоже); окончательную проверку даёт пуск CI после пуша.
- [ ] После пуша CI зелёный, включая `pre-commit` и `docker`: проверить
      `https://api.github.com/repos/lyakoway/ai-lexi-loop/actions/runs?per_page=3`
      (в отчёте — статус).

### Эскалация

Job `docker` упал, и причина не видна из лога с первого-второго раза —
передать лог 5.4 или пользователю.

---

## Stage 6.5.3 — Тестовая БД, неограниченные запросы, индексы

Сложность 🟡 · Приоритет P1 · После 6.5.2 (есть снимок API).

### Зачем

Тестовая база чистится по фиксированному списку таблиц — новая таблица без внешнего ключа будет протекать между тестами. В горячих запросах нет индексов и лимитов, что на росте данных превращается в деградацию.

### Задачи

**1. `reset_database` достаёт до всех таблиц** —
`tests/integration/conftest.py:91-105`. Список `TRUNCATE` вынести в
константу `TRUNCATE_TABLES` и собирать SQL из неё. Новый тест
`tests/integration/test_reset_database_coverage.py`: для каждой таблицы
`Base.metadata.sorted_tables`:

- есть колонка `user_id`/`owner_user_id` с внешним ключом на `users` →
  таблица либо в `TRUNCATE_TABLES`, либо ссылается на таблицу из списка
  (`TRUNCATE … CASCADE` заденет её);
- хранит пользовательские данные **без** внешнего ключа на `users` →
  обязана быть в списке явно (сейчас такая — `analytics_events`);
- таблиц без пользовательских колонок правило не касается
  (`llm_calls`, `tts_calls`, `tts_audio`).

Внешние ключи брать из `table.foreign_keys` (`fk.column.table.name`).

**2. Сброс метрик между тестами.** В `tests/conftest.py` — autouse
fixture, вызывающий `app.core.metrics.reset_counters()` до и после
теста. Сегодня счётчики утекают между тестами.

**3. Неограниченные запросы.**

- `TutorConversationRepository.list_for_user` → параметр `limit`;
  сервис — `list_chats(user_id, *, limit=50)`; API
  `GET /api/v1/tutor/chat?limit=50` (`Query(50, ge=1, le=200)`).
- `GET /api/v1/tutor/chat/{id}/messages?limit=100`
  (`Query(100, ge=1, le=100)`): лимит диалога — 100 сообщений, значит по
  умолчанию возвращается всё как раньше.
- `QuizEvaluationRepository.count_for_user` → `select(func.count())`.
- `GenerationService.accept_drafts` (`generation.py:272-301`): один вызов
  `find_existing_texts` до цикла вместо `get_by_language_and_text` на
  каждый черновик.

Оба параметра — аддитивные; пересоздать снимок OpenAPI.

**4. Индексы горячих путей** — новая миграция (номер — следующий за
текущей головой; проверить `uv run alembic heads`), и те же `Index(...)` в
моделях, с **совпадающими именами**:

| Имя | Таблица и колонки |
| --- | --- |
| `ix_expression_progress_user_next_review` | `expression_progress (user_id, next_review_at)` |
| `ix_expression_progress_user_shown_at` | `expression_progress (user_id, shown_at)` |
| `ix_analytics_events_user_name_occurred_at` | `analytics_events (user_id, event_name, occurred_at)` |

`upgrade` — `op.create_index`, `downgrade` — `op.drop_index`. Стиль имён —
как у `ix_analytics_events_user_occurred_at`
(`app/db/models/analytics.py:24`).

### Тесты

Метatest покрытия (пункт 1); индексы существуют после миграции (запрос к
`pg_indexes`); `downgrade` их убирает; API с `limit` возвращает не больше
`limit` и 422 на `limit=0`; `count_for_user` равен числу строк.

### DoD

- [ ] Миграция up/down; `uv run alembic heads` — одна голова.
- [ ] Снимок OpenAPI обновлён аддитивно.
- [ ] Полный прогон ≥ N, ×1; pre-commit; отчёт; реестр.
