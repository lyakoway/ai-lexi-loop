"""AI Tutor Chat service (Stage 6.4.2): controlled multi-turn dialog.

Transaction boundaries are explicit and short — the claim is a single
atomic UPDATE, the LLM call runs outside any transaction, and the
(user, assistant) pair is saved in one final transaction guarded by the
fencing claim UUID. A stolen claim (its timeout elapsed and another
request took over) can neither save messages nor release the winner's
claim. The service owns no long-lived state: conversations and messages
live in PostgreSQL.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from app.core.config import Settings
from app.db.models import TutorConversation, TutorMessage
from app.db.session import SessionFactory, session_scope
from app.domain.srs import utc_now
from app.integrations.llm.client import StructuredLlmClient
from app.integrations.llm.exceptions import LlmError, LlmOutputFormatError
from app.integrations.llm.schemas import LlmMessage, LlmRequest
from app.repositories import AnalyticsRepository, ProfileRepository
from app.repositories.chat import (
    ChatIdempotencyKeyRepository,
    TutorConversationRepository,
    TutorMessageRepository,
)
from app.services.analytics import AnalyticsService, EventSource
from app.services.tutor.chat_context import build_chat_context
from app.services.tutor.chat_outputs import ChatReplyOut
from app.services.tutor.generation import normalize_expression
from app.services.tutor.prompts import CHAT_PROMPT_VERSION

logger = logging.getLogger(__name__)

MAX_CHAT_MESSAGE_CHARS = 1000
MAX_CHAT_MESSAGES_PER_CONVERSATION = 100

#: How many times a keyed request may take over the leader role after
#: the previous leader released its key (pre-LLM failure).
_MAX_KEY_ATTEMPTS = 3

#: Poll interval for a follower waiting on the leader's completion
#: (doubles up to the cap, so a large burst spares the pool).
_WAIT_POLL_SECONDS = 0.05
_WAIT_POLL_MAX_SECONDS = 0.25

ChatReason = Literal[
    "profile_not_found",
    "conversation_not_found",
    "conversation_closed",
    "busy",
    "rate_limited",
    "claim_lost",
    "message_too_long",
    "llm_disabled",
    "llm_error",
    "invalid_output",
    "idempotency_conflict",
    "idempotency_pending",
]


@dataclass(frozen=True)
class ChatExchange:
    """A completed chat exchange with its persisted messages."""

    conversation: TutorConversation
    user_message: TutorMessage
    assistant_message: TutorMessage | None
    reply: ChatReplyOut
    closed: bool
    replay: bool = False


@dataclass(frozen=True)
class ChatUnavailable:
    """Why the exchange could not happen (typed, no internals)."""

    reason: ChatReason


class ChatService:
    """Multi-turn AI tutor chat over TutorConversation/TutorMessage."""

    def __init__(
        self,
        session_factory: SessionFactory,
        llm_client: StructuredLlmClient | None,
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._llm_client = llm_client
        self._settings = settings

    async def start_chat(
        self,
        user_id: int,
        *,
        topic: str | None = None,
        situation: str | None = None,
        source: EventSource = "telegram",
    ) -> TutorConversation | ChatUnavailable:
        """Create or resume the user's active chat dialog."""
        async with session_scope(self._session_factory) as session:
            profile = await ProfileRepository(session).get_by_user_id(user_id)
            if profile is None:
                return ChatUnavailable(reason="profile_not_found")

            conversation_repo = TutorConversationRepository(session)
            existing = await conversation_repo.get_active_for_user(user_id)
            if existing is not None:
                return existing

            conversation = await conversation_repo.create(
                user_id=user_id,
                language=profile.target_language,
                native_language=profile.native_language,
                level=profile.level,
                topic=topic,
                situation=situation,
            )
            await AnalyticsService(AnalyticsRepository(session)).track(
                user_id,
                "tutor_chat_started",
                source,
                {"topic": topic or ""},
            )
            logger.info(
                "chat started user_id=%s conversation=%s",
                user_id,
                conversation.id,
            )
            return conversation

    async def send_message(
        self,
        user_id: int,
        conversation_id: int,
        text: str,
        *,
        client_request_id: str | None = None,
        source: EventSource = "telegram",
    ) -> ChatExchange | ChatUnavailable:
        """Handle one user message; returns the exchange or a typed reason.

        With an ``Idempotency-Key``, concurrent duplicates of one send
        are deduplicated: exactly one becomes the leader (one LLM call),
        the rest wait for the saved answer and replay it.
        """
        if len(text) > MAX_CHAT_MESSAGE_CHARS:
            return ChatUnavailable(reason="message_too_long")

        if not client_request_id:
            return await self._send_leader(
                user_id=user_id,
                conversation_id=conversation_id,
                text=text,
                client_request_id=None,
                source=source,
                key_id=None,
            )

        # Pair replay first: answers saved before the key ledger existed
        # (or by a completed leader) replay here without any claim.
        async with session_scope(self._session_factory) as session:
            message_repo = TutorMessageRepository(session)
            existing = await message_repo.get_user_message_by_client_request_id(
                user_id=user_id,
                conversation_id=conversation_id,
                client_request_id=client_request_id,
            )
            if existing is not None:
                return await self._resolve_idempotent(
                    session=session,
                    message_repo=message_repo,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    existing=existing,
                    text=text,
                )

        deadline = utc_now() + timedelta(
            seconds=self._settings.chat_claim_timeout_seconds
        )
        for _ in range(_MAX_KEY_ATTEMPTS):
            # Leader election: ON CONFLICT DO NOTHING decides who runs
            # the LLM call; everyone else waits and replays.
            async with session_scope(self._session_factory) as session:
                key_repo = ChatIdempotencyKeyRepository(session)
                registered = await key_repo.try_register(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    client_request_id=client_request_id,
                    request_text=text,
                )
                if registered is None:
                    record = await key_repo.get(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        client_request_id=client_request_id,
                    )
                else:
                    record = None
            if registered is not None:
                return await self._send_leader(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    text=text,
                    client_request_id=client_request_id,
                    source=source,
                    key_id=registered.id,
                )
            if record is None:
                # The previous leader released the key (pre-LLM
                # failure): take over as the new leader.
                continue
            if record.request_text != text:
                return ChatUnavailable(reason="idempotency_conflict")
            if record.status == "completed":
                return await self._replay_by_record(user_id, conversation_id, record)

            # Pending: bounded wait for the leader's completion, with
            # a mild backoff so a large burst does not hammer the pool.
            poll_seconds = _WAIT_POLL_SECONDS
            while utc_now() < deadline:
                await asyncio.sleep(poll_seconds)
                poll_seconds = min(poll_seconds * 2, _WAIT_POLL_MAX_SECONDS)
                async with session_scope(self._session_factory) as session:
                    record = await ChatIdempotencyKeyRepository(session).get(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        client_request_id=client_request_id,
                    )
                if record is None:
                    break  # released → retry as the new leader
                if record.status == "completed":
                    return await self._replay_by_record(
                        user_id, conversation_id, record
                    )
            if record is not None and record.status == "pending":
                return ChatUnavailable(reason="idempotency_pending")

        return ChatUnavailable(reason="idempotency_pending")

    async def _replay_by_record(
        self,
        user_id: int,
        conversation_id: int,
        record: Any,
    ) -> ChatExchange | ChatUnavailable:
        """Rebuild the saved exchange from a completed key record."""
        async with session_scope(self._session_factory) as session:
            message_repo = TutorMessageRepository(session)
            assistant = await message_repo.get_message_for_user(
                user_id=user_id, message_id=record.reply_message_id
            )
            if assistant is None or assistant.in_reply_to_message_id is None:
                return ChatUnavailable(reason="conversation_not_found")
            user_message = await message_repo.get_message_for_user(
                user_id=user_id, message_id=assistant.in_reply_to_message_id
            )
            conversation = await TutorConversationRepository(session).get_for_user(
                user_id=user_id, conversation_id=conversation_id
            )
        if assistant is None or user_message is None or conversation is None:
            return ChatUnavailable(reason="conversation_not_found")
        logger.info("chat replay user_id=%s conversation=%s", user_id, conversation_id)
        return ChatExchange(
            conversation=conversation,
            user_message=user_message,
            assistant_message=assistant,
            reply=ChatReplyOut(reply=assistant.text),
            closed=conversation.status == "closed",
            replay=True,
        )

    async def _send_leader(
        self,
        *,
        user_id: int,
        conversation_id: int,
        text: str,
        client_request_id: str | None,
        source: EventSource,
        key_id: int | None,
    ) -> ChatExchange | ChatUnavailable:
        """The claim → LLM → finalize flow; the key holder only.

        ``key_id`` is released (deleted) on every pre-LLM failure and on
        claim loss, so concurrent duplicates retry instead of replaying
        a failure; on success it is marked completed for replays.
        """

        async def release_key() -> None:
            if key_id is None:
                return
            try:
                async with session_scope(self._session_factory) as session:
                    await ChatIdempotencyKeyRepository(session).delete(key_id=key_id)
            except Exception:
                logger.warning("chat key release failed key_id=%s", key_id)

        # Claim: atomic, with rate limiting and a fencing UUID.
        claim_id = uuid.uuid4()
        async with session_scope(self._session_factory) as session:
            claim = await TutorConversationRepository(session).try_claim(
                user_id=user_id,
                conversation_id=conversation_id,
                claim_id=claim_id,
                min_interval_seconds=(self._settings.llm_chat_min_interval_seconds),
                claim_timeout_seconds=(self._settings.chat_claim_timeout_seconds),
                now=utc_now(),
            )
        if claim != "claimed":
            await release_key()
            await self._track_best_effort(
                user_id,
                "tutor_chat_message" if claim in ("busy", "rate_limited") else claim,
                source,
                {"success": False, "error": claim},
            )
            if claim == "busy":
                await self._track_best_effort(user_id, "tutor_chat_busy", source, {})
            if claim == "closed":
                return ChatUnavailable(reason="conversation_closed")
            if claim == "not_found":
                return ChatUnavailable(reason="conversation_not_found")
            claim_reason: ChatReason = "busy" if claim == "busy" else "rate_limited"
            return ChatUnavailable(reason=claim_reason)

        # Load the minimal context (owned conversation only).
        async with session_scope(self._session_factory) as session:
            conversation = await TutorConversationRepository(session).get_for_user(
                user_id=user_id, conversation_id=conversation_id
            )
            if conversation is None:
                await self._release(user_id, conversation_id, claim_id)
                await release_key()
                return ChatUnavailable(reason="conversation_not_found")
            if conversation.status != "active":
                await self._release(user_id, conversation_id, claim_id)
                await release_key()
                return ChatUnavailable(reason="conversation_closed")
            history = await TutorMessageRepository(session).list_for_conversation(
                user_id=user_id, conversation_id=conversation_id
            )
            history_entries = [(message.role, message.text) for message in history]
            context_native = conversation.native_language
            context_target = conversation.language
            context_level = conversation.level
            context_topic: str | None = conversation.topic
            context_situation: str | None = conversation.situation

        if self._llm_client is None:
            await self._release(user_id, conversation_id, claim_id)
            await release_key()
            await self._track_best_effort(
                user_id,
                "tutor_chat_message",
                source,
                {"success": False, "error": "llm_disabled"},
            )
            return ChatUnavailable(reason="llm_disabled")

        system_prompt, user_prompt = build_chat_context(
            history=history_entries,
            new_user_message=text,
            native_language=context_native,
            target_language=context_target,
            level=context_level,
            topic=context_topic,
            situation=context_situation,
        )
        request = LlmRequest(
            messages=[
                LlmMessage(role="system", content=system_prompt),
                LlmMessage(role="user", content=user_prompt),
            ],
            prompt_version=CHAT_PROMPT_VERSION,
            subject_user_id=user_id,
        )

        try:
            reply = await self._llm_client.complete_structured(request, ChatReplyOut)
        except LlmOutputFormatError:
            logger.warning(
                "chat output invalid user_id=%s conversation=%s",
                user_id,
                conversation_id,
            )
            await self._release(user_id, conversation_id, claim_id)
            await release_key()
            await self._track_best_effort(
                user_id,
                "tutor_chat_message",
                source,
                {"success": False, "error": "invalid_output"},
            )
            return ChatUnavailable(reason="invalid_output")
        except LlmError as error:
            logger.warning(
                "chat llm error user_id=%s conversation=%s error_type=%s",
                user_id,
                conversation_id,
                type(error).__name__,
            )
            await self._release(user_id, conversation_id, claim_id)
            await release_key()
            await self._track_best_effort(
                user_id,
                "tutor_chat_message",
                source,
                {"success": False, "error": "llm_error"},
            )
            return ChatUnavailable(reason="llm_error")

        # A "correction" that merely repeats the user's message corrects
        # nothing and reads as noise: drop it with its note (Stage 6.7.1
        # service cleanup — not a guard, no counters).
        if reply.correction and normalize_expression(
            reply.correction
        ) == normalize_expression(text):
            logger.info(
                "chat noop correction dropped user_id=%s conversation=%s",
                user_id,
                conversation_id,
            )
            reply = reply.model_copy(update={"correction": "", "correction_note": ""})

        # Final transaction: pair + counter + auto-close + claim release,
        # guarded by fencing (None → claim stolen: keep the winner's data).
        async with session_scope(self._session_factory) as session:
            user_message = await TutorMessageRepository(session).finalize_exchange(
                user_id=user_id,
                conversation_id=conversation_id,
                claim_id=claim_id,
                user_text=text,
                assistant_text=reply.reply,
                client_request_id=client_request_id,
                prompt_version=CHAT_PROMPT_VERSION,
                max_messages=MAX_CHAT_MESSAGES_PER_CONVERSATION,
            )
            if user_message is None:
                logger.warning(
                    "chat claim lost user_id=%s conversation=%s",
                    user_id,
                    conversation_id,
                )
                # The savepoint rollback already discarded the pair.

        if user_message is None:
            # The claim was stolen: release the key so pollers retry as
            # fresh leaders instead of waiting forever.
            await release_key()
            await self._track_best_effort(user_id, "tutor_chat_claim_lost", source, {})
            await self._track_best_effort(
                user_id,
                "tutor_chat_message",
                source,
                {"success": False, "error": "claim_lost"},
            )
            return ChatUnavailable(reason="claim_lost")

        # Success telemetry is best-effort too: an analytics failure must
        # never turn a saved exchange into an error for the user.
        await self._track_best_effort(
            user_id,
            "tutor_chat_message",
            source,
            {
                "success": True,
                "message_chars_bucket": min(len(text), 1000),
                "replay": False,
            },
        )

        # Fetch the persisted assistant message via the pair link.
        async with session_scope(self._session_factory) as session:
            assistant_message = await TutorMessageRepository(
                session
            ).get_assistant_reply(
                user_id=user_id, in_reply_to_message_id=user_message.id
            )
        if assistant_message is None:
            logger.error(
                "chat assistant message missing after finalize user_id=%s",
                user_id,
            )
            return ChatUnavailable(reason="conversation_not_found")

        # The saved reply becomes replayable for concurrent duplicates:
        # the record points at the assistant message.
        if key_id is not None:
            try:
                async with session_scope(self._session_factory) as session:
                    await ChatIdempotencyKeyRepository(session).mark_completed(
                        key_id=key_id, reply_message_id=assistant_message.id
                    )
            except Exception:
                logger.warning(
                    "chat key completion failed key_id=%s (pair replay still works)",
                    key_id,
                )

        conversation_now = await self._get_conversation(user_id, conversation_id)
        if conversation_now is None:
            logger.error(
                "chat conversation disappeared after finalize user_id=%s",
                user_id,
            )
            return ChatUnavailable(reason="conversation_not_found")

        logger.info(
            "chat exchange ok user_id=%s conversation=%s", user_id, conversation_id
        )
        return ChatExchange(
            conversation=conversation_now,
            user_message=user_message,
            assistant_message=assistant_message,
            reply=reply,
            closed=conversation_now.status == "closed",
        )

    async def _resolve_idempotent(
        self,
        *,
        session: Any,
        message_repo: Any,
        user_id: int,
        conversation_id: int,
        existing: TutorMessage,
        text: str,
    ) -> ChatExchange | ChatUnavailable:
        """Resolve a repeated Idempotency-Key (before any claim)."""
        if existing.text != text:
            return ChatUnavailable(reason="idempotency_conflict")
        reply_message = await message_repo.get_assistant_reply(
            user_id=user_id, in_reply_to_message_id=existing.id
        )
        if reply_message is None:
            return ChatUnavailable(reason="idempotency_pending")
        conversation = await TutorConversationRepository(session).get_for_user(
            user_id=user_id, conversation_id=conversation_id
        )
        if conversation is None:
            return ChatUnavailable(reason="conversation_not_found")
        logger.info("chat replay user_id=%s conversation=%s", user_id, conversation_id)
        return ChatExchange(
            conversation=conversation,
            user_message=existing,
            assistant_message=reply_message,
            reply=ChatReplyOut(reply=reply_message.text),
            closed=conversation.status == "closed",
            replay=True,
        )

    async def get_chat(
        self, user_id: int, conversation_id: int
    ) -> TutorConversation | None:
        """The user's conversation by id; None for foreign/missing ids."""
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).get_for_user(
                user_id=user_id, conversation_id=conversation_id
            )

    async def get_active_chat(self, user_id: int) -> TutorConversation | None:
        """The user's active chat dialog; None if there is none."""
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).get_active_for_user(
                user_id
            )

    async def close_chat(self, user_id: int, conversation_id: int) -> bool:
        """Close the user's active dialog; False for foreign/missing."""
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).close(
                user_id=user_id, conversation_id=conversation_id
            )

    async def delete_chat(self, user_id: int, conversation_id: int) -> bool:
        """Delete the user's dialog with its messages."""
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).delete(
                user_id=user_id, conversation_id=conversation_id
            )

    async def list_chats(
        self, user_id: int, *, limit: int = 50
    ) -> list[TutorConversation]:
        """The user's dialogs, newest first, at most ``limit``."""
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).list_for_user(
                user_id, limit=limit
            )

    async def get_history(
        self,
        user_id: int,
        conversation_id: int,
        *,
        limit: int | None = None,
    ) -> list[TutorMessage]:
        """Messages of the user's dialog, chronological.

        ``limit`` keeps only the last N messages (still chronological).
        """
        async with session_scope(self._session_factory) as session:
            return await TutorMessageRepository(session).list_for_conversation(
                user_id=user_id,
                conversation_id=conversation_id,
                limit=limit,
            )

    async def _release(
        self, user_id: int, conversation_id: int, claim_id: uuid.UUID
    ) -> None:
        """Release the claim after an LLM failure (fencing-aware)."""
        async with session_scope(self._session_factory) as session:
            released = await TutorConversationRepository(session).release_claim(
                user_id=user_id,
                conversation_id=conversation_id,
                claim_id=claim_id,
            )
            if not released:
                logger.warning(
                    "chat release skipped (claim stolen) user_id=%s", user_id
                )

    async def _track_best_effort(
        self,
        user_id: int,
        event_name: str,
        source: EventSource,
        properties: dict[str, str | int | float | bool | None],
    ) -> None:
        """Record an analytics event in its own short session.

        Best-effort: a database failure here is logged and never changes
        the operation result shown to the user.
        """
        try:
            async with session_scope(self._session_factory) as session:
                await AnalyticsService(AnalyticsRepository(session)).track(
                    user_id, event_name, source, properties
                )
        except Exception:
            logger.warning(
                "chat analytics write failed user_id=%s event=%s",
                user_id,
                event_name,
            )

    async def _get_conversation(
        self, user_id: int, conversation_id: int
    ) -> TutorConversation | None:
        async with session_scope(self._session_factory) as session:
            return await TutorConversationRepository(session).get_for_user(
                user_id=user_id, conversation_id=conversation_id
            )
