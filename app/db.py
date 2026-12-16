from collections.abc import AsyncIterator

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

settings = get_settings()
engine = create_async_engine(settings.database_url, echo=False)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


def register_models() -> None:
    """Keep live startup and offline recovery on the same metadata registry."""
    import app.models  # noqa: F401
    import app.inbox_models  # noqa: F401
    import app.music_models  # noqa: F401
    import app.native_models  # noqa: F401
    import app.pwa_models  # noqa: F401
    import app.music_playback_models  # noqa: F401
    import app.music_storage_models  # noqa: F401
    import app.music_curation_models  # noqa: F401
    import app.transcription_models  # noqa: F401


async def init_db() -> None:
    register_models()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(_apply_runtime_migrations)


def _column_is_unique(inspector, table: str, column: str) -> bool:
    try:
        constraints = inspector.get_unique_constraints(table)
    except NotImplementedError:
        constraints = []
    for item in constraints:
        if column in (item.get("column_names") or []):
            return True
    for item in inspector.get_indexes(table):
        if item.get("unique") and column in (item.get("column_names") or []):
            return True
    return False


def _ensure_unique_column(connection, inspector, table: str, column: str, index_name: str) -> None:
    if _column_is_unique(inspector, table, column):
        return
    connection.execute(text(f"CREATE UNIQUE INDEX {index_name} ON {table} ({column})"))


def _apply_runtime_migrations(connection) -> None:
    inspector = inspect(connection)
    datetime_type = "TIMESTAMP WITH TIME ZONE" if connection.dialect.name == "postgresql" else "DATETIME"
    tables = set(inspector.get_table_names())
    if "inbox_versions" in tables:
        if "notice_state" not in {row["name"] for row in inspector.get_columns("inbox_versions")}:
            connection.execute(text("ALTER TABLE inbox_versions ADD COLUMN notice_state VARCHAR(16) NOT NULL DEFAULT ''"))
    if "inbox_preferences" in tables:
        prefs = {row["name"] for row in inspector.get_columns("inbox_preferences")}
        if "notice_mode" not in prefs:
            connection.execute(text("ALTER TABLE inbox_preferences ADD COLUMN notice_mode VARCHAR(12) NOT NULL DEFAULT 'auto'"))
        if "notice_retry_at" not in prefs:
            connection.execute(text("ALTER TABLE inbox_preferences ADD COLUMN notice_retry_at BIGINT NOT NULL DEFAULT 0"))
        if "notice_format" not in prefs:
            connection.execute(text("ALTER TABLE inbox_preferences ADD COLUMN notice_format VARCHAR(12) NOT NULL DEFAULT 'auto'"))
        for field in ("link_requested_by", "link_nonce", "link_deadline", "linked_to"):
            if field not in prefs:
                connection.execute(text(f"ALTER TABLE inbox_preferences ADD COLUMN {field} BIGINT NOT NULL DEFAULT 0"))
    if "inbox_messages" in tables:
        if "peer_username" not in {row["name"] for row in inspector.get_columns("inbox_messages")}:
            connection.execute(text("ALTER TABLE inbox_messages ADD COLUMN peer_username VARCHAR(32)"))
    if "message_logs" in tables:
        msg_columns = {item["name"] for item in inspector.get_columns("message_logs")}
        if "business_connection_id" not in msg_columns:
            connection.execute(text("ALTER TABLE message_logs ADD COLUMN business_connection_id VARCHAR(128)"))
            index_names = {item["name"] for item in inspector.get_indexes("message_logs")}
            if "ix_message_logs_business_connection_id" not in index_names:
                connection.execute(text("CREATE INDEX ix_message_logs_business_connection_id ON message_logs (business_connection_id)"))
    if "media_assets" in tables:
        media_columns = {item["name"] for item in inspector.get_columns("media_assets")}
        if "archive_allowed" not in media_columns:
            connection.execute(text("ALTER TABLE media_assets ADD COLUMN archive_allowed BOOLEAN NOT NULL DEFAULT FALSE"))
            connection.execute(
                text(
                    "UPDATE media_assets SET archive_allowed = TRUE "
                    "WHERE telegram_file_path IS NOT NULL OR local_path IS NOT NULL"
                )
            )
    if "agent_commands" in tables:
        command_columns = {item["name"] for item in inspector.get_columns("agent_commands")}
        if "not_before_at" not in command_columns:
            connection.execute(text(f"ALTER TABLE agent_commands ADD COLUMN not_before_at {datetime_type}"))
        if "idempotency_key" not in command_columns:
            connection.execute(text("ALTER TABLE agent_commands ADD COLUMN idempotency_key VARCHAR(64)"))
        if "attempt_count" not in command_columns:
            connection.execute(text("ALTER TABLE agent_commands ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0"))
        index_names = {item["name"] for item in inspector.get_indexes("agent_commands")}
        unique_names = {item.get("name") for item in inspector.get_unique_constraints("agent_commands")}
        if "ix_agent_commands_source_status_id" not in index_names:
            connection.execute(text(
                "CREATE INDEX ix_agent_commands_source_status_id ON agent_commands (source_name, status, id)"
            ))
        if "uq_agent_commands_idempotency_key" not in index_names | unique_names:
            connection.execute(text(
                "CREATE UNIQUE INDEX uq_agent_commands_idempotency_key ON agent_commands (idempotency_key)"
            ))
    if "agent_pair_codes" in tables:
        pair_columns = {item["name"] for item in inspector.get_columns("agent_pair_codes")}
        if "server_monitor" not in pair_columns:
            connection.execute(text("ALTER TABLE agent_pair_codes ADD COLUMN server_monitor BOOLEAN NOT NULL DEFAULT FALSE"))
        if "owner_e2e_public_jwk" not in pair_columns:
            connection.execute(text("ALTER TABLE agent_pair_codes ADD COLUMN owner_e2e_public_jwk TEXT"))
    if "agent_credentials" in tables:
        cred_columns = {item["name"] for item in inspector.get_columns("agent_credentials")}
        if "status_only" not in cred_columns:
            connection.execute(text("ALTER TABLE agent_credentials ADD COLUMN status_only BOOLEAN NOT NULL DEFAULT FALSE"))
        if "e2e_public_jwk" not in cred_columns:
            connection.execute(text("ALTER TABLE agent_credentials ADD COLUMN e2e_public_jwk TEXT"))
        _ensure_unique_column(connection, inspector, "agent_credentials", "api_key_hash", "uq_agent_credentials_api_key_hash")
        _ensure_unique_column(connection, inspector, "agent_credentials", "source_name", "uq_agent_credentials_source_name")
    if "heartbeat_sources" in tables:
        _ensure_unique_column(connection, inspector, "heartbeat_sources", "source_name", "uq_heartbeat_sources_source_name")
    if "app_config" not in tables:
        return

    columns = {item["name"] for item in inspector.get_columns("app_config")}
    migration_sql: list[str] = []

    if "away_mode_enabled" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_mode_enabled BOOLEAN NOT NULL DEFAULT FALSE")
    if "away_mode_message" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_mode_message TEXT")
    if "quiet_hours_start_minute" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN quiet_hours_start_minute INTEGER")
    if "quiet_hours_end_minute" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN quiet_hours_end_minute INTEGER")
    if "away_until_at" not in columns:
        migration_sql.append(f"ALTER TABLE app_config ADD COLUMN away_until_at {datetime_type}")
    if "away_schedule_enabled" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_schedule_enabled BOOLEAN NOT NULL DEFAULT FALSE")
    if "away_schedule_start_minute" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_schedule_start_minute INTEGER")
    if "away_schedule_end_minute" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_schedule_end_minute INTEGER")
    if "away_bypass_user_ids" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN away_bypass_user_ids TEXT")
    if "muted_chat_ids" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN muted_chat_ids TEXT")
    if "service_base_url" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN service_base_url TEXT")
    if "iphone_shortcut_url" not in columns:
        migration_sql.append("ALTER TABLE app_config ADD COLUMN iphone_shortcut_url TEXT")

    for statement in migration_sql:
        connection.execute(text(statement))
