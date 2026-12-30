"""Application settings loaded from environment variables and ``.env``.

All configuration is resolved in one place. Secrets (the Telegram bot token)
are stored as :class:`pydantic.SecretStr` so they never leak into logs or
repr output.
"""

from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["dev", "staging", "production"]


class Settings(BaseSettings):
    """Central application configuration.

    Values are read from environment variables (case-insensitive) and,
    for local development, from a ``.env`` file in the project root.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # An empty value in .env (as in the copy-ready .env.example)
        # means "not set": the field keeps its default instead of
        # failing to parse an empty string.
        env_ignore_empty=True,
    )

    environment: Environment = "dev"
    database_url: PostgresDsn
    telegram_bot_token: SecretStr = SecretStr("")
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    testing: bool = False

    # LLM integration (Stage 6). Disabled by default: the product works
    # fully without it; enabling requires an explicit, valid configuration.
    llm_enabled: bool = False
    llm_provider: Literal["openai_compatible"] = "openai_compatible"
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = 30.0
    llm_retry_attempts: int = 2
    llm_max_output_tokens: int = 1024
    # Output guardrails (Stage 6.7.1). The native-script rule for the
    # chat reply stays off until the eval fixtures speak the target
    # language (Stage 6.8.2, decision Д1): today's fixtures answer in
    # the learner's native language.
    llm_guard_target_language: bool = False
    # Shared tutor-explanation cache (Stage 6.6.2). The prompt version is
    # part of the cache key, so a prompt change makes it cold by itself.
    tutor_explanation_cache_ttl_days: int = 90
    # Cost limits (Stage 6.6.1). The day is a UTC day; 0 disables a
    # limit. The call limit is enforced atomically; the token and cost
    # limits are soft (checked against the accumulated daily totals,
    # which the cost limit only sees for priced models).
    llm_daily_call_limit: int = 300
    llm_daily_token_limit: int = 400_000
    llm_daily_cost_limit_usd: float = 1.0
    llm_global_daily_call_limit: int = 3000
    # AI Tutor Chat (Stage 6.4).
    llm_chat_min_interval_seconds: float = 3.0
    chat_history_last_n: int = 10
    # Russian hint fades after N weeks unless the word is difficult.
    phonetic_hint_fade_weeks: int = 8
    # Connection pool sizing (Stage 6.4.9): a burst of parallel keyed
    # chat sends holds one connection per in-flight request; a starved
    # pool surfaces as 503s under load.
    db_pool_size: int = 30
    db_max_overflow: int = 70
    db_pool_timeout_seconds: float = 30.0
    # Active recall quiz (Stage 6.4.6). A CEFR promotion needs N correct
    # quiz answers in a row plus the user's explicit confirmation; the
    # "top forgotten" report may be shown at most once per interval.
    quiz_level_streak_needed: int = 3
    forgotten_report_interval_days: int = 7
    # TTS (Stage 6.4.5). Disabled by default; graceful degradation.
    tts_enabled: bool = False
    tts_provider: Literal["openai_compatible"] = "openai_compatible"
    tts_base_url: str = ""
    tts_api_key: SecretStr = SecretStr("")
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"
    tts_timeout_seconds: float = 30.0
    tts_retry_attempts: int = 2
    tts_cache_dir: str = "data/tts_audio"
    # None → calculated from the full LlmClient budget (initial + repair
    # attempts); a manual value below that budget is rejected at startup.
    llm_chat_claim_timeout_seconds: int | None = None
    # Web client (Stage 9.1): public base URL of the site, e.g.
    # "https://lexi.example.com". It only builds the bot's /web login
    # link — the page itself is served either way. Empty = the bot answers
    # that the web version is off.
    web_base_url: str = ""

    @field_validator("web_base_url")
    @classmethod
    def _validate_web_base_url(cls, value: str) -> str:
        """An http(s) origin: no path, query or fragment."""
        value = value.strip()
        if not value:
            return ""
        parts = urlsplit(value)
        valid = (
            parts.scheme in ("http", "https")
            and bool(parts.netloc)
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
        )
        if not valid or any(character.isspace() for character in value):
            raise ValueError(
                "WEB_BASE_URL must be an http(s) address without a path, "
                "query or fragment, e.g. https://lexi.example.com"
            )
        return value.rstrip("/")

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if normalized not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}")
        return normalized

    @field_validator("llm_timeout_seconds")
    @classmethod
    def _validate_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be positive")
        return value

    @field_validator("llm_retry_attempts")
    @classmethod
    def _validate_not_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("must not be negative")
        return value

    @field_validator(
        "llm_daily_call_limit",
        "llm_daily_token_limit",
        "llm_daily_cost_limit_usd",
        "llm_global_daily_call_limit",
    )
    @classmethod
    def _validate_limit_not_negative(cls, value: float) -> float:
        if value < 0:
            raise ValueError("must not be negative")
        return value

    @field_validator("db_pool_size", "db_max_overflow")
    @classmethod
    def _validate_pool_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("db_pool_timeout_seconds")
    @classmethod
    def _validate_pool_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be positive")
        return value

    @field_validator("quiz_level_streak_needed", "forgotten_report_interval_days")
    @classmethod
    def _validate_quiz_settings(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("tutor_explanation_cache_ttl_days")
    @classmethod
    def _validate_cache_ttl(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("llm_chat_min_interval_seconds")
    @classmethod
    def _validate_interval_not_negative(cls, value: float) -> float:
        if value < 0:
            raise ValueError("must not be negative")
        return value

    @field_validator("chat_history_last_n")
    @classmethod
    def _validate_history_limit(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("tts_timeout_seconds")
    @classmethod
    def _validate_tts_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be positive")
        return value

    @field_validator("tts_retry_attempts")
    @classmethod
    def _validate_tts_retries(cls, value: int) -> int:
        if value < 0:
            raise ValueError("must not be negative")
        return value

    @model_validator(mode="after")
    def _validate_tts_settings(self) -> "Settings":
        """An enabled TTS integration must be fully configured.

        Same contract as the LLM integration: no silent fallback to a
        default endpoint — a broken configuration surfaces at startup.
        """
        if self.tts_enabled:
            missing = [
                name
                for name, value in (
                    ("TTS_BASE_URL", self.tts_base_url),
                    ("TTS_API_KEY", self.tts_api_key.get_secret_value()),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    f"TTS_ENABLED=true requires {', '.join(missing)} to be set"
                )
        return self

    @model_validator(mode="after")
    def _validate_production_web_url(self) -> "Settings":
        """Login links carry a personal token: in production — https only."""
        if (
            self.is_production
            and self.web_base_url
            and not self.web_base_url.startswith("https://")
        ):
            raise ValueError(
                "WEB_BASE_URL must use https in production "
                "(the /web login link carries a personal token)"
            )
        return self

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        """Fail fast in production when a required secret is missing."""
        if (
            self.environment == "production"
            and not self.telegram_bot_token.get_secret_value()
        ):
            raise ValueError("TELEGRAM_BOT_TOKEN is required in production")
        return self

    @model_validator(mode="after")
    def _validate_llm_settings(self) -> "Settings":
        """An enabled LLM integration must be fully configured.

        No silent fallback to a default endpoint or model: a broken
        configuration surfaces at startup, not at first call time.
        """
        if self.llm_enabled:
            missing = [
                name
                for name, value in (
                    ("LLM_BASE_URL", self.llm_base_url),
                    ("LLM_MODEL", self.llm_model),
                    ("LLM_API_KEY", self.llm_api_key.get_secret_value()),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    f"LLM_ENABLED=true requires {', '.join(missing)} to be set"
                )
        return self

    @property
    def calculated_chat_claim_timeout_seconds(self) -> int:
        """Full LlmClient budget: initial + repair, each with retries.

        Verified against the Stage 6.1 implementation: every
        ``complete()`` is bounded by ``timeout * (attempts + 1)`` (all
        retries, backoffs and the response-format fallback happen inside
        that deadline), and ``complete_structured`` performs up to two
        full ``complete()`` calls (initial + repair). A 10% margin covers
        network gaps and the final database writes.
        """
        import math

        return math.ceil(
            2 * self.llm_timeout_seconds * (self.llm_retry_attempts + 1) * 1.1
        )

    @property
    def chat_claim_timeout_seconds(self) -> int:
        """Effective claim timeout: manual override or the calculated budget."""
        if self.llm_chat_claim_timeout_seconds is not None:
            return self.llm_chat_claim_timeout_seconds
        return self.calculated_chat_claim_timeout_seconds

    @model_validator(mode="after")
    def _validate_chat_claim_timeout(self) -> "Settings":
        """A manual claim timeout below the calculated LLM budget would
        let another request steal the claim before the regular call
        finishes — reject it at startup instead of at chat time."""
        minimum = self.calculated_chat_claim_timeout_seconds
        if (
            self.llm_chat_claim_timeout_seconds is not None
            and self.llm_chat_claim_timeout_seconds < minimum
        ):
            raise ValueError(
                "LLM_CHAT_CLAIM_TIMEOUT_SECONDS must be at least "
                f"{minimum} (the calculated LlmClient budget: initial + "
                "repair attempts); increase it or leave it unset"
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def bot_enabled(self) -> bool:
        """Whether Telegram polling should start.

        The token alone is not enough in test mode: tests must never touch
        the Telegram API.
        """
        return bool(self.telegram_bot_token.get_secret_value()) and not self.testing

    @property
    def sqlalchemy_url(self) -> str:
        """Database URL in SQLAlchemy async form.

        Accepts both ``postgresql://`` and ``postgresql+asyncpg://`` input and
        always yields the asyncpg variant required by the async engine.
        """
        url = str(self.database_url)
        if url.startswith("postgresql://"):
            return "postgresql+asyncpg://" + url[len("postgresql://") :]
        return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings.

    The cache makes repeated access cheap inside a single process. Tests
    construct ``Settings`` directly instead of using this function, so they
    are never affected by the cache.
    """
    return Settings()
