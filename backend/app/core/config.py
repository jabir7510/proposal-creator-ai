"""Central settings. Nothing else in the codebase reads environment variables."""

from decimal import Decimal
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WEAK_SECRETS = {"", "change-me", "changeme", "secret"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_name: str = "AInsurtech Proposal AI Demo"
    log_level: str = "INFO"

    app_secret_key: SecretStr = SecretStr("")
    jwt_secret_key: SecretStr = SecretStr("")
    access_token_minutes: int = Field(30, ge=1, le=120)
    refresh_token_days: int = Field(7, ge=1, le=30)
    cors_origins: str = "http://localhost:5173"
    public_web_url: str = "http://localhost:5173"  # base of links in emails
    password_reset_minutes: int = Field(30, ge=5, le=120)
    # Used only by scripts/seed_demo.py.
    demo_user_password: SecretStr = SecretStr("")
    # Workspace that receives public chatbot leads; empty disables public intake.
    public_intake_workspace_slug: str = ""

    database_url: SecretStr = SecretStr("postgresql+asyncpg://app:app@localhost:15432/proposal_ai")
    redis_url: SecretStr = SecretStr("redis://localhost:16379/0")
    celery_result_backend: SecretStr = SecretStr("redis://localhost:16379/1")

    app_object_storage_endpoint: str = "http://localhost:13900"
    app_object_storage_public_endpoint: str = "http://localhost:13900"
    app_object_storage_region: str = "garage"
    app_object_storage_access_key: SecretStr = SecretStr("")
    app_object_storage_secret_key: SecretStr = SecretStr("")
    app_object_storage_upload_bucket: str = "prospect-uploads"
    app_object_storage_artifact_bucket: str = "proposal-artifacts"

    # Used only by the one-off Garage bootstrap job.
    garage_admin_endpoint: str = "http://localhost:13903"
    garage_admin_token: SecretStr = SecretStr("")

    milvus_uri: str = "http://localhost:19530"
    milvus_token: SecretStr = SecretStr("")
    milvus_collection: str = "proposal_chunks_v1"
    milvus_schema_version: int = 1

    # Text generation: one provider at a time (no fallback). Embeddings always run locally.
    ai_provider: Literal["gemini", "groq"] = "gemini"

    gemini_api_key: SecretStr = SecretStr("")
    gemini_analysis_model: str = "gemini-3.8-flash"
    gemini_reasoning_model: str = "gemini-3.8-flash"
    gemini_max_concurrency: int = Field(4, ge=1, le=32)
    gemini_request_timeout_seconds: int = Field(90, ge=5, le=600)

    groq_api_key: SecretStr = SecretStr("")
    groq_analysis_model: str = "openai/gpt-oss-120b"
    groq_reasoning_model: str = "openai/gpt-oss-120b"
    # Per request: input plus requested output. Keep it within the account's tokens-per-minute.
    groq_max_request_tokens: int = Field(8000, ge=4000, le=200_000)
    groq_max_output_tokens: int = Field(3500, ge=500, le=64_000)
    groq_request_timeout_seconds: int = Field(90, ge=5, le=600)

    local_embedding_model: str = "nomic-ai/nomic-embed-text-v1.5-Q"
    local_embedding_dimensions: int = Field(768, ge=64, le=4096)
    embedding_batch_size: int = Field(16, ge=1, le=128)  # texts per cache write
    embedding_cache_dir: str = ""  # model files; empty uses the fastembed default
    embedding_threads: int = Field(4, ge=1, le=64)
    embedding_schema_version: int = 1

    smtp_host: str = "sandbox.smtp.mailtrap.io"
    smtp_port: int = 2525
    smtp_use_tls: bool = True
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    email_from_name: str = "AInsurtech Proposal Team"
    email_from_address: str = "proposals@example.test"
    email_send_enabled: bool = False
    email_require_approval: bool = True
    approval_requires_second_person: bool = True

    # Uploads (phase 2). Files go to storage by presigned URL; the API never receives bytes.
    upload_max_bytes: int = Field(25 * 1024 * 1024, ge=1024)
    upload_max_files_per_prospect: int = Field(50, ge=1, le=1000)
    archive_max_uncompressed_bytes: int = Field(200 * 1024 * 1024, ge=1024)
    archive_max_ratio: int = Field(100, ge=2)
    archive_max_entries: int = Field(10_000, ge=1)
    malware_scanner: Literal["none", "clamav"] = "none"
    clamav_host: str = "localhost"
    clamav_port: int = 3310
    # T1 (phases 2-3): extraction caps, scanner timeout and crawler retries.
    clamav_timeout_seconds: int = Field(30, ge=1, le=300)
    extract_max_pdf_pages: int = Field(500, ge=1, le=5000)
    extract_max_cells: int = Field(200_000, ge=100, le=5_000_000)
    extract_max_rows_per_table: int = Field(20_000, ge=10, le=1_000_000)
    crawler_max_retries: int = Field(2, ge=0, le=5)
    # -- ingestion track settings: append above this line --

    crawler_max_pages: int = Field(50, ge=1, le=500)
    crawler_max_depth: int = Field(2, ge=0, le=5)
    crawler_per_host_concurrency: int = Field(2, ge=1, le=8)
    crawler_request_timeout_seconds: int = Field(10, ge=1, le=60)
    crawler_total_timeout_seconds: int = Field(300, ge=10, le=3600)
    crawler_max_page_bytes: int = Field(5 * 1024 * 1024, ge=1024)
    crawler_user_agent: str = "AInsurtechProposalDemoBot/1.0 (+set-contact-address)"

    default_currency: str = Field("USD", pattern="^[A-Z]{3}$")
    estimation_contingency_low: Decimal = Decimal("0.10")
    estimation_contingency_base: Decimal = Decimal("0.15")
    estimation_contingency_high: Decimal = Decimal("0.25")
    proposal_validity_days: int = Field(30, ge=1, le=365)
    # Comma-separated ISO dates (YYYY-MM-DD) that are not working days for scheduling.
    estimation_holidays: str = ""
    estimation_max_tasks: int = Field(300, ge=1, le=2000)
    estimation_max_discount_pct: Decimal = Field(Decimal("0.20"), ge=0, le=1)
    # Four-eyes rule for rate cards: the approver must differ from the creator.
    rate_card_requires_second_approver: bool = False
    # -- estimation track settings: append above this line --

    # RAG and analysis (phases 4-5)
    rag_top_k: int = Field(8, ge=1, le=50)
    rag_candidate_k: int = Field(40, ge=1, le=200)
    rag_chunk_tokens: int = Field(700, ge=100, le=2000)
    rag_chunk_overlap_tokens: int = Field(80, ge=0, le=500)
    analysis_max_input_tokens: int = Field(60_000, ge=1000)
    # Lifetime AI token budget per lead (all analysis runs): stops accidental runaway cost.
    prospect_ai_token_budget: int = Field(1_000_000, ge=10_000)
    # -- rag/analysis track settings: append above this line --

    # Proposal rendering (phase 7)
    renderer_timeout_seconds: int = Field(120, ge=10, le=900)
    renderer_soffice_binary: str = "soffice"  # LibreOffice; installed in the documents image
    # -- proposal track settings: append above this line --

    # Approval and email (phase 8)
    smtp_timeout_seconds: int = Field(20, ge=1, le=120)
    # Comma-separated recipient domains allowed for proposal email; empty allows any domain.
    email_recipient_domain_allowlist: str = ""
    email_max_attachment_bytes: int = Field(20 * 1024 * 1024, ge=1024)
    # -- approval/email track settings: append above this line --

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_dev(self) -> bool:
        return self.app_env in ("local", "test")

    @model_validator(mode="after")
    def validate_groq_limits(self) -> Self:
        if self.groq_max_request_tokens - self.groq_max_output_tokens < 2500:
            raise ValueError(
                "GROQ_MAX_REQUEST_TOKENS must exceed GROQ_MAX_OUTPUT_TOKENS by at least 2500"
            )
        return self

    @model_validator(mode="after")
    def validate_safety(self) -> Self:
        if not self.email_require_approval:
            raise ValueError("EMAIL_REQUIRE_APPROVAL cannot be disabled")
        if "*" in self.cors_origin_list:
            raise ValueError("CORS_ORIGINS cannot contain a wildcard")
        low, base, high = (
            self.estimation_contingency_low,
            self.estimation_contingency_base,
            self.estimation_contingency_high,
        )
        if not Decimal(0) <= low <= base <= high <= Decimal(1):
            raise ValueError("Contingency values must satisfy 0 <= low <= base <= high <= 1")
        if not self.is_dev:
            key = self.groq_api_key if self.ai_provider == "groq" else self.gemini_api_key
            if not key.get_secret_value():
                raise ValueError(
                    f"{self.ai_provider.upper()}_API_KEY is required outside local and test"
                )
            for name in ("app_secret_key", "jwt_secret_key"):
                value = getattr(self, name).get_secret_value()
                if value in WEAK_SECRETS or len(value) < 32:
                    raise ValueError(f"{name.upper()} must be a random value of 32+ characters")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
