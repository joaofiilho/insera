from __future__ import annotations

from datetime import timedelta
from typing import Self

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INSERA_", extra="ignore")

    database_url: str
    s3_bucket: str = "insera-documents"
    s3_endpoint_url: str | None = None
    s3_region: str = "auto"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None

    poll_interval_seconds: float = Field(default=1.0, gt=0)
    max_idle_interval_seconds: float = Field(default=10.0, gt=0)
    max_attempts: int = Field(default=3, ge=1)
    backoff_base_seconds: float = Field(default=30.0, gt=0)
    lease_minutes: int = Field(default=15, ge=1)
    ocr_enabled: bool = True
    ocr_lang: str = "por"

    embeddings_enabled: bool = True
    voyage_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("INSERA_VOYAGE_API_KEY", "VOYAGE_API_KEY"),
    )
    embedding_model: str = "voyage-4"
    embedding_batch_tokens: int = Field(default=100_000, ge=1_000, le=320_000)

    @model_validator(mode="after")
    def _require_key(self) -> Self:
        # Falhar na inicialização é melhor que indexar sem vetor sem ninguém notar.
        if self.embeddings_enabled and not self.voyage_api_key:
            raise ValueError(
                "defina INSERA_VOYAGE_API_KEY, ou INSERA_EMBEDDINGS_ENABLED=false"
                " para indexar só para busca lexical"
            )
        return self

    @property
    def lease(self) -> timedelta:
        return timedelta(minutes=self.lease_minutes)
