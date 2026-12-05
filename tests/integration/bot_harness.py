"""Test harness: drive the bot the way Telegram does.

The REAL dispatcher, DI middleware, services and database take part in
every scenario; only the outside world is replaced — the Telegram Bot
API (a recording session) and the LLM/TTS providers (fakes). Handlers
are therefore invoked exactly the way aiogram invokes them, with
dependencies injected by parameter name. That seam is invisible to
per-handler unit tests, which call handlers directly with a pre-built
``data`` dict and cannot reveal a dependency that nothing provides.

aiogram facts this harness relies on (verified on aiogram 3.31):

- a handler receives the event as its first POSITIONAL argument and
  every other declared parameter by NAME, from the workflow data the
  middlewares filled; a required parameter nothing provides is a
  ``TypeError`` at dispatch time (``data`` is not a magic argument);
- module routers attach to exactly ONE dispatcher per process, so the
  dispatcher is session-scoped and only the fakes are reset per test;
- ``MemoryStorage.close()`` keeps the state: resetting is explicit.
"""

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.methods import EditMessageText, SendMessage, SendVoice, TelegramMethod
from aiogram.types import Chat, Message, TelegramObject, Update

from tests.conftest import FakeLlmClient

Button = tuple[str, str]  # (text, callback_data)

#: A Telegram id that is deliberately unlike any internal ``users.id``
#: (an identity sequence starting from 1): handlers must translate the
#: Telegram id into the internal one before calling services.
TELEGRAM_ID = 900000001

_BOT_TOKEN = "123456:TEST-TOKEN"  # never used: no request leaves the process


class RecordingSession(BaseSession):
    """Captures every Bot API call instead of talking to Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self._next_id = 0

    async def close(self) -> None:
        return None

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,
    ) -> Any:
        self.calls.append(method)
        self._next_id += 1
        if isinstance(method, SendMessage | SendVoice):
            return Message(
                message_id=self._next_id,
                date=datetime.now(UTC),
                chat=Chat(id=1, type="private"),
            )
        return True

    async def stream_content(  # type: ignore[override]
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncIterator[bytes]:
        yield b""


class FakeTtsProvider:
    """TTS provider stand-in that counts synthesis calls."""

    name = "e2e-fake"
    version = "e2e-1"

    def __init__(self) -> None:
        self.calls = 0

    async def synthesize(self, text: str, voice: str, accent: str) -> bytes:
        self.calls += 1
        return b"ID3e2e-fake-audio"


class ScriptedLlmClient(FakeLlmClient):
    """``FakeLlmClient`` whose scripted answers can be queued from a test."""

    def enqueue(self, content: str) -> None:
        self._contents.append(content)

    def reset(self) -> None:
        self._contents.clear()
        self.requests.clear()


def _message_payload(update_id: int, chat_id: int, text: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "E2E"},
            "text": text,
        },
    }


def _callback_payload(update_id: int, chat_id: int, data: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": str(update_id),
            "from": {"id": chat_id, "is_bot": False, "first_name": "E2E"},
            "chat_instance": "e2e",
            "data": data,
            "message": {
                "message_id": update_id,
                "date": 0,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": 1, "is_bot": True, "first_name": "Bot"},
                "text": "card",
            },
        },
    }


def _rows(method: TelegramMethod[Any]) -> list[list[Button]]:
    markup = getattr(method, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) or []
    return [
        [
            (
                str(getattr(button, "text", "")),
                str(getattr(button, "callback_data", "")),
            )
            for button in row
        ]
        for row in keyboard
    ]


class _KeyRecorder(BaseMiddleware):
    """Outer middleware remembering which dependency names were present."""

    def __init__(self, bucket: set[str]) -> None:
        super().__init__()
        self._bucket = bucket

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        self._bucket.update(data)
        return await handler(event, data)


class BotHarness:
    """Sends updates through the real dispatcher and records what went out."""

    def __init__(self, dispatcher: Dispatcher, errors: list[BaseException]) -> None:
        self.dispatcher = dispatcher
        #: Exceptions raised by handlers (captured before aiogram logs them).
        self.errors = errors
        self._errors_from = len(errors)
        self.session = RecordingSession()
        self.bot = Bot(token=_BOT_TOKEN, session=self.session)
        self._counter = 0

    @property
    def new_errors(self) -> list[BaseException]:
        """Handler exceptions raised since the harness was created."""
        return self.errors[self._errors_from :]

    async def reset(self) -> None:
        """Forget the recorded calls and drop the FSM state of the test user."""
        key = StorageKey(bot_id=self.bot.id, chat_id=TELEGRAM_ID, user_id=TELEGRAM_ID)
        await self.dispatcher.fsm.storage.set_state(key, None)
        await self.dispatcher.fsm.storage.set_data(key, {})
        self.session.calls.clear()
        del self.errors[self._errors_from :]
        self._errors_from = len(self.errors)

    async def close(self) -> None:
        """Release the bot session (the dispatcher stays for the process)."""
        await self.bot.session.close()

    async def message(self, text: str, *, user_id: int = TELEGRAM_ID) -> Any:
        """Deliver a text message from ``user_id`` (a private chat)."""
        self._counter += 1
        update = Update.model_validate(
            _message_payload(1000 + self._counter, user_id, text),
            context={"bot": self.bot},
        )
        return await self.dispatcher.feed_update(self.bot, update)

    async def callback(self, data: str, *, user_id: int = TELEGRAM_ID) -> Any:
        """Deliver an inline-button press from ``user_id``."""
        self._counter += 1
        update = Update.model_validate(
            _callback_payload(1000 + self._counter, user_id, data),
            context={"bot": self.bot},
        )
        return await self.dispatcher.feed_update(self.bot, update)

    def sent_texts(self) -> list[str]:
        """Texts of everything the bot sent since the last ``reset()``."""
        return [
            str(getattr(call, "text", ""))
            for call in self.session.calls
            if isinstance(call, SendMessage)
        ]

    def keyboards(self) -> list[list[list[Button]]]:
        """Inline keyboards of sent and edited messages, as rows of buttons."""
        return [
            _rows(call)
            for call in self.session.calls
            if isinstance(call, SendMessage | EditMessageText)
        ]

    def find_callback(self, prefix: str) -> str | None:
        """The first sent ``callback_data`` starting with ``prefix``."""
        for keyboard in self.keyboards():
            for row in keyboard:
                for _, callback_data in row:
                    if callback_data.startswith(prefix):
                        return callback_data
        return None

    def iter_handlers(self) -> Iterator[tuple[str, str, Any]]:
        """``(observer, handler name, handler)`` for every registered handler."""

        def walk(router: Router) -> Iterator[tuple[str, str, Any]]:
            for name in ("message", "callback_query"):
                for handler in getattr(router, name).handlers:
                    yield name, handler.callback.__name__, handler
            for sub_router in router.sub_routers:
                yield from walk(sub_router)

        yield from walk(self.dispatcher)

    async def injectable_names(self) -> dict[str, set[str]]:
        """Dependency names the dispatcher can inject, per observer.

        Measured, not hard-coded: a catch-all probe router is put in
        front of every other router and its outer middleware records
        what the workflow data contained right before a handler runs.
        """
        captured: dict[str, set[str]] = {"message": set(), "callback_query": set()}
        router = Router(name="e2e-probe")
        router.message.outer_middleware(_KeyRecorder(captured["message"]))
        router.callback_query.outer_middleware(_KeyRecorder(captured["callback_query"]))

        async def probe_handler(event: TelegramObject, state: FSMContext) -> None:
            return None

        router.message.register(probe_handler)
        router.callback_query.register(probe_handler)
        self.dispatcher.sub_routers.insert(0, router)
        try:
            await self.message("/__e2e_probe__")
            await self.callback("e2e-probe")
        finally:
            self.dispatcher.sub_routers.remove(router)
        await self.reset()
        return captured

    def unsatisfied_dependencies(
        self, provided: dict[str, set[str]]
    ) -> list[tuple[str, str, list[str]]]:
        """Handlers whose REQUIRED parameters nothing can inject.

        The first parameter is the event itself (passed positionally), so
        it counts as satisfied when it carries the observer's name.
        """
        problems: list[tuple[str, str, list[str]]] = []
        for observer, name, handler in self.iter_handlers():
            parameters = inspect.signature(handler.callback).parameters
            # aiogram wraps every filter in a FilterObject; the real rule
            # (a CallbackQueryFilter for ``SomethingCB.filter()``) is its
            # ``callback`` — that is what injects ``callback_data``.
            takes_callback_data = any(
                getattr(getattr(rule, "callback", rule), "callback_data", None)
                is not None
                for rule in handler.filters
            )
            names = list(parameters)
            # Parameter #1 is the event itself and is passed positionally.
            required = [
                parameter_name
                for parameter_name in names[1:]
                if parameters[parameter_name].default is inspect.Parameter.empty
                and parameters[parameter_name].kind
                in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
            ]
            missing = [
                parameter_name
                for parameter_name in required
                if parameter_name not in provided[observer]
                and not (parameter_name == "callback_data" and takes_callback_data)
            ]
            # A handler parameter named `data` is always wrong, required
            # or not: middleware keys arrive as named arguments, there is
            # no magic `data` argument (an optional one silently loses
            # the value — exactly how the TTS flag was lost).
            missing.extend(
                parameter_name
                for parameter_name in names[1:]
                if parameter_name == "data" and parameter_name not in missing
            )
            if missing:
                problems.append((observer, name, missing))
        return problems


def install_error_capture(dispatcher: Dispatcher, errors: list[BaseException]) -> None:
    """Record every handler exception instead of letting aiogram log it."""

    @dispatcher.error()
    async def _capture(event: Any, **kwargs: Any) -> None:
        errors.append(kwargs.get("exception") or event.exception)
