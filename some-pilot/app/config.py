from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "SoMe-maskinen"
    app_env: str = "development"
    app_timezone: str = "Europe/Copenhagen"
    # Release spacing (app/pipeline/release_slots.py): local times, comma-separated.
    release_long_slots: str = "17:00"
    release_short_slots: str = "12:00,20:00"
    app_secret_key: str = ""
    database_url: str = "sqlite:///./data/some.db"
    data_dir: Path = Path("./data")
    model_cache_dir: Path = Path("./models")
    dry_run: bool = True
    publish_enabled: bool = False
    paid_jobs_enabled: bool = False
    monthly_ai_budget_dkk: float = Field(default=50, gt=0)
    max_job_ai_cost_dkk: float = Field(default=5, gt=0)
    worker_concurrency: int = Field(default=1, ge=1, le=1)
    worker_poll_seconds: float = 2.0
    render_max_seconds: int = 600
    download_max_bytes: int = 200_000_000
    download_timeout_seconds: int = 20
    anthropic_api_key: str = ""
    claude_model_text: str = "claude-sonnet-5-5"
    claude_model_research: str = "claude-haiku-5-5"
    claude_model_vision: str = ""
    claude_input_dkk_per_million: float = Field(default=0, ge=0)
    claude_output_dkk_per_million: float = Field(default=0, ge=0)
    claude_research_input_dkk_per_million: float = Field(default=0, ge=0)
    claude_research_output_dkk_per_million: float = Field(default=0, ge=0)
    dashscope_api_key: str = ""
    qwen_workspace_id: str = ""
    qwen_model_vision: str = "qwen3.8-max"
    qwen_input_dkk_per_million: float = Field(default=0, ge=0)
    qwen_output_dkk_per_million: float = Field(default=0, ge=0)
    youtube_api_key: str = ""
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_config_id: str = ""
    meta_access_token: str = ""
    meta_instagram_account_id: str = ""
    meta_page_id: str = ""
    meta_page_access_token: str = ""
    meta_graph_version: str = ""
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_access_token: str = ""
    tiktok_open_id: str = ""
    tiktok_direct_post_enabled: bool = False
    tiktok_direct_post_reviewed: bool = False
    tiktok_direct_post_consent_confirmed: bool = False
    public_base_url: str = ""
    signed_media_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    secure_cookies: bool = False
    session_ttl_minutes: int = 120
    backup_key: str = ""
    alert_webhook_url: str = ""
    alert_smtp_host: str = ""
    alert_smtp_port: int = 587
    alert_smtp_user: str = ""
    alert_smtp_password: str = ""
    alert_email_from: str = ""
    alert_email_to: str = ""
    alert_repeat_hours: int = Field(default=6, ge=1, le=72)
    offsite_webdav_url: str = ""
    offsite_username: str = ""
    offsite_password: str = ""
    igdb_client_id: str = ""
    igdb_client_secret: str = ""
    igdb_terms_confirmed: bool = False
    public_dashboard_url: str = ""
    require_totp: bool = False
    server_monthly_cost_dkk: float = Field(default=176.94, ge=0)
    expected_monthly_api_dkk: float = Field(default=6.51, ge=0)
    # Production narration is always ElevenLabs. Kokoro af_bella is creatively rejected and only
    # used by old technical demo flows; approval refuses any video voiced with it.
    voice_provider: str = "elevenlabs"
    demo_voice_provider: str = "kokoro"
    demo_voice_preset: str = "af_bella"
    voice_speed: float = 1.08
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_gaming_voice_id: str = ""
    elevenlabs_ai_voice_id: str = ""
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    elevenlabs_voice_rights_confirmed: bool = False
    elevenlabs_cost_per_1000_chars_dkk: float = Field(default=0, ge=0)
    elevenlabs_pricing_verified_at: str = ""

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.model_cache_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
