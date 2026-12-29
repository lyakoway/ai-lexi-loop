"""Public HTTP API v1 for non-Telegram clients.

Every endpoint requires a personal bearer token and operates only on
the authenticated user's data; ownership is enforced inside services by
user_id-scoped queries. Business logic is shared with Telegram handlers
one-to-one — no duplication. The web client (Stage 9.1) is one of these
clients: it adds what a browser session needs (profile setup, lesson
completion, logout) and changes nothing that earlier clients rely on.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from app.api.deps import (
    BearerCredentials,
    ChatDep,
    CurrentUserId,
    GenerationDep,
    IdempotencyKeyDep,
    LessonDep,
    ProfileDep,
    ReviewDep,
    SessionDep,
    StatsDep,
    TutorDep,
    UserDep,
)
from app.bot import texts as bot_texts
from app.db.models import Expression, Profile, TutorConversation, TutorMessage
from app.domain.languages import get_language_profile, supported_target_languages
from app.domain.profile import POPULAR_TIMEZONES, Accent, LearningGoal, Level, Topic
from app.repositories import ApiTokenRepository
from app.schemas.api import (
    AcceptIn,
    AcceptOut,
    AccountOut,
    ChatConversationOut,
    ChatHistoryOut,
    ChatMessageIn,
    ChatMessageOut,
    ChatSendOut,
    ChatStartIn,
    DueReviewsOut,
    GeneratedDraftOut,
    GeneratedOut,
    GenerateIn,
    LessonCardOut,
    LessonFinishIn,
    LessonFinishOut,
    LessonOut,
    ProfileOptionOut,
    ProfileOptionsOut,
    ProfileOut,
    ReviewAnswerIn,
    ReviewAnswerOut,
    ReviewCompleteIn,
    StatsOverviewOut,
    StatsProgressOut,
)
from app.schemas.profile import ProfileCreate, ProfileUpdate
from app.services import (
    ApiTokenService,
    ProfileNotConfiguredError,
)
from app.services.lessons import LessonPlan
from app.services.reviews import ReviewUnavailable
from app.services.tutor import (
    ChatUnavailable,
    GenerationUnavailable,
    TutorExplanation,
)
from app.services.tutor.outputs import ExplanationOut

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["api-v1"])

#: Id of one built lesson: ``uuid4().hex[:12]`` in :mod:`app.services.lessons`.
LessonRef = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{12}$")]

#: Native languages the product serves today: the catalogue's
#: translations and the interface are Russian.
_NATIVE_LANGUAGES: tuple[str, ...] = ("ru",)

#: The web client has no placement test: an unknown level means lessons
#: start from the service default (A2), and the option says so.
_UNKNOWN_LEVEL_LABEL = "Не знаю — начать с A2"


def _card_out(expression: Expression) -> LessonCardOut:
    """The API view of one card, with its display rules.

    Which transcription lines a card shows is a property of the target
    language (``LanguageProfile``, config), decided here once so that no
    client carries language-specific rules.
    """
    language = get_language_profile(expression.language)
    return LessonCardOut(
        expression_id=expression.id,
        text=expression.text,
        translation=expression.translation,
        ipa=expression.ipa,
        phonetic_hint_ru=expression.phonetic_hint_ru,
        example=expression.example,
        example_translation=expression.example_translation,
        level=expression.level,
        topic=expression.topic,
        language=expression.language,
        show_ipa=language.show_ipa,
        show_phonetic_hint=(
            language.show_phonetic_hint and bool(expression.phonetic_hint_ru)
        ),
    )


async def _require_profile(user_id: int, profiles: ProfileDep) -> Profile:
    profile = await profiles.get_profile(user_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found"
        )
    return profile


@router.get("/profile", response_model=ProfileOut)
async def get_profile(user_id: CurrentUserId, profiles: ProfileDep) -> Profile:
    """Return the user's profile."""
    return await _require_profile(user_id, profiles)


@router.patch("/profile", response_model=ProfileOut)
async def patch_profile(
    user_id: CurrentUserId,
    profiles: ProfileDep,
    update: ProfileUpdate,
) -> Profile:
    """Change individual profile settings."""
    await _require_profile(user_id, profiles)
    try:
        return await profiles.update_profile(user_id, update, source="web")
    except ProfileNotConfiguredError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found"
        ) from None


@router.put("/profile", response_model=ProfileOut)
async def put_profile(
    user_id: CurrentUserId, profiles: ProfileDep, data: ProfileCreate
) -> Profile:
    """Create the profile, or replace it as a whole (first setup, re-run).

    Replacement keeps the same profile row, so learning progress is never
    touched — the same guarantee as in the bot. Single-setting edits are
    ``PATCH``.
    """
    return await profiles.save_profile(user_id, data, source="web")


def _profile_options() -> ProfileOptionsOut:
    """The values the profile form offers, with labels.

    Languages come from the language registry and the rest from the
    domain vocabularies: a new language or topic appears here without a
    change. Labels are the product's single wording, shared with the
    Telegram bot.
    """

    def option(value: str, label: str) -> ProfileOptionOut:
        return ProfileOptionOut(value=value, label=label)

    levels = [
        option(level.value, bot_texts.LEVEL_VIEW_LABELS[level.value])
        for level in Level
        if level is not Level.UNKNOWN
    ]
    levels.append(option(Level.UNKNOWN.value, _UNKNOWN_LEVEL_LABEL))
    return ProfileOptionsOut(
        languages=[
            option(
                language.code,
                bot_texts.LANGUAGE_LABELS.get(language.code, language.label),
            )
            for language in supported_target_languages()
        ],
        native_languages=[
            option(code, bot_texts.LANGUAGE_LABELS[code]) for code in _NATIVE_LANGUAGES
        ],
        levels=levels,
        goals=[
            option(goal.value, bot_texts.GOAL_LABELS[goal.value])
            for goal in LearningGoal
        ],
        topics=[
            option(topic.value, bot_texts.TOPIC_LABELS[topic.value]) for topic in Topic
        ],
        accents=[
            option(accent.value, bot_texts.ACCENT_LABELS[accent.value])
            for accent in Accent
        ],
        timezones=[option(zone, zone) for zone in POPULAR_TIMEZONES],
        field_labels=dict(bot_texts.FIELD_LABELS),
    )


@router.get("/profile/options", response_model=ProfileOptionsOut)
async def get_profile_options(user_id: CurrentUserId) -> ProfileOptionsOut:
    """Values and labels for the profile form (languages, levels, …)."""
    return _profile_options()


@router.post("/lessons", response_model=LessonOut, status_code=status.HTTP_201_CREATED)
async def create_lesson(
    user_id: CurrentUserId, profiles: ProfileDep, lessons: LessonDep
) -> LessonOut:
    """Build a new lesson from the user's profile.

    Returns cards, or the same shape with ``unavailable_reason`` set when
    nothing new matches the profile (topics, level or exhausted
    dictionary).
    """
    profile = await _require_profile(user_id, profiles)
    plan = await lessons.build_lesson(user_id, profile, source="web")
    if isinstance(plan, LessonPlan):
        return LessonOut(
            lesson_ref=plan.lesson_ref,
            used_default_level=plan.used_default_level,
            expressions=[_card_out(expression) for expression in plan.expressions],
        )
    return LessonOut(unavailable_reason=plan.reason)


@router.post("/lessons/{lesson_ref}/finish", response_model=LessonFinishOut)
async def finish_lesson(
    user_id: CurrentUserId,
    lesson_ref: LessonRef,
    finish: LessonFinishIn,
    lessons: LessonDep,
) -> LessonFinishOut:
    """Complete the lesson: the cards the learner went through.

    ``expression_ids`` are the cards actually viewed (a prefix of the
    lesson), exactly what the Telegram flow sends on «Завершить урок».
    Cards that are not the caller's are ignored by the user-scoped
    update, and a repeated call for a finished lesson changes nothing.
    """
    completed = await lessons.finish_lesson(
        user_id,
        finish.expression_ids,
        source="web",
        lesson_ref=lesson_ref,
        expressions_total=finish.expressions_total,
        duration_seconds=finish.duration_seconds,
    )
    return LessonFinishOut(completed=completed)


@router.get("/reviews/due", response_model=DueReviewsOut)
async def due_reviews(user_id: CurrentUserId, reviews: ReviewDep) -> DueReviewsOut:
    """Cards whose review is due, oldest first (bounded by the batch size)."""
    plan = await reviews.build_review(user_id, source="web")
    if isinstance(plan, ReviewUnavailable):
        return DueReviewsOut(cards=[])
    return DueReviewsOut(
        cards=[_card_out(expression) for expression in plan.expressions]
    )


@router.post("/reviews/{expression_id}/answer", response_model=ReviewAnswerOut)
async def answer_review(
    user_id: CurrentUserId,
    expression_id: int,
    answer: ReviewAnswerIn,
    reviews: ReviewDep,
) -> ReviewAnswerOut:
    """Apply one spaced-repetition answer.

    Each call is one answer: clients send it exactly once per card, the
    same way Telegram answers once per button press.
    """
    update = await reviews.apply_answer(
        user_id, expression_id, remembered=answer.remembered, source="web"
    )
    if update is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Expression is not in your progress",
        )
    return ReviewAnswerOut(
        expression_id=expression_id,
        review_count=update.review_count,
        interval_days=update.interval_days,
        ease_factor=update.ease_factor,
        next_review_at=update.next_review_at,
    )


@router.post("/reviews/complete", status_code=status.HTTP_204_NO_CONTENT)
async def complete_review(
    user_id: CurrentUserId,
    counts: ReviewCompleteIn,
    reviews: ReviewDep,
) -> Response:
    """Record the summary of a finished review session.

    Each answer is already stored by its own call; this writes the same
    ``review_completed`` event the Telegram flow records at the end of
    a session.
    """
    await reviews.complete_session(
        user_id,
        remembered=counts.remembered,
        forgot=counts.forgot,
        source="web",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/stats/overview", response_model=StatsOverviewOut)
async def stats_overview(user_id: CurrentUserId, stats: StatsDep) -> StatsOverviewOut:
    """Headline learning statistics of the authenticated user."""
    overview = await stats.get_overview(user_id)
    return StatsOverviewOut(
        expressions_shown=overview.expressions_shown,
        expressions_completed=overview.expressions_completed,
        lessons_completed=overview.lessons_completed,
        reviews_total=overview.reviews_total,
        remember_ratio=overview.remember_ratio,
        due_count=overview.due_count,
        streak_days=overview.streak_days,
    )


@router.get("/stats/progress", response_model=StatsProgressOut)
async def stats_progress(user_id: CurrentUserId, stats: StatsDep) -> StatsProgressOut:
    """Daily activity for the last 30 days."""
    progress = await stats.get_progress(user_id)
    return StatsProgressOut(
        days=[
            {
                "day": day.day,
                "expressions_shown": day.expressions_shown,
                "reviews": day.reviews,
            }
            for day in progress
        ]
    )


@router.post(
    "/expressions/{expression_id}/explain",
    response_model=ExplanationOut,
)
async def explain_expression(
    user_id: CurrentUserId,
    expression_id: int,
    tutor: TutorDep,
) -> ExplanationOut | JSONResponse:
    """AI explanation of one served expression, tuned to the profile.

    Error paths return a JSONResponse directly so the tracked
    tutor_explained event survives the request transaction.
    """
    result = await tutor.explain_expression(user_id, expression_id, source="web")
    if isinstance(result, TutorExplanation):
        return result.explanation
    # Error paths return responses instead of raising: the tracked
    # tutor_explained event shares the request transaction and would be
    # rolled back by a raised HTTPException.
    if result.reason in ("expression_not_found", "profile_not_found"):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Expression not found"},
        )
    # llm_disabled / llm_error / invalid_output / input_too_large
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "AI features are unavailable right now"},
    )


@router.post("/tutor/expressions/generate", response_model=GeneratedOut)
async def generate_expressions(
    user_id: CurrentUserId,
    request: GenerateIn,
    generation: GenerationDep,
) -> GeneratedOut | JSONResponse:
    """Generate personal expression drafts for the user.

    Drafts are private until accepted; identical candidates (in the
    catalogue or among the user's drafts) are filtered out
    deterministically.
    """
    result = await generation.generate_drafts(
        user_id,
        topic=request.topic,
        count=request.count,
        situation=request.situation,
        source="web",
    )
    if isinstance(result, GenerationUnavailable):
        if result.reason in ("profile_not_found",):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": "Profile not found"},
            )
        # input_too_large / llm_disabled / llm_error / invalid_output
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": "AI features are unavailable right now",
                "reason": result.reason,
            },
        )
    return GeneratedOut(
        drafts=[
            GeneratedDraftOut(
                draft_id=draft.id,
                text=draft.text,
                translation=draft.translation,
                ipa=draft.ipa,
                phonetic_hint_ru=draft.phonetic_hint_ru,
                example=draft.example,
                example_translation=draft.example_translation,
                level=draft.level,
                topic=draft.topic,
            )
            for draft in result.drafts
        ],
        duplicates_skipped=result.duplicates_skipped,
    )


@router.post("/tutor/expressions/accept", response_model=AcceptOut)
async def accept_expressions(
    user_id: CurrentUserId,
    request: AcceptIn,
    generation: GenerationDep,
) -> AcceptOut:
    """Accept the user's drafts: catalogue cards + SRS scheduling.

    Only the caller's own drafts in ``draft`` status are processed;
    unknown or already-processed ids are reported in ``skipped``.
    """
    result = await generation.accept_drafts(user_id, request.draft_ids, source="web")
    return AcceptOut(
        accepted_expression_ids=[card.id for card in result.accepted],
        skipped_draft_ids=result.skipped_ids,
    )


# ---------------------------------------------------------------------------
# AI Tutor Chat (Stage 6.4.3)
# ---------------------------------------------------------------------------


def _chat_conversation_out(conversation: TutorConversation) -> ChatConversationOut:
    return ChatConversationOut(
        id=conversation.id,
        language=conversation.language,
        native_language=conversation.native_language,
        level=conversation.level,
        topic=conversation.topic,
        situation=conversation.situation,
        status=conversation.status,
        message_count=conversation.message_count,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        closed_at=conversation.closed_at,
    )


def _chat_message_out(message: TutorMessage) -> ChatMessageOut:
    return ChatMessageOut(
        id=message.id,
        conversation_id=message.conversation_id,
        role=message.role,
        text=message.text,
        client_request_id=message.client_request_id,
        in_reply_to_message_id=message.in_reply_to_message_id,
        created_at=message.created_at,
    )


def _chat_error(reason: str) -> JSONResponse:
    """Map a ChatService reason to an HTTP response (typed, no internals)."""
    status_code = _CHAT_REASON_STATUS.get(reason, 503)
    return JSONResponse(
        status_code=status_code,
        content={"detail": reason},
    )


_CHAT_REASON_STATUS: dict[str, int] = {
    "profile_not_found": 404,
    "conversation_not_found": 404,
    "conversation_closed": 409,
    "busy": 409,
    "rate_limited": 429,
    "claim_lost": 409,
    "message_too_long": 422,
    "idempotency_conflict": 409,
    "idempotency_pending": 409,
    "llm_disabled": 503,
    "llm_error": 503,
    "invalid_output": 503,
}


@router.post("/tutor/chat", response_model=ChatConversationOut)
async def start_tutor_chat(
    user_id: CurrentUserId,
    chats: ChatDep,
    start: ChatStartIn | None = None,
) -> ChatConversationOut | JSONResponse:
    """Create or resume the caller's active tutor chat dialog.

    Languages and CEFR level come from the authenticated user's profile.
    Never creates a second active dialog.
    """
    payload = start or ChatStartIn()
    conversation = await chats.start_chat(
        user_id,
        topic=payload.topic,
        situation=payload.situation,
        source="web",
    )
    if isinstance(conversation, ChatUnavailable):
        # profile_not_found
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Profile not found"},
        )
    # Create-or-get semantics: 200 for both a new and a resumed dialog.
    return _chat_conversation_out(conversation)


@router.get("/tutor/chat", response_model=list[ChatConversationOut])
async def list_tutor_chats(
    user_id: CurrentUserId,
    chats: ChatDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ChatConversationOut]:
    """The caller's tutor chat dialogs, newest first, at most ``limit``."""
    conversations = await chats.list_chats(user_id, limit=limit)
    return [_chat_conversation_out(conversation) for conversation in conversations]


@router.get("/tutor/chat/active", response_model=ChatConversationOut)
async def get_active_tutor_chat(
    user_id: CurrentUserId, chats: ChatDep
) -> ChatConversationOut:
    """The caller's active tutor chat dialog, or 404."""
    conversation = await chats.get_active_chat(user_id)
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active tutor chat dialog",
        )
    return _chat_conversation_out(conversation)


@router.get(
    "/tutor/chat/{conversation_id}/messages",
    response_model=ChatHistoryOut,
)
async def get_tutor_chat_history(
    user_id: CurrentUserId,
    conversation_id: int,
    chats: ChatDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> ChatHistoryOut:
    """Messages of the caller's dialog, chronological, at most ``limit``.

    A dialog holds at most 100 messages (auto-closed at the limit), so
    the default returns everything, as before; foreign/missing → 404.
    """
    conversation = await chats.get_chat(user_id, conversation_id)
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tutor chat dialog not found",
        )
    messages = await chats.get_history(user_id, conversation_id, limit=limit)
    return ChatHistoryOut(
        conversation_id=conversation_id,
        messages=[_chat_message_out(message) for message in messages],
    )


@router.post(
    "/tutor/chat/{conversation_id}/messages",
    response_model=ChatSendOut,
)
async def send_tutor_chat_message(
    user_id: CurrentUserId,
    conversation_id: int,
    message: ChatMessageIn,
    chats: ChatDep,
    idempotency_key: IdempotencyKeyDep,
    response: Response,
) -> ChatSendOut | JSONResponse:
    """Send one message to the caller's active dialog.

    Requires an ``Idempotency-Key`` header; a replay returns the saved
    reply without a new LLM call and sets ``Idempotent-Replay: true``.
    """
    result = await chats.send_message(
        user_id,
        conversation_id,
        message.text,
        client_request_id=idempotency_key,
        source="web",
    )
    if isinstance(result, ChatUnavailable):
        return _chat_error(result.reason)

    user_out = _chat_message_out(result.user_message)
    assistant_out = (
        _chat_message_out(result.assistant_message)
        if result.assistant_message is not None
        else None
    )
    if result.replay:
        response.headers["Idempotent-Replay"] = "true"
    return ChatSendOut(
        user_message=user_out,
        assistant_message=assistant_out,
        reply=result.reply,
        conversation_status="closed" if result.closed else "active",
    )


@router.post(
    "/tutor/chat/{conversation_id}/close",
    response_model=None,
)
async def close_tutor_chat(
    user_id: CurrentUserId,
    conversation_id: int,
    chats: ChatDep,
) -> dict[str, str] | JSONResponse:
    """Close the caller's active dialog; foreign/missing → 404, already
    closed → 409."""
    conversation = await chats.get_chat(user_id, conversation_id)
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tutor chat dialog not found",
        )
    if conversation.status != "active":
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "Dialog is already closed"},
        )
    await chats.close_chat(user_id, conversation_id)
    return {"status": "closed"}


@router.delete("/tutor/chat/{conversation_id}")
async def delete_tutor_chat(
    user_id: CurrentUserId,
    conversation_id: int,
    chats: ChatDep,
) -> dict[str, str]:
    """Delete the caller's dialog with its messages; foreign/missing → 404."""
    deleted = await chats.delete_chat(user_id, conversation_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tutor chat dialog not found",
        )
    return {"status": "deleted"}


# ---------------------------------------------------------------------------
# Account (Stage 9.1)
# ---------------------------------------------------------------------------


@router.get("/account", response_model=AccountOut)
async def get_account(user_id: CurrentUserId, users: UserDep) -> AccountOut:
    """Ways of signing in that are linked to the caller's account.

    Provider names only: external ids stay out of the API.
    """
    return AccountOut(identities=await users.get_identity_providers(user_id))


@router.delete("/account/tokens/current", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_current_token(
    user_id: CurrentUserId,
    credentials: BearerCredentials,
    session: SessionDep,
) -> Response:
    """Revoke the token this request was authenticated with (logout).

    The token stops working before the response is sent; the caller's
    other tokens are not affected.
    """
    await ApiTokenService(ApiTokenRepository(session)).revoke(credentials.credentials)
    logger.info("revoked api token for user_id=%s", user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
