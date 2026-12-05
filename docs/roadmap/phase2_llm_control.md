# Фаза 2 — Управляемый AI: стоимость и качество

Пять стейджов про LLM-слой. Порядок выполнения: 6.6.1 → 6.7.1 → 6.6.2 →
6.7.2 → 6.6.3. (6.7.3 «заземлённый тьютор» описан в
`phase3_feedback_eval.md`: он идёт после eval v2.) Прочитать сначала:
`docs/roadmap/README.md` §4–§6.

Общее для всей фазы: LLM-клиент — композиция слоёв
(`app/integrations/llm/client.py:240-266`). Новые слои добавляются
**внутрь** композиции; сервисы продолжают зависеть только от протокола
`StructuredLlmClient`.

---

## Stage 6.6.1 — Лимиты стоимости LLM

Сложность 🟡 · Приоритет P0 · После 6.5.2. Жёлтая: счётчик с
конкурентным инкрементом и новый слой в композиции.

### Зачем

Сегодня платный вызов ничем не ограничен: зациклившийся клиент или опечатка
в конфиге — счёт от провайдера. `llm_calls` сознательно не привязан к
пользователю, поэтому бюджеты считаются отдельной таблицей.

### Дизайн (решено, не пересматривать)

- **Кто платит.** `LlmRequest.subject_user_id: int | None = None`
  (аддитивное поле). Запросы без субъекта (оценка судьи в eval) бюджетов
  не касаются.
- **Сутки — UTC.** Дата `day` в таблице — UTC-день; сброс в полночь UTC.
- **Таблица `llm_usage_daily`** (`app/db/models/llm.py`, миграция —
  следующий номер): `user_id BIGINT FK users ON DELETE CASCADE`,
  `day DATE`, `calls INT DEFAULT 0`, `input_tokens INT DEFAULT 0`,
  `output_tokens INT DEFAULT 0`, `estimated_cost FLOAT`, `updated_at`;
  первичный ключ `(user_id, day)`. Только счётчики, без содержимого.
- **Репозиторий `LlmUsageRepository`** (`app/repositories/llm_usage.py`):
  - `try_reserve(user_id, day, *, limit) -> bool` — условный инкремент:

    ```sql
    UPDATE llm_usage_daily SET calls = calls + 1
    WHERE user_id = :u AND day = :d AND calls < :limit
    RETURNING calls;
    ```

    0 строк → `INSERT … ON CONFLICT (user_id, day) DO NOTHING` → повторить
    UPDATE один раз; снова 0 строк → лимит исчерпан, вернуть `False`.
  - `add_usage(user_id, day, *, input_tokens, output_tokens, cost)` —
    атомарные инкременты теми же выражениями SQL.
  - `spent_today(user_id, day) -> LlmUsageSnapshot` (calls, tokens, cost).
  - `spent_globally(day) -> int` — `SUM(calls)` за сутки.
- **Лимиты в конфиге** (0 = без лимита; валидатор «не отрицательные»):
  `llm_daily_call_limit: int = 300`, `llm_daily_token_limit: int =
  400_000`, `llm_daily_cost_limit_usd: float = 1.0`,
  `llm_global_daily_call_limit: int = 3000`.
- **Слой `BudgetedLlmClient(inner, session_factory, settings)`** в
  `app/integrations/llm/budget.py`:
  1. субъекта нет — `await self._inner.complete(request)`;
  2. мягкие проверки по накопленному за сутки: токены или стоимость уже
     ≥ лимита → отказ;
  3. глобальная проверка `spent_globally(day) < global_limit`;
  4. `try_reserve` → `False` → отказ;
  5. вызов `inner`; успех → `add_usage` **best-effort** (ошибка БД —
     warning-лог и ответ всё равно возвращается); исключение прокидывается
     как есть.
- **Отказ — типизированный:** `LlmBudgetExceeded(LlmError)` в
  `app/integrations/llm/exceptions.py`, с атрибутом `reason: str`
  (`"call_limit"` | `"token_limit"` | `"cost_limit"` |
  `"global_call_limit"`). Сервисы уже ловят `LlmError` и возвращают
  честное «AI временно недоступен» — **контракты не меняются**.
- **Композиция:** `StructuredClient(ObservingLlmClient(BudgetedLlmClient(
  provider)))` в `build_llm_client`. Отказ по бюджету происходит **до**
  наблюдающего слоя: это не ошибка провайдера и не вызов. Счётчик
  метрик `llm_budget_rejections_total`.
- **Цена.** Таблицу цен перенести в `app/domain/pricing.py`
  (`app/eval/pricing.py` остаётся и делает ре-экспорт — импорты eval не
  меняются). `LlmCallRecorder` заполняет `estimated_cost` успешного вызова,
  когда модель и токены известны цене; неизвестная цена — `NULL`, как
  сейчас. Лимит стоимости считается только по «ценным» вызовам —
  задокументировать.
- **Кто указывает субъекта.** Пять мест построения `LlmRequest`:
  `app/services/tutor/chat.py:378`, `app/services/quiz.py:210`,
  `app/services/placement.py:89`, `app/services/tutor/generation.py:154`,
  `app/services/tutor/service.py:139` — добавить
  `subject_user_id=user_id`. В `StructuredClient.complete_structured`
  repair-запрос наследует `subject_user_id`.
- **Eval вне бюджетов.** `build_llm_client(..., enforce_budget: bool =
  True)`; `app/eval/runner.py:562-567` передаёт `enforce_budget=False`.
  Это единственная разрешённая правка eval-слоя в стейдже.

### Тесты

- `tests/unit/test_budgeted_llm_client.py` (фейковый inner + фейковый
  репозиторий): без субъекта — проход и ноль вызовов репозитория; отказ
  на каждом из четырёх лимитов — `LlmBudgetExceeded` с нужным `reason`,
  inner не вызван; успех — `add_usage` вызван; inner поднял исключение —
  прокинуто; `add_usage` упал — ответ возвращён.
- `tests/integration/test_llm_budget.py` (реальная БД): 50 конкурентных
  `try_reserve` при лимите 10 → ровно 10 `True`; накопление usage;
  другой день независим; `llm_calls.estimated_cost` заполнен для модели
  из таблицы цен и `NULL` для неизвестной.
- Сервисный уровень: при исчерпанном бюджете `ChatService.send_message`
  возвращает `ChatUnavailable(reason="llm_error")`, LLM не вызван,
  claim освобождён, событие `tutor_chat_message` с `success: false`.
- `run_eval` завершается при `llm_daily_call_limit=1`.

### Документация

README: секция «Лимиты стоимости» (что считается, когда сбрасывается,
какие ответы видит пользователь, что лимит стоимости работает только при
известной цене). `.env.example`: четыре ключа (тест дрейфа из 6.5.1
напомнит).

### DoD

- [ ] Миграция up/down, одна голова; снимок OpenAPI не изменился.
- [ ] Все тесты выше зелёные; полный прогон ×3 (конкурентный тест).
- [ ] README, `.env.example`, CHANGELOG; отчёт; реестр.

### Эскалация

Конкурентный тест флакит, или для реализации пришлось менять результат
`ChatService`/`QuizService` (контракт).

---

## Stage 6.7.1 — Выходные guardrails

Сложность 🟡 · Приоритет P1 · После 6.5.2. Жёлтая: встраивается в
`StructuredClient.complete_structured` (аккуратно, там repair-логика
Stage 6.1).

### Зачем

Схема проверяет **форму** ответа, но не **содержание**: модель может
вернуть валидный JSON с обрывками служебной разметки (`USER DATA`,
`CONVERSATION CONTEXT`), с зацикленным повтором, а для чата — уйти на
родной язык пользователя вместо изучаемого. Всё это детерминированно
ловится без второго вызова модели.

### Дизайн (решено)

- **Чистые функции — `app/domain/guardrails.py`** (без I/O, без
  исключений):

  | Функция | Правило |
  | --- | --- |
  | `contains_scaffolding(text, markers)` | в тексте есть служебный маркер |
  | `find_repetition(text, *, min_chars=30, repeats=3)` | сегмент (предложение или строка) длиной ≥ `min_chars` встречается ≥ `repeats` раз после нормализации пробелов |
  | `native_script_share(text)` | доля кириллицы среди букв кириллицы и латиницы; `None`, если букв нет |

  Маркеры: `USER DATA`, `UNTRUSTED`, `CONVERSATION CONTEXT`,
  `RECENT DIALOG HISTORY`, `NEW USER MESSAGE`, `Rules:`, а также имена
  полей схемы в кавычках с двоеточием (`"reply":`).
- **Правила — `app/integrations/llm/guards.py`.** `OutputGuard` (Protocol):
  `name: str`; `violations(model) -> tuple[str, ...]`. Реализации:
  `ScaffoldingGuard` (все строковые поля верхнего уровня),
  `RepetitionGuard(fields)`, `NativeScriptGuard(field, max_share=0.25)`.
- **Реестр по имени схемы** (интеграции не импортируют сервисы):
  `guard_registry(settings) -> dict[str, tuple[OutputGuard, ...]]`:
  `ChatReplyOut` → scaffolding + repetition(`reply`);
  `QuizEvaluationOut` → scaffolding + repetition(`explanation`);
  `ExplanationOut` → scaffolding + repetition(`explanation`);
  `GeneratedSetOut` → scaffolding. Схема вне реестра → только
  `ScaffoldingGuard`.
- **Язык ответа (решение Д1).** `NativeScriptGuard("reply")` для
  `ChatReplyOut` включается флагом `llm_guard_target_language: bool =
  False`. Флаг включается в 6.8.2, когда фикстуры будут переписаны под
  «reply на изучаемом языке». До этого — выключен: текущие фикстуры v1
  содержат ответы на русском.
- **Применение — в `StructuredClient.complete_structured`:**

  1. `complete` → `parse_structured` → `run_output_guards(model)`.
  2. Парсинг или guard failed → один repair-вызов (как сейчас) с
     инструкцией, где **к именам нарушений** добавлена подсказка без
     текста ответа.
  3. После repair снова парсинг и guards; неудача →
     `LlmOutputFormatError("model answer failed guardrails: <rules>")`.

  Не больше двух `complete()` на запрос — бюджет claim timeout из 6.4.2
  не меняется.
- **Сервисная чистка (не guard):** в `ChatService` после успешного вызова
  `correction`, совпадающий с сообщением пользователя после
  нормализации (`normalize_expression` из
  `app/services/tutor/generation.py:55`), обнуляется вместе с
  `correction_note` (`model_copy(update=…)`). «Исправление», которое
  ничего не исправляет, хуже отсутствующего.
- **Наблюдаемость:** счётчики `llm_guard_violations_total`,
  `llm_guard_sanitizes_total`; лог INFO
  `structured output guard schema=%s rules=%s attempt=%s` — без
  содержимого.

### Тесты

- Табличные unit-тесты трёх чистых функций (включая кириллицу+латиницу,
  эмодзи, пустую строку).
- `StructuredClient` со сценарным inner: нарушение → repair → успех
  (ровно 2 вызова); нарушение в обоих → `LlmOutputFormatError`; чистый
  ответ → 1 вызов.
- Сервисный: ответ с `correction`, равным сообщению, → поля пустые.
- `tests/integration/test_eval_smoke.py` остаётся зелёным на фикстурах
  v1 (флаг языка выключен) — это проверка, что guards не задевают
  валидные ответы.

### Документация

README: секция «Guardrails» — какие правила, что происходит при
нарушении, что флаг языка выключен и почему. `.env.example`: один ключ.

### DoD

- [ ] Снимок OpenAPI не изменился; контракты сервисов не изменились.
- [ ] Тесты выше зелёные; полный прогон ×1; pre-commit; отчёт; реестр.

---

## Stage 6.6.2 — Кэш объяснений между пользователями

Сложность 🟢 · Приоритет P1 · После 6.7.1.

### Зачем

Объяснение выражения зависит только от карточки, версии промпта, родного
языка и уровня — пользовательского текста в нём нет. Десять учеников,
нажавшие «Объяснить» на одно выражение, сегодня платят десять раз.

### Дизайн

- Таблица `tutor_explanations` (миграция): `expression_id FK expressions
  ON DELETE CASCADE`, `prompt_version VARCHAR(32)`,
  `native_language VARCHAR(8)`, `target_language VARCHAR(8)`,
  `level VARCHAR(8)`, `payload JSONB`, `created_at`; уникальность по
  пяти первым колонкам. Без `user_id` — доступ по-прежнему закрывается
  проверкой «выражение выдано пользователю» **до** обращения к кэшу.
- Репозиторий `TutorExplanationRepository`: `get(...) -> payload | None`
  (с учётом TTL), `put(...)` — запись внутри **savepoint**
  (`session.begin_nested()`, прецедент —
  `app/repositories/chat.py:395`): ошибка записи откатывает только
  savepoint и не ломает объяснение.
- `TutorService.explain_expression` (`app/services/tutor/service.py`):
  после проверок доступа — поиск в кэше; попадание →
  `TutorExplanation(explanation=…, expression=…, prompt_version=…,
  cached=True)`; иначе LLM → guards → запись в кэш (best-effort).
- `TutorExplanation.cached: bool = False` — аддитивное поле результата;
  ответ API не меняется (снимок не меняется). Событие `tutor_explained`
  получает свойство `cached`.
- Конфиг: `tutor_explanation_cache_ttl_days: int = 90` (валидатор ≥ 1).
  Смена версии промпта делает кэш холодым автоматически — она в ключе.
- Личные карточки пользователя (`owner_user_id` задан) кэшируются на общих
  основаниях: ключ содержит `expression_id`, доступ закрыт проверкой.

### Тесты

Два пользователя, которым выдано одно выражение → один вызов LLM;
смена `prompt_version` → промах; истёкший TTL (передаваемое время) →
промах; ошибка LLM → строки в кэше нет; ошибка записи в кэш → объяснение
возвращено; чужое выражение → `expression_not_found` и кэш не читался.

### DoD

- [ ] Миграция up/down; метatest из 6.5.3 зелёный (таблица каскадится от
      `expressions`).
- [ ] Снимок OpenAPI не изменился. Полный прогон; отчёт; реестр.

---

## Stage 6.7.2 — Каскад моделей: дешёвая → сильная

Сложность 🔴 (рекомендована 5.4) · Приоритет P1 · После 6.6.1 и 6.7.1.
Красная: меняется формула бюджета claim timeout из Stage 6.4.2.

### Зачем

Рутинные ответы по силам дешёвой модели; сильная нужна редко. Каскад
даёт качество сильной модели по цене дешёвой: повышаем модель только
когда дешёвая два раза не выдала валидный структурированный ответ.

### Дизайн (решено)

- Конфиг: `llm_strong_model: str = ""` (пусто — каскад выключен).
  Валидация при старте: непустое значение при `llm_enabled=False` —
  ошибка конфигурации.
- **Единственный триггер:** после repair всё ещё `LlmOutputFormatError`
  (невалидный JSON или guard). Тогда — **третий** `complete()` с теми же
  сообщениями, что в исходном запросе, `model=llm_strong_model`,
  `prompt_version=f"{версия}+strong"`. Результат прогоняется через
  `parse_structured` и guards; неудача → `LlmOutputFormatError`.
- **Никогда не каскадим** при `LlmTransportError` и `LlmProviderError`:
  сильная модель не чинит аварию; у 4xx повтор бессмыслен.
- Каскад только когда запрос шёл на модель по умолчанию
  (`request.model is None`): запрос с явно заданной моделью (судья) не
  перенаправляется.
- **Бюджет claim timeout.**
  `Settings.calculated_chat_claim_timeout_seconds`
  (`app/core/config.py:184-198`): число `complete()` на запрос — 3 при
  включённом каскаде, иначе 2; формула
  `ceil(completes × llm_timeout_seconds × (llm_retry_attempts + 1) × 1.1)`.
  `_validate_chat_claim_timeout` и тексты ошибок используют новую
  величину. Юнит-тесты формулы в `tests/unit/test_config.py` — оба случая.
- Слой бюджета считает третий вызов (6.6.1); телеметрия пишет фактическую
  модель. Счётчик `llm_cascade_total`.

### Тесты

Со сценарным inner: дешёвая дважды невалидна, сильная валидна → 3 вызова,
модели в телеметрии `[default, default, strong]`; каскад выключен →
`LlmOutputFormatError` после 2 вызовов; сильная тоже невалидна → ошибка;
дешёвая подняла `LlmTransportError` → каскада нет; `request.model` задан →
каскада нет; дешёвая валидна с первого раза → 1 вызов.

### DoD

- [ ] Контракты API не изменились; `chat_claim_timeout` покрыт тестами
      для обоих режимов.
- [ ] Полный прогон ×3 (влияет на тайминги claim). README: секция
      «Каскад моделей». Отчёт; реестр.

---

## Stage 6.6.3 — Предохранитель

Сложность 🟢 · Приоритет P2 · После 6.5.2.

### Зачем

При аварии провайдера каждый запрос платит полную цену retry, а пул
запросов держит соединения. Предохранитель после N неудач подряд
отвечает мгновенно тем же честным «AI временно недоступен» и даёт
провайдеру выдохнуть.

### Дизайн

- `app/integrations/circuit.py`: `CircuitBreaker(failure_threshold,
  open_seconds, *, now: Callable[[], float] = time.monotonic)`; состояния
  `closed` / `open` / `half_open`; `allow() -> bool`,
  `record_success()`, `record_failure()`. Без `await` внутри — защита от
  гонок не нужна. Время **внедряется**: тесты без `sleep`.
- Неудачи считаются только «повторяемые»: транспорт, 5xx, 429. Прочие 4xx
  предохранитель не трогают.
- Ошибки: `LlmCircuitOpenError(LlmError)`,
  `TtsCircuitOpenError(TtsError)`. Сервисы уже gracefully обрабатывают
  базовые классы — контракты не меняются.
- Подключение: в начале `OpenAiCompatibleClient.complete` и
  `OpenAiTtsProvider.synthesize` — `allow()` (при `False` — исключение
  открытого предохранителя); после вызова — `record_success()` или
  `record_failure()` в зависимости от исхода.
- Конфиг: `llm_circuit_failure_threshold: int = 5`,
  `llm_circuit_open_seconds: float = 30.0`, `tts_circuit_failure_threshold`,
  `tts_circuit_open_seconds` (те же значения).
- Честно в README: предохранитель — **на процесс**. N реплик — N
  независимых предохранителей.

### Тесты

Порог достигнут → `open`, запрос отклонён без вызова; по истечении
`open_seconds` (сдвиг `now`) — `half_open`, один пробный запрос; пробный
успешен → `closed` и счётчик неудач сброшен; пробный неудачен → `open`
заново; 4xx не считается неудачей. Для TTS — те же кейсы.

### DoD

- [ ] Без `sleep` в тестах; контракты не изменились; полный прогон;
      README; `.env.example`; отчёт; реестр.
