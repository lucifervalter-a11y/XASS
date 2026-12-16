from functools import lru_cache
from typing import Annotated, Any

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _parse_csv_int(value: Any) -> list[int]:
    if value is None:
        return []
    if isinstance(value, list):
        return [int(item) for item in value if str(item).strip()]
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
        return [int(item) for item in items if item]
    return []


def _parse_csv_str(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = ""
    # Tokenless, third-party Mini App verification for the separate NAS web service.
    telegram_mini_bot_id: int = 0
    telegram_worker_status: str = ""
    xass_telegram_proxy: str = Field("", repr=False, exclude=True)
    xass_telegram_proxy_auth_file: str = Field("", repr=False, exclude=True)
    owner_user_id: int = 0
    authorized_user_ids: Annotated[list[int], NoDecode] = []
    admin_user_ids: Annotated[list[int], NoDecode] = []
    # Discord application verification key (not the bot token).
    discord_public_key: str = ""
    discord_listen_url: str = ""

    database_url: str = "sqlite+aiosqlite:///./data/serverredus.db"
    media_root: str = "./data/media"
    music_root: str = "./data/music-library"
    music_max_upload_bytes: int = Field(default=128 * 1024 * 1024, gt=0, le=256 * 1024 * 1024)
    music_max_archive_upload_bytes: int = Field(default=512 * 1024 * 1024, gt=0, le=1024 * 1024 * 1024)
    music_min_free_bytes: int = Field(default=512 * 1024 * 1024, ge=0)
    export_root: str = "./data/exports"
    profile_json_path: str = "./data/profile.json"
    profile_backups_dir: str = "./data/backups"
    profile_audit_log_path: str = "./data/audit.log"
    profile_public_url: str = ""
    profile_avatars_dir: str = "./data/avatars"
    conversation_avatar_cache_dir: str = "./data/conversation_avatars"
    conversation_avatar_cache_ttl_hours: int = 168
    conversation_avatar_failure_ttl_seconds: int = 300
    conversation_avatar_fetch_timeout_seconds: float = 2.5
    conversation_avatar_max_bytes: int = 3 * 1024 * 1024
    projects_json_path: str = "./data/projects.json"
    site_config_json_path: str = "./data/site_config.json"
    quotes_json_path: str = "./data/quotes.json"
    scenarios_json_path: str = "./data/scenarios.json"
    rules_json_path: str = "./data/rules.json"
    projects_backups_dir: str = "./data/backups/projects"
    projects_audit_log_path: str = "./data/projects_audit.log"
    projects_assets_dir: str = "./assets/projects"
    backgrounds_assets_dir: str = "./assets/backgrounds"
    now_playing_source_default: str = "pc_agent"
    iphone_now_playing_api_key: str = ""
    iphone_now_playing_stale_minutes: int = 180
    vk_user_id: int | None = None
    vk_app_id: int | None = None
    vk_access_token: str = ""
    vk_api_version: str = "5.199"
    vk_now_playing_refresh_minutes: int = 2

    hermes_url: str = Field(
        default="http://127.0.0.1:9119",
        validation_alias=AliasChoices("hermes_url", "hermes_webui_url"),
    )
    hermes_api_key: str = ""
    hermes_enabled: bool = True
    # Separate from Hermes WebUI. Only opt in after provisioning a dedicated
    # chat-only API Server profile without device access or agent tools.
    xass_hermes_chat_enabled: bool = False
    xass_hermes_chat_key: str = Field("", repr=False, exclude=True)
    xass_hermes_chat_key_file: str = Field("", repr=False, exclude=True)
    xass_hermes_chat_socket: str = ""
    xass_hermes_chat_port: int = Field(8642, ge=1, le=65535)
    xass_ollama_enabled: bool = False
    xass_ollama_port: int = Field(11434, ge=1, le=65535)

    telegram_webhook_path: str = "change-me-webhook-path"
    telegram_secret_token: str = ""
    telegram_bot_username: str = ""
    telegram_bot_identity_cache_path: str = "./data/telegram_bot_identity.json"
    pwa_cookie_secure: bool = True
    pwa_session_generation_path: str = "./data/pwa_session_generation"
    pwa_vapid_public_key: str = ""
    pwa_vapid_private_key: str = ""
    pwa_vapid_subject: str = "mailto:admin@localhost"
    setup_api_key: str = "change-me-setup-key"
    # Deprecated. New PCs enroll with a pair code and an issued key.
    # The shared key authenticates only when agent_api_key_enabled is true and the value is not the default.
    agent_api_key: str = "change-me-agent-key"
    agent_api_key_enabled: bool = False
    agent_pair_code_ttl_minutes: int = 15
    agent_pair_code_length: int = 8
    agent_updates_enabled: bool = True
    agent_update_cache_dir: str = "./data/agent_packages"
    agent_installer_path: str = "./data/releases/XASS-Setup.exe"
    agent_installer_metadata_path: str = "./data/releases/XASS-Setup.json"
    agent_installer_fallback_url: str = "https://github.com/lucifervalter-a11y/XASS/releases/download/agent-latest/XASS-Setup.exe"
    agent_workspace_dir: str = "./data/agent_workspace"
    agent_migration_export_dir: str = "./data/migration_exports"
    server_backup_dir: str = "../.xass-backups"
    telegram_management_buttons: bool = False
    agent_screenshot_max_bytes: int = 8 * 1024 * 1024
    agent_file_max_bytes: int = 32 * 1024 * 1024

    notify_chat_id: int | None = None
    monitored_services: Annotated[list[str], NoDecode] = []
    heartbeat_check_interval_sec: int = 30
    use_polling: bool = False
    polling_request_timeout_sec: int = 25
    polling_retry_delay_sec: int = 2
    polling_drop_pending_updates: bool = False
    github_repo: str = ""
    github_token: str = ""
    update_branch: str = "main"
    service_restart_mode: str = "systemd"
    systemd_service_name: str = "serverredus-backend"
    docker_compose_file: str = ""
    docker_compose_service: str = ""
    pm2_process_name: str = ""
    custom_restart_cmd: str = ""
    update_log_path: str = "./data/logs/update.log"
    update_state_path: str = "./data/update_state.json"
    restart_notice_path: str = "./data/restart_notice.json"
    timezone: str = "UTC"
    top_processes_limit: int = 5

    @field_validator("authorized_user_ids", "admin_user_ids", mode="before")
    @classmethod
    def _normalize_int_lists(cls, value: Any) -> list[int]:
        return _parse_csv_int(value)

    @field_validator("owner_user_id", mode="before")
    @classmethod
    def _normalize_owner_user_id(cls, value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, str) and not value.strip():
            return 0
        return int(value)

    @field_validator("notify_chat_id", mode="before")
    @classmethod
    def _normalize_optional_notify_chat(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return int(value)

    @field_validator("vk_user_id", mode="before")
    @classmethod
    def _normalize_optional_vk_user_id(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return int(value)

    @field_validator("vk_app_id", mode="before")
    @classmethod
    def _normalize_optional_vk_app_id(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return int(value)

    @field_validator("monitored_services", mode="before")
    @classmethod
    def _normalize_str_lists(cls, value: Any) -> list[str]:
        return _parse_csv_str(value)

    @field_validator("timezone", mode="before")
    @classmethod
    def _normalize_timezone(cls, value: Any) -> str:
        if value is None:
            return "UTC"
        text = str(value).strip()
        return text or "UTC"

    @field_validator("service_restart_mode", mode="before")
    @classmethod
    def _normalize_restart_mode(cls, value: Any) -> str:
        allowed = {"systemd", "docker_compose", "pm2", "custom", "none"}
        text = str(value or "").strip().lower()
        return text if text in allowed else "systemd"

    @field_validator("update_branch", mode="before")
    @classmethod
    def _normalize_update_branch(cls, value: Any) -> str:
        text = str(value or "").strip()
        return text or "main"

    @field_validator("now_playing_source_default", mode="before")
    @classmethod
    def _normalize_now_playing_source_default(cls, value: Any) -> str:
        allowed = {"pc_agent", "iphone", "vk"}
        text = str(value or "").strip().lower()
        return text if text in allowed else "pc_agent"

    @field_validator("iphone_now_playing_stale_minutes", mode="before")
    @classmethod
    def _normalize_iphone_stale_minutes(cls, value: Any) -> int:
        if value is None:
            return 180
        parsed = int(value)
        return max(5, min(parsed, 1440))

    @field_validator("vk_now_playing_refresh_minutes", mode="before")
    @classmethod
    def _normalize_vk_refresh_minutes(cls, value: Any) -> int:
        if value is None:
            return 2
        parsed = int(value)
        return max(1, min(parsed, 120))

    @field_validator("agent_pair_code_ttl_minutes", mode="before")
    @classmethod
    def _normalize_pair_ttl(cls, value: Any) -> int:
        if value is None:
            return 15
        parsed = int(value)
        return max(1, min(parsed, 240))

    @field_validator("agent_pair_code_length", mode="before")
    @classmethod
    def _normalize_pair_code_length(cls, value: Any) -> int:
        if value is None:
            return 8
        parsed = int(value)
        return max(6, min(parsed, 24))

    @field_validator("hermes_url", mode="before")
    @classmethod
    def _normalize_hermes_url(cls, value: Any) -> str:
        if value is None:
            return "http://127.0.0.1:9119"
        text = str(value).strip().rstrip("/")
        return text or "http://127.0.0.1:9119"

    @field_validator("hermes_api_key", mode="before")
    @classmethod
    def _normalize_hermes_api_key(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("hermes_enabled", mode="before")
    @classmethod
    def _normalize_hermes_enabled(cls, value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "on")
        return bool(value)

    def validate_security(self) -> list[str]:
        """Returns list of security warnings for dangerous default values."""
        warnings: list[str] = []
        if self.setup_api_key.startswith("change-me"):
            warnings.append("SETUP_API_KEY uses the insecure default value — change it before exposing to the internet")
        if self.agent_api_key.startswith("change-me") and self.agent_api_key_enabled:
            warnings.append("AGENT_API_KEY uses the insecure default value while AGENT_API_KEY_ENABLED=true")
        if self.telegram_webhook_path.startswith("change-me"):
            warnings.append("TELEGRAM_WEBHOOK_PATH uses the insecure default value")
        return warnings

    @property
    def all_authorized_user_ids(self) -> set[int]:
        user_ids = {user_id for user_id in self.authorized_user_ids}
        user_ids.update(self.admin_user_ids)
        if self.owner_user_id:
            user_ids.add(self.owner_user_id)
        return user_ids


@lru_cache
def get_settings() -> Settings:
    return Settings()
