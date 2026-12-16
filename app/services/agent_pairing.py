import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import SourceType
from app.models import AgentCredential, AgentPairCode, HeartbeatSource

PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# Shared heartbeat key. Deprecated: new agents receive an issued ag_ key.
DEFAULT_AGENT_API_KEY = "change-me-agent-key"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_pair_code(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())


def _format_pair_code(normalized: str) -> str:
    if len(normalized) <= 4:
        return normalized
    chunks = [normalized[i : i + 4] for i in range(0, len(normalized), 4)]
    return "-".join(chunks)


def normalize_e2e_public_jwk(value: object) -> dict[str, str] | None:
    if value in (None, "", {}):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise PairingError("Invalid E2E public key") from exc
    if not isinstance(value, dict):
        raise PairingError("Invalid E2E public key")
    if value.get("kty") != "EC" or value.get("crv") != "P-256":
        raise PairingError("Invalid E2E public key")
    x = str(value.get("x") or "").strip()
    y = str(value.get("y") or "").strip()
    if not x or not y or value.get("d"):
        raise PairingError("Invalid E2E public key")
    return {"kty": "EC", "crv": "P-256", "x": x, "y": y}


def dump_e2e_public_jwk(value: object) -> str | None:
    cleaned = normalize_e2e_public_jwk(value)
    if cleaned is None:
        return None
    return json.dumps(cleaned, separators=(",", ":"), sort_keys=True)


def normalize_source_name(raw: str | None, fallback: str = "pc-agent") -> str:
    cleaned = " ".join((raw or "").strip().split())
    if not cleaned:
        cleaned = fallback
    return cleaned[:128]


def _generate_pair_code(length: int = 8) -> str:
    normalized_length = max(6, min(24, int(length)))
    raw = "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(normalized_length))
    return _format_pair_code(raw)


def generate_agent_api_key() -> str:
    return f"ag_{secrets.token_urlsafe(24)}"


def _key_hint(api_key: str) -> str:
    if len(api_key) < 10:
        return "hidden"
    return f"{api_key[:4]}...{api_key[-4:]}"


async def _source_name_exists(session: AsyncSession, source_name: str) -> bool:
    heartbeat_exists = await session.scalar(select(HeartbeatSource.id).where(HeartbeatSource.source_name == source_name))
    if heartbeat_exists is not None:
        return True
    credential_exists = await session.scalar(select(AgentCredential.id).where(AgentCredential.source_name == source_name))
    return credential_exists is not None


async def ensure_unique_source_name(session: AsyncSession, source_name: str) -> str:
    base = normalize_source_name(source_name)
    if not await _source_name_exists(session, base):
        return base

    suffix = 2
    while suffix < 1000:
        ending = f"-{suffix}"
        candidate = f"{base[: max(1, 128 - len(ending))]}{ending}"
        if not await _source_name_exists(session, candidate):
            return candidate
        suffix += 1
    raise ValueError("Failed to allocate unique source_name for agent")


@dataclass(slots=True)
class PairCodeIssueResult:
    code: str
    expires_at: datetime
    ttl_minutes: int
    owner_e2e_public_jwk: dict[str, str] | None = None


@dataclass(slots=True)
class PairClaimResult:
    source_name: str
    source_type: SourceType
    agent_api_key: str
    issued_at: datetime
    key_hint: str
    owner_e2e_public_jwk: dict[str, str] | None = None


@dataclass(slots=True)
class AgentAuthResult:
    mode: str  # "global" | "issued"
    source_name: str | None = None
    credential_id: int | None = None
    status_only: bool = False
    source_type: str | None = None


class PairingError(ValueError):
    pass


async def issue_pair_code(
    session: AsyncSession,
    *,
    actor_user_id: int | None,
    ttl_minutes: int = 15,
    code_length: int = 8,
    owner_e2e_public_jwk: object = None,
    server_monitor: bool = False,
) -> PairCodeIssueResult:
    now = _now_utc()
    ttl = max(1, int(ttl_minutes))

    # Keep only the latest active code to simplify operator UX.
    await session.execute(
        update(AgentPairCode)
        .where(AgentPairCode.is_active.is_(True))
        .values(is_active=False, updated_at=now)
    )

    code = ""
    code_hash = ""
    for _ in range(10):
        code = _generate_pair_code(code_length)
        normalized = _normalize_pair_code(code)
        code_hash = _hash_secret(normalized)
        exists = await session.scalar(select(AgentPairCode.id).where(AgentPairCode.code_hash == code_hash))
        if exists is None:
            break
    else:
        raise RuntimeError("Failed to generate pair code")

    expires_at = now + timedelta(minutes=ttl)
    pair = AgentPairCode(
        code_hash=code_hash,
        code_hint=f"****-{_normalize_pair_code(code)[-4:]}",
        is_active=True,
        max_uses=1,
        server_monitor=server_monitor,
        used_count=0,
        created_by_user_id=actor_user_id,
        expires_at=expires_at,
        owner_e2e_public_jwk=dump_e2e_public_jwk(owner_e2e_public_jwk),
    )
    session.add(pair)
    await session.commit()
    return PairCodeIssueResult(
        code=code,
        expires_at=expires_at,
        ttl_minutes=ttl,
        owner_e2e_public_jwk=normalize_e2e_public_jwk(owner_e2e_public_jwk),
    )


async def revoke_active_pair_codes(session: AsyncSession) -> int:
    now = _now_utc()
    rows = list(
        await session.scalars(select(AgentPairCode).where(AgentPairCode.is_active.is_(True)))
    )
    for item in rows:
        item.is_active = False
        item.updated_at = now
    if rows:
        await session.commit()
    return len(rows)


def global_agent_key_active(key: str | None, *, enabled: bool) -> str | None:
    cleaned = (key or "").strip()
    if not enabled or not cleaned or cleaned == DEFAULT_AGENT_API_KEY:
        return None
    return cleaned


def require_explicit_global_agent_key(key: str | None, *, enabled: bool) -> None:
    # An enabled shared key that is still the placeholder must not boot into a 401 oracle.
    if not enabled:
        return
    if global_agent_key_active(key, enabled=True) is None:
        raise RuntimeError("AGENT_API_KEY is empty or still the default; refusing to start")


async def claim_pair_code_and_issue_key(
    session: AsyncSession,
    *,
    pair_code: str,
    source_name: str | None,
    source_type: SourceType,
    e2e_public_jwk: object = None,
    status_only: bool = False,
) -> PairClaimResult:
    if status_only and source_type not in (SourceType.CUSTOM, SourceType.SERVER_AGENT):
        raise PairingError("Unsupported status-only source")
    if status_only and e2e_public_jwk is not None:
        raise PairingError("Status-only devices do not receive data")
    normalized_code = _normalize_pair_code(pair_code)
    if not normalized_code:
        raise PairingError("Pair code is empty")

    now = _now_utc()
    code_hash = _hash_secret(normalized_code)
    candidate_name = normalize_source_name(source_name)
    for _ in range(3):
        # One UPDATE owns the code. A second claim sees rowcount 0.
        claim = await session.execute(
            update(AgentPairCode)
            .where(
                AgentPairCode.code_hash == code_hash,
                AgentPairCode.server_monitor.is_(bool(status_only and source_type == SourceType.SERVER_AGENT)),
                AgentPairCode.is_active.is_(True),
                AgentPairCode.expires_at > now,
                AgentPairCode.used_count < AgentPairCode.max_uses,
            )
            .values(
                used_count=AgentPairCode.used_count + 1,
                is_active=AgentPairCode.used_count + 1 < AgentPairCode.max_uses,
                consumed_at=case(
                    (AgentPairCode.used_count + 1 >= AgentPairCode.max_uses, now),
                    else_=AgentPairCode.consumed_at,
                ),
                updated_at=now,
            )
        )
        if claim.rowcount != 1:
            await session.rollback()
            existing = await session.scalar(select(AgentPairCode).where(AgentPairCode.code_hash == code_hash))
            if existing is not None and existing.used_count >= existing.max_uses:
                raise PairingError("Pair code already used")
            raise PairingError("Pair code is invalid or expired")

        pair = await session.scalar(
            select(AgentPairCode)
            .where(AgentPairCode.code_hash == code_hash)
            .execution_options(populate_existing=True)
        )
        if pair is None:
            await session.rollback()
            raise PairingError("Pair code is invalid or expired")
        unique_source_name = await ensure_unique_source_name(session, candidate_name)
        api_key = generate_agent_api_key()
        credential = AgentCredential(
            source_name=unique_source_name,
            source_type=source_type.value,
            status_only=status_only,
            api_key_hash=_hash_secret(api_key),
            key_hint=_key_hint(api_key),
            is_active=True,
            created_by_user_id=pair.created_by_user_id,
            issued_at=now,
            e2e_public_jwk=dump_e2e_public_jwk(e2e_public_jwk),
        )
        session.add(credential)
        if status_only:
            # Make the new credential visible for revocation before its first heartbeat.
            session.add(HeartbeatSource(
                source_name=unique_source_name,
                source_type=source_type.value,
                is_online=False,
                last_seen_at=now,
                last_payload={"agent_distribution": "status-only"},
            ))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            continue
        return PairClaimResult(
            source_name=unique_source_name,
            source_type=source_type,
            agent_api_key=api_key,
            issued_at=now,
            key_hint=credential.key_hint,
            owner_e2e_public_jwk=normalize_e2e_public_jwk(pair.owner_e2e_public_jwk),
        )
    raise PairingError("Pair code is invalid or expired")


async def authenticate_agent_api_key(
    session: AsyncSession,
    *,
    api_key: str | None,
    global_agent_api_key: str,
    global_key_enabled: bool = False,
    allow_status_only: bool = False,
) -> AgentAuthResult | None:
    key = (api_key or "").strip()
    if not key:
        return None

    active_global = global_agent_key_active(global_agent_api_key, enabled=global_key_enabled)
    if active_global is not None and hmac.compare_digest(key, active_global):
        return AgentAuthResult(mode="global")

    credential = await session.scalar(
        select(AgentCredential).where(
            AgentCredential.api_key_hash == _hash_secret(key),
            AgentCredential.is_active.is_(True),
        )
    )
    if credential is None or (credential.status_only and not allow_status_only):
        return None

    credential.last_used_at = _now_utc()
    await session.commit()
    return AgentAuthResult(
        mode="issued", source_name=credential.source_name, credential_id=credential.id, status_only=credential.status_only,
        source_type=credential.source_type,
    )
