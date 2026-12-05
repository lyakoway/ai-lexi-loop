"""Repository for the TTS audio cache metadata."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TtsAudio
from app.repositories.errors import StorageError, wrap_storage_errors


class TtsAudioRepository:
    """Data access for audio cache rows (keyed by sha256)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_key(self, cache_key: str) -> TtsAudio | None:
        """The cache row for the key, or ``None``."""
        async with wrap_storage_errors():
            result = await self._session.execute(
                select(TtsAudio).where(TtsAudio.cache_key == cache_key)
            )
            return result.scalar_one_or_none()

    async def create_or_get(
        self,
        *,
        cache_key: str,
        text: str,
        provider: str,
        provider_version: str,
        voice: str,
        accent: str,
        file_path: str,
    ) -> tuple[TtsAudio, bool]:
        """Insert the cache row; on a concurrent duplicate, re-read it.

        Returns ``(row, created)``. ``created=False`` means another
        worker won the unique race — the caller discards its own file
        and serves the winner's row (DB-level single-flight backstop).
        """
        async with wrap_storage_errors():
            result = await self._session.execute(
                insert(TtsAudio)
                .values(
                    cache_key=cache_key,
                    text=text,
                    provider=provider,
                    provider_version=provider_version,
                    voice=voice,
                    accent=accent,
                    file_path=file_path,
                )
                .on_conflict_do_nothing(constraint="uq_tts_audio_cache_key")
                .returning(TtsAudio.id)
            )
            if result.first() is None:
                existing = await self.get_by_key(cache_key)
                if existing is None:  # pragma: no cover - impossible race
                    raise StorageError("tts cache row disappeared", conflict=True)
                return existing, False
            row = await self.get_by_key(cache_key)
            if row is None:  # pragma: no cover - same transaction
                raise StorageError("tts cache row disappeared", conflict=True)
            return row, True
