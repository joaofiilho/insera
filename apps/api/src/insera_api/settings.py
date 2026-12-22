from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INSERA_", extra="ignore")

    database_url: str
    s3_bucket: str = "insera-documents"
    s3_endpoint_url: str | None = None
    s3_region: str = "auto"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    max_upload_mb: int = Field(default=50, ge=1, le=500)

    # Consulta. Sem a chave da Anthropic, /v1/query responde 503 e o resto funciona.
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("INSERA_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    planner_enabled: bool = True
    planner_model: str = "claude-haiku-5-5"
    embeddings_enabled: bool = True
    voyage_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("INSERA_VOYAGE_API_KEY", "VOYAGE_API_KEY"),
    )
    embedding_model: str = "voyage-4"
    rerank_model: str | None = "rerank-3"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024
