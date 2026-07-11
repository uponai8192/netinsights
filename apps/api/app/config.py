"""Typed application configuration loaded from environment / .env."""

from __future__ import annotations

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: str = Field(default="development", description="development | staging | production")
    log_level: str = Field(default="info")
    version: str = Field(default="0.1.0")

    database_url: str = Field(
        default="postgresql+asyncpg://migrator:migrator@localhost:5433/migrator"
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    celery_broker_url: str = Field(default="redis://localhost:6379/1")
    celery_result_backend: str = Field(default="redis://localhost:6379/2")

    cors_origins: str = Field(default="http://localhost:5173")

    auth0_domain: str = Field(default="dev-l72wn2u8plhvobd2.us.auth0.com")
    auth0_audience: str = Field(default="https://api.netsapiens.uponai.com")
    auth0_namespace: str = Field(default="https://netsapiens.uponai.com")
    auth0_m2m_client_id: str = Field(default="")
    auth0_m2m_client_secret: str = Field(default="")

    signup_base_url: str = Field(
        default="http://localhost:5173",
        description="Front-end origin used to build the signup URL in invitation responses.",
    )

    # AWS / KMS. In dev, `aws_endpoint_url` points at LocalStack and the
    # access-key pair carries dummy LocalStack values. In prod the endpoint URL
    # is None and the access keys are None — boto3 then picks up IAM task-role
    # credentials automatically.
    aws_endpoint_url: str | None = Field(default=None)
    aws_default_region: str = Field(
        default="us-east-1",
        validation_alias=AliasChoices("AWS_DEFAULT_REGION", "AWS_REGION"),
    )
    aws_access_key_id: str | None = Field(default=None)
    aws_secret_access_key: str | None = Field(default=None)
    kms_key_id: str = Field(
        default="alias/netsapiens-migration-tool/credentials",
        description="KMS alias (not raw UUID) for the credential-encryption CMK.",
    )

    # Per-domain SMTP override (live-surfaced 2026-05-28). When set,
    # the domain writer applies these to every destination domain so
    # voicemail-to-email + portal notifications send via the operator's
    # own mail infrastructure (e.g., Mailgun) instead of the
    # destination reseller's default. All five fields must be set
    # together — a partial config is treated as "not configured" and
    # the writer skips the SMTP PUT.
    #
    # Phase 4 multi-tenant: this is an operator-wide config today (one
    # Mailgun account, all tenants). When tenants need per-tenant SMTP,
    # promote to encrypted columns on tenant_settings.
    smtp_from_address: str | None = Field(default=None)
    smtp_hostname: str | None = Field(default=None)
    smtp_port: str | None = Field(default=None)
    smtp_username: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None)

    # Dev-only KMS bypass. When True, encryption helpers wrap/unwrap the
    # per-row DEK with a fixed AES-256 key from dev_kms_fixed_key instead
    # of calling KMS. LocalStack Community 4.x does not persist KMS state
    # across container restarts, which makes encrypted_dek blobs
    # un-recoverable; this bypass treats encrypted blobs as permanent.
    # Production MUST leave both at False/None — real AWS KMS handles
    # persistence.
    dev_kms_bypass: bool = Field(
        default=False,
        description="DEV ONLY: bypass KMS, use dev_kms_fixed_key for DEK wrap/unwrap.",
    )
    dev_kms_fixed_key: str | None = Field(
        default=None,
        description=(
            "DEV ONLY: base64-encoded 32-byte AES-256 key used to wrap the "
            "per-row DEK when dev_kms_bypass=True. Generate once per dev env "
            '(e.g. `python -c "import os, base64; print(base64.b64encode('
            'os.urandom(32)).decode())"`) and store in .env.'
        ),
    )

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def auth0_issuer(self) -> str:
        return f"https://{self.auth0_domain}/"

    @property
    def auth0_jwks_url(self) -> str:
        return f"https://{self.auth0_domain}/.well-known/jwks.json"


settings = Settings()
