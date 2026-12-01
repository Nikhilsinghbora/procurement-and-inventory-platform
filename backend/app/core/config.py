from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_JWT_SECRET = "change-me-in-production-please-32b+"
_DEFAULT_ADMIN_PASSWORD = "ChangeMe!123"


class Settings(BaseSettings):
    # Repo-root .env (shared with docker-compose) first; backend/.env overrides it.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "Apex Procurement API"
    environment: str = "development"

    database_url: str = "postgresql+psycopg://apex:apex@localhost:5432/apex"
    # Migrations need a session-level connection. On Supabase the app uses the transaction
    # pooler (port 6543) and migrations use the session pooler or direct connection (5432).
    migration_database_url: str | None = None
    # Transaction-mode poolers (Supabase Supavisor, PgBouncer) cannot keep prepared statements.
    # None = auto-detect from the URL (port 6543).
    db_transaction_pooler: bool | None = None
    # Per worker process. Keep workers x (pool + overflow) under the database/pooler limit.
    db_pool_size: int = 10
    db_max_overflow: int = 10
    # Seconds a request waits for a free connection before a 503 "server busy" (was 30 s → 500).
    db_pool_timeout: int = 10
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = Field(default=_DEFAULT_JWT_SECRET, min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60 * 8  # one working shift

    cors_origins: list[str] = ["http://localhost:3000"]

    # Bootstrap administrator created by `python -m scripts.seed`
    bootstrap_admin_email: str = "admin@apex.local"
    bootstrap_admin_password: str = _DEFAULT_ADMIN_PASSWORD

    # Prefix for system-generated barcodes (FR-01)
    barcode_prefix: str = "APX"

    # AI layer (Phase 3+). Never commit real keys.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_timeout_seconds: int = 90

    # Background jobs: run Celery tasks inline (tests / no broker).
    celery_eager: bool = False

    # Public URL of the web app: links in emails (password reset) point here.
    frontend_url: str = "http://localhost:3000"
    password_reset_minutes: int = 30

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
    # Supabase Storage and MinIO need path-style URLs (endpoint/bucket/key).
    s3_force_path_style: bool = True
    # Create the bucket on first use (dev MinIO). Off in production: the bucket is provisioned.
    s3_create_bucket: bool = True

    # Phone numbers without a country code are assumed to be from this country.
    default_country_code: str = "91"

    @model_validator(mode="after")
    def _production_safety(self) -> "Settings":
        if self.environment != "production":
            return self
        problems = []
        if self.jwt_secret == _DEFAULT_JWT_SECRET:
            problems.append("JWT_SECRET is the built-in default")
        if self.bootstrap_admin_password == _DEFAULT_ADMIN_PASSWORD:
            problems.append("BOOTSTRAP_ADMIN_PASSWORD is the built-in default")
        if self.storage_backend != "s3":
            problems.append("STORAGE_BACKEND must be s3 (container disks are wiped on deploy)")
        if problems:
            raise ValueError("Unsafe production settings: " + "; ".join(problems))
        return self


def uses_transaction_pooler(url: str, flag: bool | None = None) -> bool:
    if flag is not None:
        return flag
    from sqlalchemy.engine import make_url

    # Supabase: 6543 is the transaction pooler; 5432 (session pooler / direct) is session-level.
    return make_url(url).port == 6543


@lru_cache
def get_settings() -> Settings:
    return Settings()
