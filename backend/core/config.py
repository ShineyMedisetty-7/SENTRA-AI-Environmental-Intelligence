"""Centralized environment-driven configuration for SENTRA backend."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
ENV_FILE = BACKEND_DIR / ".env"

# Load backend/.env if present without overriding explicit process env vars.
load_dotenv(ENV_FILE, override=False)


def _split_csv(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "SENTRA API")
    app_env: str = os.getenv("APP_ENV", "development")
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./sentra.db")
    mongo_uri: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    mongo_db_name: str = os.getenv("MONGO_DB_NAME", "sentra_logs")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    jwt_secret_key: str = os.getenv(
        "JWT_SECRET_KEY", "sentra-dev-jwt-secret-change-in-production-2026"
    )
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    jwt_expire_minutes: int = int(os.getenv("JWT_EXPIRE_MINUTES", "60"))

    openai_api_key: str | None = os.getenv("OPENAI_API_KEY") or None
    openai_model: str = os.getenv("SENTRA_AI_MODEL", "gpt-4.1-mini")
    ollama_url: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen3:14b")

    rate_limit_requests: int = int(os.getenv("RATE_LIMIT_REQUESTS", "120"))
    rate_limit_window_seconds: int = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))

    upload_max_bytes: int = int(os.getenv("UPLOAD_MAX_BYTES", str(5 * 1024 * 1024)))
    payment_webhook_secret: str = os.getenv(
        "PAYMENT_WEBHOOK_SECRET", "sentra-webhook-secret-dev"
    )
    enable_scheduler: bool = os.getenv("ENABLE_SCHEDULER", "true").lower() == "true"

    cors_origins: List[str] = field(
        default_factory=lambda: _split_csv(
            os.getenv(
                "CORS_ORIGINS",
                "http://localhost:5173,http://localhost:5174,http://localhost:5175,"
                "http://127.0.0.1:5173,http://127.0.0.1:5174,http://127.0.0.1:5175,"
                "http://localhost:3000",
            )
        )
    )


    def validate_production_secrets(self) -> list[str]:
        """Validate secrets and critical configuration for production."""
        warnings: list[str] = []

        if self.app_env.lower() != "production":
            return warnings

        placeholder_values = {
            "",
            "replace-with-strong-32-byte-secret",
            "replace-with-webhook-secret",
            "changeme",
            "secret",
            "password",
        }

        if (
            self.jwt_secret_key.lower() in placeholder_values
            or "change-in-production" in self.jwt_secret_key.lower()
            or len(self.jwt_secret_key) < 32
        ):
            warnings.append(
                "JWT_SECRET_KEY must be a unique, strong secret of at least 32 characters."
            )

        if (
            self.payment_webhook_secret.lower() in placeholder_values
            or self.payment_webhook_secret.lower().endswith("-dev")
            or len(self.payment_webhook_secret) < 32
        ):
            warnings.append(
                "PAYMENT_WEBHOOK_SECRET must be a unique, strong secret of at least 32 characters."
            )

        if self.database_url.startswith("sqlite"):
            warnings.append(
                "Production should use PostgreSQL instead of SQLite."
            )

        if not self.openai_api_key and not self.ollama_url:
            warnings.append(
                "Configure at least one AI provider for production."
            )

        if not self.cors_origins:
            warnings.append("Configure explicit production CORS origins.")

        return warnings



settings = Settings()
