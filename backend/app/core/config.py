from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Apex Procurement API"
    environment: str = "development"

    database_url: str = "postgresql+psycopg://apex:apex@localhost:5432/apex"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = Field(default="change-me-in-production-please-32b+", min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60 * 8  # one working shift

    cors_origins: list[str] = ["http://localhost:3000"]

    # Bootstrap administrator created by `python -m scripts.seed`
    bootstrap_admin_email: str = "admin@apex.local"
    bootstrap_admin_password: str = "ChangeMe!123"

    # Prefix for system-generated barcodes (FR-01)
    barcode_prefix: str = "APX"

    # AI layer (Phase 3+). Never commit real keys.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_timeout_seconds: int = 90

    # Background jobs: run Celery tasks inline (tests / no broker).
    celery_eager: bool = False

    # Outbound email (RFQs, reminders). "log" records only; "smtp" sends.
    email_backend: str = "log"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = False
    email_from: str = "procurement@apex.local"

    # Inbound supplier messages (email/WhatsApp provider webhooks) must carry this secret.
    inbound_webhook_secret: str | None = None

    # Supplier document storage: "local" (directory) or "s3" (MinIO / AWS S3).
    storage_backend: str = "local"
    storage_dir: str = "./var/uploads"
    s3_endpoint_url: str | None = None
    s3_bucket: str = "apex-documents"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_region: str = "us-east-1"

    # Phone numbers without a country code are assumed to be from this country.
    default_country_code: str = "91"


@lru_cache
def get_settings() -> Settings:
    return Settings()
