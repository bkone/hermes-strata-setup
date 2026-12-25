"""Application configuration (pydantic-settings, env-driven)."""

from __future__ import annotations

import functools

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FORGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- database ---
    database_url: str = Field(
        "sqlite+aiosqlite:///./forge-dev.sqlite",
        validation_alias=AliasChoices("DATABASE_URL", "FORGE_DATABASE_URL"),
    )

    # --- auth ---
    jwt_secret: str | None = None
    admin_username: str = "admin"
    admin_password: str | None = None
    jwt_ttl_minutes: int = 15
    refresh_ttl_days: int = 7
    login_rate_limit: int = 10  # login attempts per minute per IP

    # --- secrets vault ---
    # base64-encoded 32-byte master key for AES-256-GCM.
    master_key: str | None = None

    # --- execution ---
    storage_dir: str = "./data/forge"
    # Host-visible path of storage_dir (Docker-out-of-Docker: the daemon
    # resolves -v/--env-file paths on the host). Required when runner=docker
    # for task file writes to be visible to the API.
    host_storage_dir: str | None = None
    runner: str = "docker"  # "docker" | "local"
    default_image: str = "python:3.12-slim"
    max_concurrency: int = 8
    global_concurrency: int = 16
    task_timeout: int = 600
    log_max_bytes: int = 16_384

    # --- api ---
    cors_origins: str = "http://localhost:8080"  # comma-separated
    log_level: str = "INFO"

    # --- observability ---
    otel_endpoint: str | None = Field(
        None,
        validation_alias=AliasChoices(
            "OTEL_EXPORTER_OTLP_ENDPOINT", "FORGE_OTEL_ENDPOINT"
        ),
    )
    otel_service_name: str = Field(
        "forge-api",
        validation_alias=AliasChoices("OTEL_SERVICE_NAME", "FORGE_SERVICE_NAME"),
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def runner_mode(self) -> str:
        if self.runner not in ("docker", "local"):
            raise ValueError(f"FORGE_RUNNER must be docker|local, got {self.runner!r}")
        return self.runner

    @property
    def storage_path(self):
        from pathlib import Path

        return Path(self.storage_dir)


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()