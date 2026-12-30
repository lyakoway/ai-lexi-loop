"""Data access layer. Repositories own SQL; services own business rules."""

from app.repositories.analytics import AnalyticsRepository
from app.repositories.api_tokens import ApiTokenRepository
from app.repositories.chat import (
    TutorConversationRepository,
    TutorMessageRepository,
)
from app.repositories.errors import StorageError, wrap_storage_errors
from app.repositories.expressions import ExpressionRepository
from app.repositories.generated import UserGeneratedExpressionRepository
from app.repositories.llm_usage import LlmUsageRepository, LlmUsageSnapshot
from app.repositories.profiles import ProfileRepository
from app.repositories.progress import ExpressionProgressRepository
from app.repositories.quiz_evaluations import QuizEvaluationRepository
from app.repositories.tts_audio import TtsAudioRepository
from app.repositories.tutor_explanations import TutorExplanationRepository
from app.repositories.users import UserRepository

__all__ = [
    "AnalyticsRepository",
    "ApiTokenRepository",
    "ExpressionProgressRepository",
    "ExpressionRepository",
    "LlmUsageRepository",
    "LlmUsageSnapshot",
    "ProfileRepository",
    "QuizEvaluationRepository",
    "StorageError",
    "TtsAudioRepository",
    "TutorConversationRepository",
    "TutorExplanationRepository",
    "TutorMessageRepository",
    "UserGeneratedExpressionRepository",
    "UserRepository",
    "wrap_storage_errors",
]
