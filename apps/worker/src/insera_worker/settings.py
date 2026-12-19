from __future__ import annotations

from datetime import timedelta

from pydantic import Field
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

    @property
    def lease(self) -> timedelta:
        return timedelta(minutes=self.lease_minutes)
