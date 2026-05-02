from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = "password"

    # AI provider — "gemini" | "azure_openai"
    ai_provider: str = "gemini"

    # LangSmith observability (optional — leave blank to disable)
    langchain_api_key: str = ""
    langchain_tracing_v2: str = "false"
    langchain_project: str = "latzu"

    # Google AI
    gemini_api_key: str = ""
    vertex_ai_project: str = ""
    vertex_ai_location: str = "us-central1"

    # Models (used when ai_provider = "gemini")
    ai_model_name: str = "gemini-2.0-flash"
    # Agent model — interactive chat + background multi-agent reflection
    agent_model_name: str = "gemini-2.0-flash"
    # Content model — quiz/lesson/flashcard generation
    content_model_name: str = "gemini-2.0-flash"
    embedding_model: str = "models/text-embedding-004"
    embedding_dimension: int = 768

    # Azure OpenAI (used when ai_provider = "azure_openai")
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""  # e.g. https://my-resource.openai.azure.com
    azure_openai_deployment: str = "gpt-4o"  # chat completion deployment name
    azure_openai_embedding_deployment: str = "text-embedding-3-small"
    azure_openai_api_version: str = "2025-01-01-preview"

    # Service ports
    api_port: int = 8000
    ai_port: int = 8001

    # Auth
    jwt_secret: str = "change-me-in-production"

    # CORS
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    # Stripe
    stripe_api_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_pro_monthly: str = ""
    stripe_price_pro_yearly: str = ""
    app_url: str = "http://localhost:3000"

    # Cron — secret shared with Google Cloud Scheduler so external pings
    # to /api/cron/* are authenticated. Generate with `openssl rand -hex 32`.
    cron_secret: str = ""

    # ── WhatsApp (Meta Cloud API) ──────────────────────────────────────────
    # Used by apps/cron/channels/whatsapp.py. Requires a WhatsApp Business
    # account with a verified phone number and a system-user access token.
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""        # used by Meta webhook verification handshake
    whatsapp_api_version: str = "v19.0"

    # ── SMTP (email channel) ───────────────────────────────────────────────
    # Used by apps/cron/channels/email.py. Works with any SMTP provider
    # (Gmail with app password, Brevo, Mailgun, SendGrid, AWS SES, etc).
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""           # 'Latzu <noreply@latzu.app>'
    smtp_use_tls: str = "true"    # "true" / "false" — STARTTLS on connect

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def use_vertex_ai(self) -> bool:
        return bool(self.vertex_ai_project)


@lru_cache
def get_settings() -> Settings:
    return Settings()
