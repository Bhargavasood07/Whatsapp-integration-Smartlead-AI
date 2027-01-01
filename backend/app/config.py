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
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""

    # Whapi.Cloud (No-Meta-Approval WhatsApp API)
    whapi_api_token: str = ""
    whapi_base_url: str = "https://gate.whapi.cloud"
    whapi_webhook_secret: str = ""
    whatsapp_provider: str = "auto"  # auto | whapi | ycloud | meta

    @property
    def active_whatsapp_provider(self) -> str:
        pref = (self.whatsapp_provider or "auto").strip().lower()
        if pref in ("whapi", "ycloud", "meta"):
            return pref
        if self.whapi_api_token.strip():
            return "whapi"
        if self.ycloud_api_key.strip():
            return "ycloud"
        if self.whatsapp_verify_token.strip():
            return "meta"
        return "unconfigured"

    # Single-user lock & manual-chat pipeline
    target_lead_phone: str = ""
    target_lead_name: str = ""
    single_user_lock_enabled: bool = False

    # Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_embedding_dimensions: int = 768

    # Supabase / Postgres + Supabase Auth
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_secret_key: str = ""
    supabase_jwks_url: str = ""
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

    # Microsoft Excel Online (Graph API — Device Code + Optional Redirect Flow)
    excel_sync_enabled: bool = True
    excel_client_id: str = ""
    excel_tenant_id: str = "organizations"
    excel_token_encryption_key: str = ""
    excel_workbook_path: str = "WA-SmartLead-Messages.xlsx"
    excel_table_name: str = "WhatsAppMessages"

    # Legacy/optional Confidential Client aliases supported cleanly
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_tenant_id: str = "organizations"
    ms_redirect_uri: str = "http://localhost:8000/integrations/excel/callback"
    ms_refresh_token: str = ""
    ms_excel_file_path: str = "WA-SmartLead-Messages.xlsx"
    ms_excel_table_name: str = "WhatsAppMessages"

    @property
    def effective_excel_client_id(self) -> str:
        return (self.excel_client_id or self.ms_client_id).strip()

    @property
    def effective_excel_tenant_id(self) -> str:
        val = (self.excel_tenant_id or "").strip()
        if val and val != "organizations":
            return val
        ms_val = (self.ms_tenant_id or "").strip()
        return ms_val or val or "organizations"

    @property
    def effective_excel_workbook_path(self) -> str:
        val = (self.excel_workbook_path or "").strip()
        if val and val != "WA-SmartLead-Messages.xlsx":
            return val
        ms_val = (self.ms_excel_file_path or "").strip()
        return ms_val or val or "WA-SmartLead-Messages.xlsx"

    @property
    def effective_excel_table_name(self) -> str:
        val = (self.excel_table_name or "").strip()
        if val and val != "WhatsAppMessages":
            return val
        ms_val = (self.ms_excel_table_name or "").strip()
        return ms_val or val or "WhatsAppMessages"

    @property
    def excel_configured(self) -> bool:
        return bool(
            self.effective_excel_client_id
            and (
                self.excel_token_encryption_key.strip()
                or self.ms_client_secret.strip()
                or self.ms_refresh_token.strip()
            )
        )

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
