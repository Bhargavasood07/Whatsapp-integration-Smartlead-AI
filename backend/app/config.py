from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # YCloud / WhatsApp
    ycloud_api_key: str = ""
    ycloud_webhook_secret: str = ""
    ycloud_base_url: str = "https://api.ycloud.com/v2"
    ycloud_signature_tolerance_seconds: int = 300
    wa_business_number: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""

    # Single-user lock & manual-chat pipeline
    target_lead_phone: str = ""
    target_lead_name: str = ""
    single_user_lock_enabled: bool = False

    # Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_embedding_dimensions: int = 768

    # Supabase / Postgres
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    database_url: str = ""

    # Google Sheets CRM
    google_sheet_id: str = ""
    google_service_account_file: str = "credentials/google-service-account.json"
    google_sheet_tab: str = "Leads"

    # Microsoft Excel Online (Graph API)
    excel_sync_enabled: bool = True
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_tenant_id: str = "organizations"
    ms_redirect_uri: str = "http://localhost:8000/integrations/excel/callback"
    ms_refresh_token: str = ""
    ms_excel_file_path: str = "WA-SmartLead-Messages.xlsx"
    ms_excel_table_name: str = "WhatsAppMessages"

    # n8n & FreeModel Workflows
    n8n_base_url: str = ""
    n8n_webhook_secret: str = ""
    freemodel_execution_mode: str = "native"
    freemodel_workflow_id: str = "w0my9y5851b07p4pul"
    freemodel_base_url: str = "https://hooks.freemodel.in/v1"
    freemodel_api_key: str = ""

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
