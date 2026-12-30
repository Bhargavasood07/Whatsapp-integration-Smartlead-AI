from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Resolve the repository-root .env even when API/worker starts from backend/.
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # YCloud / WhatsApp
    ycloud_api_key: str = ""
    ycloud_webhook_secret: str = ""
    ycloud_base_url: str = "https://api.ycloud.com/v2"
    ycloud_signature_tolerance_seconds: int = 300
    wa_business_number: str = ""

    # Single-user lock
    target_lead_phone: str = ""
    target_lead_name: str = ""

    # Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_embedding_dimensions: int = 768

    # Supabase project/API configuration.
    # The Python FastAPI backend verifies Supabase Auth access tokens through JWKS;
    # data persistence continues to use DATABASE_URL + psycopg.
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_secret_key: str = ""
    supabase_jwks_url: str = ""
    # Backwards compatibility for projects still using legacy service-role keys.
    supabase_service_role_key: str = ""
    database_url: str = ""

    @property
    def supabase_auth_enabled(self) -> bool:
        return bool(self.supabase_url and self.supabase_jwks_url)

    @property
    def supabase_admin_key(self) -> str:
        return self.supabase_secret_key or self.supabase_service_role_key

    # Google Sheets CRM
    google_sheet_id: str = ""
    google_service_account_file: str = "credentials/google-service-account.json"
    google_sheet_tab: str = "Leads"

    # n8n
    n8n_base_url: str = ""
    n8n_webhook_secret: str = ""

    # Auth
    jwt_secret: str = "dev-insecure-secret-change-in-production"
    jwt_expire_hours: int = 24
    owner_email: str = "owner@example.com"
    owner_password_hash: str = ""
    owner_password: str = ""

    # Hybrid reply rules & safety limits
    # MVP default: observe_only_mode=True (manual WhatsApp chat remains manual; zero AI sending)
    observe_only_mode: bool = True
    manual_chat_only: bool = True
    analysis_debounce_seconds: int = 30
    auto_send_enabled: bool = False
    auto_send_threshold: float = 0.8
    human_pause_hours: int = 12
    auto_reply_hourly_cap: int = 3
    customer_window_hours: int = 24

    # App settings
    cors_origins: str = "http://localhost:8501"
    log_level: str = "INFO"
    local_demo_mode: bool = False

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
