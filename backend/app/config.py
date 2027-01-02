from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_OWNER_PASSWORD_HASH = (
    "pbkdf2_sha256$9a33052bf29fdc05debedc7b26218a5a$"
    "851083ad6ad17b92207673f3eebdd4a2d7e5aaf776508a0533a73186a4098b02"
)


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

    # OpenWA (rmyndharis/OpenWA Self-Hosted WhatsApp API Gateway)
    openwa_api_key: str = ""
    openwa_base_url: str = "http://localhost:2785"
    openwa_session_id: str = ""
    openwa_webhook_secret: str = ""

    whatsapp_provider: str = "auto"  # auto | openwa | whapi | ycloud | meta

    @property
    def active_whatsapp_provider(self) -> str:
        pref = (self.whatsapp_provider or "auto").strip().lower()
        if pref in ("openwa", "whapi", "ycloud", "meta"):
            return pref
        if self.openwa_api_key.strip():
            return "openwa"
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

    # Google Sheets CRM & Real-Time Two-Way Auto-Sync (Primary Sheet Destination)
    google_sheet_id: str = ""
    google_service_account_file: str = "credentials/google-service-account.json"
    google_service_account_json: str = ""
    google_sheet_tab: str = "WhatsAppLeads"
    google_sheet_messages_tab: str = "WhatsAppMessages"
    google_sheet_analytics_tab: str = "AnalyticsSummary"
    google_sheet_old_tab: str = "OldSheetSnapshot"
    google_sheet_verification_tab: str = "VerificationHistory"
    sheets_snapshot_dir: str = "data/sheet_snapshots"
    google_apps_script_url: str = ""
    google_apps_script_secret: str = ""
    google_sheet_auto_sync_enabled: bool = True
    google_sheet_sync_interval_seconds: int = 15
    dashboard_refresh_seconds: int = 2

    # Microsoft Excel Online / Local Workbook (Disabled by default when Google Sheet is primary)
    excel_sync_enabled: bool = False
    excel_local_file_path: str = "data/WA-SmartLead-Leads.xlsx"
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
    def google_sheet_url(self) -> str:
        sid = (self.google_sheet_id or "").strip()
        if not sid:
            return ""
        return f"https://docs.google.com/spreadsheets/d/{sid}/edit?gid=0#gid=0"

    @property
    def effective_sheet_sync_interval(self) -> int:
        val = int(self.google_sheet_sync_interval_seconds or 15)
        return max(5, min(30, val))

    @property
    def effective_dashboard_refresh_seconds(self) -> int:
        val = int(self.dashboard_refresh_seconds or 2)
        return max(2, min(30, val))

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
    n8n_public_url: str = ""
    n8n_webhook_secret: str = ""
    freemodel_execution_mode: str = "native"
    freemodel_workflow_id: str = "w0my9y5851b07p4pul"
    freemodel_base_url: str = "https://hooks.freemodel.in/v1"
    freemodel_api_key: str = ""

    # Auth
    jwt_secret: str = "dev-insecure-secret-change-in-production"
    jwt_expire_hours: int = 24
    owner_email: str = "owner@omission.in"
    owner_password_hash: str = _DEFAULT_OWNER_PASSWORD_HASH
    owner_password: str = ""

    # Hybrid reply rules & safety limits
    # MVP default: observe_only_mode=True (manual WhatsApp chat remains manual; zero AI sending)
    observe_only_mode: bool = True
    manual_chat_only: bool = True
    analysis_debounce_seconds: int = 0
    auto_send_enabled: bool = False
    auto_send_threshold: float = 0.8
    human_pause_hours: int = 12
    auto_reply_hourly_cap: int = 3
    customer_window_hours: int = 24

    # App settings
    cors_origins: str = (
        "http://localhost:8501,"
        "http://127.0.0.1:8501,"
        "https://whatsapp-integration-smartlead-ai-xssawraebdfw7dhkyc7bgi.streamlit.app,"
        "https://whatsapp-integration-smartlead-ai-ec94tukzrjmxvtwrqexbtj.streamlit.app"
    )
    log_level: str = "INFO"
    local_demo_mode: bool = False

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
