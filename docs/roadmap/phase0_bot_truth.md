# Фаза 0 — Stage 6.4.10: бот, который действительно работает

Сложность 🟡 · Приоритет P0 · Зависимостей нет. Прочитать сначала:
`docs/roadmap/README.md` §4–§6.

## Почему этот стейдж первый

На коммите `0bf458f` три сданные фичи не работают в реальном боте: чат
(`/chat` падает), кнопка озвучки никогда не отображается, `/generate`
всегда упирается в «Профиль не найден». Причины — в проводке между
хендлером и диспетчером aiogram, которую не видят юнит-тесты. Подробности
и подтверждение — `README.md` §3.2.

Стейдж делает две вещи: **чинит проводку** и **добавляет сквозные тесты**,
чтобы этот класс дефектов больше не возвращался. Продуктовая логика
урока, повторения и генерации не меняется — это явно разрешённое ТЗ
исключение из правила «не трогать `/lesson`, `/review`, `/generate`».

## Факты об aiogram 3.31, на которые опирается всё дальше

Проверено на установленной версии. Не «дополняйте» их по памяти.

1. Хендлер получает событие **первым позиционным аргументом**; каждый
   другой объявленный параметр внедряется **по имени** из словаря,
   который заполнили middleware. Параметра `data` не существует.
2. Обязательный параметр, который никто не предоставил, → `TypeError`
   в момент диспатча; необязательный (`= None`) → молчаливо `None`.
3. Значит, чтобы получить значение из middleware, хендлер объявляет
   параметр **с тем же именем**: `tg_update_id: int | None = None`,
   `tts_available: bool = False`, `settings: Settings`.
4. Модульные роутеры (`router = Router(...)` в файлах хендлеров)
   цепляются ровно к **одному** диспетчеру на процесс: второй вызов
   `create_dispatcher` в том же процессе падает с
   `Router is already attached`. Поэтому в тестах диспетчер — fixture
   с `scope="session"`.
5. `MemoryStorage.close()` **не** сбрасывает состояние — сброс явный.

## Цель и измеримый результат

Сквозной прогон всех команд бота через настоящий `Dispatcher` +
`DbSessionMiddleware` + сервисы + тестовую БД зелёный; подменены только
Telegram API и провайдеры LLM/TTS.

## Что не входит

Новые функции, меню, тексты «Скоро», `set_my_commands` — это 6.9.3.
Кэш, бюджеты, guardrails — фаза 2. Полное приведение README — 6.5.1.

## Затрагивает

`app/bot/handlers/{chat,lesson,review,tutor,generate,stats_token,tts}.py`,
новый `app/bot/handlers/fallback.py`, `app/bot/keyboards/review.py`,
`app/bot/middlewares/di.py`, `app/bot/builder.py`, `app/bot/texts.py`,
`app/integrations/tts/__init__.py`, `app/core/config.py`,
`app/api/app.py`, `tests/integration/{bot_harness.py,test_bot_e2e.py}`
(новые), юнит-тесты хендлеров, `README.md`.

---

## Шаг 0. Каркас и красные тесты

1. Скопировать эталон в тесты:
   - `docs/roadmap/reference/bot_harness.py.txt` →
     `tests/integration/bot_harness.py`
   - `docs/roadmap/reference/test_bot_e2e.py.txt` →
     `tests/integration/test_bot_e2e.py`
2. Прогнать: `uv run pytest tests/integration/test_bot_e2e.py -q`.

Ожидание на немодифицированном коде — **7 failed, 1 passed**:

| Тест | Почему падает |
| --- | --- |
| `test_every_handler_dependency_is_injectable` | `cmd_chat[data]`, `cmd_history[settings]`, `on_chat_message[data]` |
| `test_lesson_card_offers_the_listen_button_when_tts_is_enabled` | нет кнопки `tts~` |
| `test_review_keyboard_never_contains_an_empty_row` | пустой ряд |
| `test_chat_dialog_runs_under_the_internal_user_id` | `TypeError … 'data'` |
| `test_generate_wizard_reaches_preview_and_accept` | нет превью |
| `test_plain_text_outside_any_flow_gets_a_hint` | молчание |
| `test_token_message_contains_real_line_breaks` | литеральные `\n` |

Проходит `test_new_user_can_start_and_read_help`.

Эталон проверен в форме «до исправлений» (3 аргумента
`create_dispatcher` + зависимость от `migrated_db`). В копии уже записана
целевая форма после шага 1: четыре аргумента, последний — `settings`.
Поэтому сразу после копирования файл соберётся, но упадёт на этапе
fixture — это нормально; шаг 1 это чинит.

**Тесты — спецификация.** Их нельзя удалять, помечать `skip`/`xfail` или
ослаблять ассерты. Если после честного исправления ассерт кажется
неверным — остановитесь и опишите почему (эскалация), не правьте молча.

**Ещё одно правило в каркасе.** Расширьте
`BotHarness.unsatisfied_dependencies`: параметр хендлера с именем
`data` — всегда проблема, даже необязательный (DI-данные словарём не
получают; именно так потерялся флаг TTS). После исправления список
проблем должен остаться пустым.

---

## Шаг 1. Настройки — один источник

Проблема: `app/bot/middlewares/di.py:93-106` пять раз зовёт глобальный
`get_settings()`. Telegram-путь игнорирует настройки приложения, а без
переменной `DATABASE_URL` в окружении middleware падает ещё до хендлера.

Сделать:

- `DbSessionMiddleware.__init__(session_factory, llm_client=None,
  tts_provider=None, settings: Settings | None = None)`; хранить
  `self._settings`; в `__call__` брать `self._settings`, и только если он
  `None` — откатываться к `get_settings()` (обратная совместимость с
  тестами, которые строят middleware без настроек).
- Все сервисы внутри middleware строить из этого объекта `settings`
  (`ChatService`, `QuizService`, `PlacementService`, `TtsService`).
- Положить его в данные: `data["settings"] = settings` — тогда хендлер
  может объявить `settings: Settings`.
- Корреляция логов: в начале `__call__` выполнить
  `token = request_id_var.set(f"tg-{update_id}")`, в `finally` —
  `request_id_var.reset(token)` (`app/core/context.py`; тот же приём, что
  в `app/api/middleware.py:31-32,48,64`). Лог в конце без содержимого:
  `logger.info("tg_update update_id=%s duration_ms=%.1f", …)`.
- `create_dispatcher(session_factory, llm_client=None, tts_provider=None,
  settings: Settings | None = None)` в `app/bot/builder.py:40-44` —
  передавать `settings` в middleware; **последним** подключить роутер
  `fallback` (шаг 7).
- `app/api/app.py:121` — передать настройки:
  `create_dispatcher(session_factory, llm_client, tts_provider, settings)`.

Тесты: в `tests/integration/test_bot_e2e.py` fixture `bot_dispatcher`
уже передаёт `make_settings(database_url=TEST_DATABASE_URL)`. Юнит-тест
middleware (существующий или новый в `tests/unit/`): middleware,
созданный с `settings=A`, кладёт в данные именно `A`.

---

## Шаг 2. TTS-провайдер в приложении

Сегодня `OpenAiTtsProvider` (`app/integrations/tts/openai_compatible.py:24`)
никем не создаётся: приложение физически не может озвучивать.

- `app/integrations/tts/__init__.py`: фабрика

  ```python
  def build_tts_provider(
      settings: Settings, http_client: httpx.AsyncClient
  ) -> TtsProvider:
      return OpenAiTtsProvider(
          http_client=http_client,
          base_url=settings.tts_base_url,
          api_key=settings.tts_api_key.get_secret_value(),
          model=settings.tts_model,
          default_voice=settings.tts_voice,
          timeout_seconds=settings.tts_timeout_seconds,
          retry_attempts=settings.tts_retry_attempts,
      )
  ```

  и экспорт `OpenAiTtsProvider` в `__all__` (по образцу LLM-пакета).
- `app/core/config.py`: model_validator по образцу
  `_validate_llm_settings` (`config.py:160-181`): при `tts_enabled=True`
  обязательны `TTS_BASE_URL` и `TTS_API_KEY` (`TTS_MODEL` имеет
  значение по умолчанию). Ошибка — на старте, не при первом клике.
- `app/api/app.py` (lifespan): один `httpx.AsyncClient` на процесс,
  создаётся, если включён LLM **или** TTS, и закрывается в `finally`;
  `tts_provider = build_tts_provider(settings, http) if
  settings.tts_enabled else None`; лог
  `tts integration enabled (provider=%s, model=%s)` — без ключей.

Тесты: кейсы валидатора в `tests/unit/test_config.py`; фабрика возвращает
объект с `name == "openai_compatible"`; тест lifecycle: с
`tts_enabled=True` и валидными настройками lifespan стартует и `/ready`
отвечает 200 (существующий паттерн `tests/integration/test_readiness.py`).

---

## Шаг 3. Чат: DI и внутренний идентификатор

`app/bot/handlers/chat.py`.

- Убрать параметр `data` у `cmd_chat` (строка 94) и `on_chat_message`
  (строка 173). Ключ идемпотентности строить из внедрённого
  `tg_update_id: int | None = None` (имя совпадает с ключом middleware,
  `di.py:70`); `_client_request_id` принимает `int | None`.
- **Идентичность.** `/chat`, `/close`, `/history` и сообщение в чате
  сначала резолвят пользователя:
  `user, profile = await resolve_user_and_profile(message.from_user.id,
  user_service, profile_service)` (`app/bot/handlers/navigation.py:29`).
  В сервисы передавать **только `user.id`**. Сейчас передаётся
  `message.from_user.id` — Telegram ID (строки 100, 105, 130, 135, 153,
  158, 178, 186).
- Нет профиля → `texts.PROFILE_EMPTY` с клавиатурой приглашения (как в
  `app/bot/handlers/lesson.py:118-119`), а не «тьютор временно
  недоступен». `StorageError` при резолве → `texts.CHAT_UNAVAILABLE` и
  лог по образцу `lesson.py:112-116`.
- `/history`: параметр `settings: Settings` теперь внедряется (шаг 1);
  `limit=settings.chat_history_last_n`.
- `/close` (`chat.py:137-140`): убрать дублирующиеся ветки — оба пути
  отвечают одним текстом.
- **Команды внутри чата.** Сейчас любой текст, кроме `/close` и
  `/history`, уходит модели — включая `/cancel` и `/lesson`. Правило как
  в квизе (`app/bot/handlers/quiz.py:135-139`): текст, начинающийся с
  `/`, выходит из режима чата (`state.clear()`) и отвечает
  `texts.CHAT_LEFT_BY_COMMAND` («Вы вышли из режима чата. Команда не
  выполнена — отправьте её ещё раз.»).

Юнит-тесты `tests/unit/test_chat_flow_handlers.py`: строка 131 сейчас
закрепляет ошибку (`assert_awaited_once_with(TEST_TELEGRAM_ID, …)`).
Заменить: фейковый `user_service` возвращает пользователя с
`id = 1`, Telegram ID остаётся `900000001`; ассерт — `1`.

---

## Шаг 4. Кнопка «Послушать»

`with_audio` читается из `data.get("tts_available")`, где `data` —
никем не предоставленный параметр или FSM-данные, куда флаг никто не
пишет. Результат: кнопки нет ни на первой, ни на следующих карточках.

- В хендлерах `lesson.py` (строки 54, 91, 103, 122, 133, 151, 211),
  `review.py` (49, 82, 93, 98, 108), `tutor.py` (131, 165, 177): убрать
  параметры `data`; точка входа (`/lesson`, кнопка меню, `/review`,
  кнопка меню) объявляет `tts_available: bool = False` и сохраняет флаг в
  FSM вместе с остальным: `state.update_data(tts_available=tts_available,
  …)`. Навигация по карточкам (`on_next_card`, возврат к карточке после
  объяснения) читает флаг из FSM-данных, где он теперь есть.
- `review.py:98`: `_start_by_user` вызывает `start_review_for_message`
  без флага — передать.
- `app/bot/keyboards/review.py:45`: ряд формируется списком строк;
  ряд с кнопкой добавляется только при `with_audio=True`. Пустых рядов
  быть не может по построению.
- Дубликат: `TtsCB` (`app/bot/handlers/tts.py:29`) и `ListenCB`
  (`app/bot/keyboards/tutor.py:17`) — один и тот же префикс `tts`.
  Оставить `ListenCB`, хендлер импортирует его.

Тесты: в `tests/unit/test_keyboards.py` — клавиатура повторения без
аудио не содержит пустых рядов и имеет 2 ряда, с аудио — 3 ряда; то же
для урока. Юнит-тесты хендлеров урока/повторения/тьютора, которые
передают `data={…}` — переписать на `tts_available=` и FSM-данные.

---

## Шаг 5. `/generate`: привязка к пользователю

`app/bot/handlers/generate.py`.

- `cmd_generate` (строки 51-56): резолвить пользователя
  (`ensure_registered` или `resolve_user_and_profile`); нет профиля →
  `texts.PROFILE_EMPTY` с клавиатурой приглашения, состояние не
  устанавливать; иначе `state.update_data(user_id=user.id)` **до**
  `set_state`. Дальше `_generate` (строка 126) и accept/reject (214, 245)
  находят `user_id`.
- Тема «любая» (строки 122-125): комментарий обещает вращение по темам
  **профиля**, код берёт все темы из `Topic`. Сохранить в FSM
  `gen_profile_topics=profile.topics`; при пустом списке — все темы.
- Остальное в визарде не трогать.

Тесты: юнит-тесты `generate`-хендлеров, где `state.get_data()` не
содержит `user_id` — обновить; сквозной `test_generate_wizard_…` зелёный.

---

## Шаг 6. Мелкие дефекты

- `app/bot/handlers/stats_token.py:81-83`: `"\\n\\n"` → `"\n\n"` (в
  f-строке сейчас литеральные `\n`).
- `app/bot/handlers/onboarding.py:112`: при ошибке валидации в лог
  попадает черновик профиля целиком. Логировать только имена полей.
- `app/bot/texts.py` `HELP_TEXT` (строки 50-64): перечислить все
  команды (`/quiz`, `/forgotten`, `/generate`, `/chat`, `/close`,
  `/history`), убрать строку «Скоро: аудио, упражнения и интервальные
  повторения» — всё это уже есть.

---

## Шаг 7. Ответ на нераспознанный ввод

Новый `app/bot/handlers/fallback.py` с роутером `name="fallback"`,
подключённым в `create_dispatcher` **последним**.

```python
@router.message()
async def on_unmatched(message: Message, state: FSMContext) -> None:
    if await state.get_state() is None:
        await message.answer(texts.FALLBACK_HINT, reply_markup=main_menu_keyboard())
    else:
        await message.answer(texts.FALLBACK_IN_FLOW)
```

Хендлер без фильтров перехватит всё, что не матчнулось раньше. Тексты в
`texts.py`: `FALLBACK_HINT` — «Не понял команду. Вот что умею:» + меню;
`FALLBACK_IN_FLOW` — «Этот шаг ждёт нажатия кнопки. /cancel — выйти.».
Команды, у которых нет хендлера (например `/foo`), тоже попадут сюда —
это нужно.

Проверить вручную по списку, что не сломалось: onboarding (свободный ввод
часового пояса), `/settings` (ввод пояса), `/generate` (ввод ситуации),
квиз (ответ текстом), чат. У всех есть свои хендлеры в более ранних
роутерах.

---

## Шаг 8. Документация

- `README.md`: короткая секция «Сквозные тесты бота» — что прогоняется
  через диспетчер, что подменяется, почему хендлеры не принимают `data`.
- Полное приведение README, CHANGELOG и `.env.example` — не здесь, а в
  6.5.1.

---

## DoD

- [ ] `tests/integration/test_bot_e2e.py`: **8 passed**; тест
      DI-контракта пуст (в том числе после добавления правила про `data`).
- [ ] Ни один хендлер не имеет параметра `data`.
- [ ] В `app/bot/` не осталось вызовов `get_settings()` кроме отката в
      middleware (`grep -rn "get_settings()" app/bot/`).
- [ ] `ChatService` из Telegram получает внутренний `users.id`
      (подтверждено сквозным тестом с Telegram ID `900000001` и
      внутренним `1`).
- [ ] TTS: провайдер создаётся в lifespan при `TTS_ENABLED=true`;
      конфиг без `TTS_BASE_URL`/`TTS_API_KEY` даёт ошибку старта; кнопка
      есть на первой и второй карточке урока и на карточке повторения.
- [ ] `create_dispatcher` вызывается в тестах ровно один раз на процесс
      (fixture `scope="session"`).
- [ ] Полный прогон ≥ 597 + новые; pre-commit — все хуки.
- [ ] Отчёт по шаблону со стоп-фразой; реестр §11 обновлён.

## Не делать

- Не менять сигнатуры и поведение сервисов (`ChatService`, `TtsService`,
  `LessonService`…) — только хендлеры и проводка.
- Не выносить FSM-хранилище наружу, не добавлять зависимости.
- Не «улучшать» тексты, меню и клавиатуры сверх перечисленного.

## Эскалация

Звать 5.4, если: каркас после шага 1 не проходит даже
`test_new_user_can_start_and_read_help`; сквозной тест падает по причине,
которой нет в таблице шага 0; исправление требует изменить сервис.
