from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.enums import SourceType


class HeartbeatPayload(BaseModel):
    native_update_capabilities: dict[str, Any] | None = None
    source_name: str = Field(min_length=1, max_length=128)
    source_type: SourceType = SourceType.PC_AGENT
    metrics: dict[str, Any] = Field(default_factory=dict)
    now_playing: str | None = None
    music_player: dict[str, Any] | None = None
    music_storage: dict[str, Any] | None = None
    active_app: str | None = None
    activity: dict[str, Any] = Field(default_factory=dict)
    processes: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    discord: dict[str, Any] | None = None
    agent_version: str = Field(default="0.0.0", max_length=32)
    agent_revision: str = Field(default="", max_length=128)
    agent_distribution: str = Field(default="source", max_length=32)
    command_results: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    archive_cursor: int = Field(default=0, ge=0)
    archive_status: dict[str, Any] = Field(default_factory=dict)
    last_error: str = Field(default="", max_length=1000)
    last_error_at: str = Field(default="", max_length=64)
    server_version_seen: str = Field(default="", max_length=32)
    system: dict[str, Any] = Field(default_factory=dict)
    e2e_public_jwk: dict[str, Any] | None = None


class StatusAgentMetrics(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    battery_percent: float | None = Field(default=None, ge=0, le=100)
    battery_temperature_c: float | None = None
    thermal_state: Literal["nominal", "fair", "serious", "critical"] | None = None


class MonitorMetrics(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    cpu_percent: float | None = Field(default=None, ge=0, le=100)
    ram_used_percent: float | None = Field(default=None, ge=0, le=100)
    disk_used_percent: float | None = Field(default=None, ge=0, le=100)
    uptime_seconds: int | None = Field(default=None, ge=0, le=2**44)


def status_only_heartbeat(payload: HeartbeatPayload) -> HeartbeatPayload:
    """Copy only the telemetry fields supported by the foreground status clients."""
    if payload.source_type == SourceType.SERVER_AGENT and payload.tags == ["linux-server"]:
        return HeartbeatPayload(source_type=SourceType.SERVER_AGENT, source_name=payload.source_name,
            agent_distribution="status-only", tags=payload.tags,
            metrics=MonitorMetrics.model_validate(payload.metrics).model_dump(exclude_none=True))
    if payload.source_type != SourceType.CUSTOM or payload.tags not in (["android"], ["macos"], ["linux"]):
        raise ValueError("Invalid status agent platform")
    metrics = StatusAgentMetrics.model_validate(payload.metrics).model_dump(exclude_none=True)
    if ("thermal_state" in metrics and payload.tags != ["macos"]) or (
        "battery_temperature_c" in metrics and payload.tags != ["android"]
    ):
        raise ValueError("Unsupported metric for this platform")
    return HeartbeatPayload(
        source_name=payload.source_name, source_type=SourceType.CUSTOM,
        agent_distribution="status-only", tags=payload.tags, metrics=metrics,
    )


class HeartbeatResponse(BaseModel):
    ok: bool = True
    source_name: str
    recovered: bool = False
    new_source: bool = False
    server_time: datetime
    server_version: str = "0.11.0"
    update: dict[str, Any] | None = None
    installer_update: dict[str, Any] | None = None
    commands: list[dict[str, Any]] = Field(default_factory=list)
    archive_enabled: bool = False
    archive_events: list[dict[str, Any]] = Field(default_factory=list)


class AgentPairClaimPayload(BaseModel):
    status_only: bool = False
    pair_code: str = Field(min_length=4, max_length=64)
    source_name: str | None = Field(default=None, min_length=1, max_length=128)
    source_type: SourceType = SourceType.PC_AGENT
    e2e_public_jwk: dict[str, Any] | None = None


class AgentPairClaimResponse(BaseModel):
    status_only: bool = False
    ok: bool = True
    source_name: str
    source_type: SourceType
    agent_api_key: str
    issued_at: datetime
    owner_e2e_public_jwk: dict[str, Any] | None = None


class ExternalNowPlayingPayload(BaseModel):
    text: str = Field(default="", max_length=512)
    source: str = Field(default="iphone", min_length=1, max_length=32)
    artist: str = Field(default="", max_length=256)
    title: str = Field(default="", max_length=256)
    track: str = Field(default="", max_length=256)
