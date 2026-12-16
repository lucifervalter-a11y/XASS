from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot_api import TelegramBotClient
from app.enums import MessageEventType, SaveMode
from app.models import AppConfig, MediaAsset, MessageLog, MessageRevision

CREATE_KEYS = ("message", "business_message", "channel_post")
EDIT_KEYS = ("edited_message", "edited_business_message", "edited_channel_post")


def _ts_to_datetime(value: int | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _extract_text(message: dict[str, Any]) -> str | None:
    return message.get("text") or message.get("caption")


def _to_int_or_none(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_message_ids(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    result: list[int] = []
    seen: set[int] = set()
    for item in values:
        parsed = _to_int_or_none(item)
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        result.append(parsed)
    return result


def _extract_reply_to(message: dict[str, Any]) -> int | None:
    reply = message.get("reply_to_message") or {}
    return reply.get("message_id")


def _extract_chat(message: dict[str, Any]) -> tuple[int | None, str, str | None]:
    chat = message.get("chat") or {}
    title = chat.get("title")
    if not title and chat.get("type") == "private":
        title = " ".join(
            str(part).strip()
            for part in (chat.get("first_name"), chat.get("last_name"))
            if str(part or "").strip()
        )
    return chat.get("id"), chat.get("type", "unknown"), title or chat.get("username")


def _extract_user(message: dict[str, Any]) -> tuple[int | None, str | None]:
    user = message.get("from") or {}
    username = user.get("username")
    if not username:
        parts = [user.get("first_name"), user.get("last_name")]
        username = " ".join(part for part in parts if part)
    return user.get("id"), username


def forwarded_from_label(message: dict[str, Any]) -> str:
    origin = message.get("forward_origin")
    if isinstance(origin, dict):
        origin_type = str(origin.get("type") or "")
        if origin_type == "user":
            user = origin.get("sender_user") or {}
            return str(user.get("username") or " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))).strip()
        if origin_type == "hidden_user":
            return str(origin.get("sender_user_name") or "").strip()
        if origin_type in {"chat", "channel"}:
            chat = origin.get("sender_chat") or origin.get("chat") or {}
            return str(chat.get("title") or chat.get("username") or origin.get("author_signature") or "").strip()
    legacy_user = message.get("forward_from") or {}
    if isinstance(legacy_user, dict) and legacy_user:
        return str(legacy_user.get("username") or " ".join(filter(None, (legacy_user.get("first_name"), legacy_user.get("last_name"))))).strip()
    legacy_chat = message.get("forward_from_chat") or {}
    if isinstance(legacy_chat, dict) and legacy_chat:
        return str(legacy_chat.get("title") or legacy_chat.get("username") or "").strip()
    return str(message.get("forward_sender_name") or "").strip()


def _extract_media_items(message: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    if message.get("photo"):
        photo = message["photo"][-1]
        items.append(
            {
                "media_type": "photo",
                "file_id": photo.get("file_id"),
                "file_unique_id": photo.get("file_unique_id"),
                "file_size": photo.get("file_size"),
                "mime_type": "image/jpeg",
            }
        )

    keys = ("video", "document", "voice", "video_note", "audio", "animation", "sticker")
    for key in keys:
        media = message.get(key)
        if not media:
            continue
        mime_type = media.get("mime_type")
        if key == "sticker" and not mime_type:
            mime_type = "video/webm" if media.get("is_video") else "application/x-tgsticker" if media.get("is_animated") else "image/webp"
        items.append(
            {
                "media_type": key,
                "file_id": media.get("file_id"),
                "file_unique_id": media.get("file_unique_id"),
                "file_size": media.get("file_size"),
                "mime_type": mime_type,
            }
        )

    return [item for item in items if item.get("file_id")]


def _is_allowed(save_mode: SaveMode, chat_type: str) -> bool:
    if save_mode == SaveMode.SAVE_OFF:
        return False
    if save_mode == SaveMode.SAVE_PRIVATE_ONLY and chat_type != "private":
        return False
    if save_mode == SaveMode.SAVE_GROUPS_ONLY and chat_type == "private":
        return False
    return True


def _direction(from_user_id: int | None, owner_user_id: int, connection_owner_id: int | None = None) -> str:
    if from_user_id is None:
        return "incoming"
    if owner_user_id and from_user_id == owner_user_id:
        return "outgoing"
    if connection_owner_id is not None and from_user_id == connection_owner_id:
        return "outgoing"
    return "incoming"


async def _get_message_log(
    session: AsyncSession,
    chat_id: int,
    telegram_message_id: int,
) -> MessageLog | None:
    stmt: Select[tuple[MessageLog]] = select(MessageLog).where(
        MessageLog.chat_id == chat_id,
        MessageLog.telegram_message_id == telegram_message_id,
    )
    return await session.scalar(stmt)


async def _next_revision_index(session: AsyncSession, message_id: int) -> int:
    stmt = select(func.count(MessageRevision.id)).where(MessageRevision.message_id == message_id)
    count = await session.scalar(stmt)
    return int(count or 0) + 1


async def _add_revision(
    session: AsyncSession,
    message_id: int,
    event_type: MessageEventType,
    text_content: str | None,
) -> None:
    revision = MessageRevision(
        message_id=message_id,
        revision_index=await _next_revision_index(session, message_id),
        event_type=event_type.value,
        text_content=text_content,
    )
    session.add(revision)


def merge_delete_event(original: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Keep the original message body when Telegram later sends a sparse delete notice."""
    if not isinstance(original, dict) or original.get("message_id") is None:
        return dict(payload)
    kept = dict(original)
    kept["_xass_delete"] = {
        "chat": payload.get("chat"),
        "message_ids": payload.get("message_ids"),
        "business_connection_id": payload.get("business_connection_id"),
    }
    return kept


async def _store_media(
    session: AsyncSession,
    bot_client: TelegramBotClient | None,
    message: MessageLog,
    media_items: list[dict[str, Any]],
    save_mode: SaveMode,
) -> None:
    for media_item in media_items:
        asset = await session.scalar(
            select(MediaAsset).where(
                MediaAsset.message_id == message.id,
                MediaAsset.file_id == media_item["file_id"],
            )
        )
        if asset is None:
            asset = MediaAsset(
                message_id=message.id,
                media_type=media_item["media_type"],
                file_id=media_item["file_id"],
                file_unique_id=media_item.get("file_unique_id"),
                mime_type=media_item.get("mime_type"),
                file_size=media_item.get("file_size"),
            )
            session.add(asset)
            await session.flush()

        if save_mode != SaveMode.SAVE_FULL or not bot_client:
            continue
        asset.archive_allowed = True

        try:
            tg_file = await bot_client.get_file(media_item["file_id"])
            file_path = tg_file.get("file_path")
            if not file_path:
                continue
            asset.telegram_file_path = file_path
            # Media is intentionally not persisted on the VPS. Selected PC
            # agents fetch it directly from Telegram and write to their local
            # archive folder.
            asset.local_path = None
            if tg_file.get("file_size"):
                asset.file_size = tg_file["file_size"]
        except Exception as exc:
            asset.download_error = str(exc)[:250]


async def log_single_message(
    session: AsyncSession,
    *,
    message: dict[str, Any],
    event_type: MessageEventType,
    config: AppConfig,
    owner_user_id: int,
    bot_client: TelegramBotClient | None,
) -> None:
    chat_id, chat_type, chat_title = _extract_chat(message)
    if chat_id is None:
        return
    save_mode = SaveMode(config.save_mode)
    if not _is_allowed(save_mode, chat_type):
        return

    message_id = message.get("message_id")
    if message_id is None:
        return

    from_user_id, from_username = _extract_user(message)
    text_content = _extract_text(message)
    message_date = _ts_to_datetime(message.get("date"))
    edited_at = _ts_to_datetime(message.get("edit_date"))
    reply_to = _extract_reply_to(message)
    business_connection_id = message.get("business_connection_id")
    connection_owner_id: int | None = None
    if business_connection_id:
        from app.models import BusinessConnection
        connection_owner_id = await session.scalar(
            select(BusinessConnection.user_id).where(BusinessConnection.connection_id == business_connection_id)
        )
    direction = _direction(from_user_id, owner_user_id, connection_owner_id)
    media_items = _extract_media_items(message)

    existing = await _get_message_log(session, chat_id=chat_id, telegram_message_id=message_id)
    if existing is not None and existing.business_connection_id != business_connection_id:
        # This legacy table cannot represent a collision across business owners.
        # Never attach someone else's text or file to an existing row.
        return
    if existing is None:
        existing = MessageLog(
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            telegram_message_id=message_id,
            from_user_id=from_user_id,
            from_username=from_username,
            direction=direction,
            reply_to_message_id=reply_to,
            message_date=message_date,
            edited_at=edited_at,
            text_content=text_content,
            raw_event=message,
            tags="business" if business_connection_id else None,
            business_connection_id=business_connection_id,
        )
        session.add(existing)
        await session.flush()
        await _add_revision(session, existing.id, MessageEventType.CREATE, text_content)
    else:
        existing.chat_type = chat_type
        existing.chat_title = chat_title
        existing.from_user_id = from_user_id
        existing.from_username = from_username
        existing.direction = direction
        existing.reply_to_message_id = reply_to
        if existing.deleted:
            deleted_payload = (existing.raw_event or {}).get("_xass_delete", existing.raw_event or {})
            existing.raw_event = merge_delete_event(message, deleted_payload)
            if existing.tags == "delete_tombstone":
                existing.tags = "business" if business_connection_id else None
                existing.text_content = text_content
                await _add_revision(session, existing.id, event_type, text_content)
        else:
            existing.raw_event = message
        if message_date:
            existing.message_date = message_date
        if edited_at:
            existing.edited_at = edited_at

        if business_connection_id and not getattr(existing, "business_connection_id", None):
            existing.business_connection_id = business_connection_id

        if event_type == MessageEventType.EDIT and text_content != existing.text_content:
            existing.text_content = text_content
            await _add_revision(session, existing.id, MessageEventType.EDIT, text_content)

    if media_items:
        await _store_media(session, bot_client, existing, media_items, save_mode)


async def _mark_deleted_message(
    session: AsyncSession,
    *,
    chat_id: int,
    chat_type: str,
    chat_title: str | None,
    message_id: int,
    payload: dict[str, Any],
    save_mode: SaveMode,
) -> None:
    message_log = await _get_message_log(session, chat_id=chat_id, telegram_message_id=message_id)
    now = datetime.now(timezone.utc)
    if message_log is None:
        if not _is_allowed(save_mode, chat_type):
            return
        # Keep a tombstone entry when delete event arrives before create event.
        b_id = payload.get("business_connection_id")
        tombstone = MessageLog(
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            telegram_message_id=message_id,
            from_user_id=None,
            from_username=None,
            direction="incoming",
            reply_to_message_id=None,
            message_date=now,
            edited_at=None,
            text_content=None,
            tags="delete_tombstone",
            deleted=True,
            deleted_at=now,
            raw_event=payload,
            business_connection_id=b_id,
        )
        session.add(tombstone)
        await session.flush()
        await _add_revision(session, tombstone.id, MessageEventType.DELETE, None)
        return

    b_id = payload.get("business_connection_id")
    if message_log.business_connection_id != b_id and payload.get("source") != "internal_delete_mark":
        return
    was_deleted = bool(message_log.deleted)
    message_log.deleted = True
    if not was_deleted:
        message_log.deleted_at = now
    message_log.raw_event = merge_delete_event(message_log.raw_event, payload)
    if not was_deleted:
        await _add_revision(session, message_log.id, MessageEventType.DELETE, message_log.text_content)


async def mark_single_deleted_message(
    session: AsyncSession,
    *,
    chat_id: int,
    message_id: int,
    chat_type: str = "unknown",
    chat_title: str | None = None,
    payload: dict[str, Any] | None = None,
    save_mode: SaveMode | str = SaveMode.SAVE_BASIC,
) -> None:
    mode = SaveMode(save_mode) if isinstance(save_mode, str) else save_mode
    await _mark_deleted_message(
        session,
        chat_id=chat_id,
        chat_type=chat_type or "unknown",
        chat_title=chat_title,
        message_id=message_id,
        payload=payload or {"source": "internal_delete_mark"},
        save_mode=mode,
    )


async def mark_deleted_messages(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    save_mode: SaveMode,
) -> None:
    chat = payload.get("chat") or {}
    chat_id = _to_int_or_none(chat.get("id") or payload.get("chat_id"))
    chat_type = str(chat.get("type") or "unknown")
    chat_title = chat.get("title") or chat.get("username")
    message_ids = _normalize_message_ids(payload.get("message_ids"))
    if chat_id is None or not message_ids:
        return

    for message_id in message_ids:
        await _mark_deleted_message(
            session,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            message_id=message_id,
            payload=payload,
            save_mode=save_mode,
        )


def _reaction_text(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    reaction_type = str(item.get("type") or "")
    if reaction_type == "emoji":
        return str(item.get("emoji") or "")[:32]
    if reaction_type == "custom_emoji":
        return f"custom:{str(item.get('custom_emoji_id') or '')[:64]}"
    if reaction_type == "paid":
        return "⭐"
    return reaction_type[:32]


async def store_message_reaction(session: AsyncSession, payload: dict[str, Any]) -> None:
    chat = payload.get("chat") if isinstance(payload.get("chat"), dict) else {}
    chat_id = _to_int_or_none(chat.get("id"))
    message_id = _to_int_or_none(payload.get("message_id"))
    if chat_id is None or message_id is None:
        return
    message = await _get_message_log(session, chat_id, message_id)
    if message is None:
        return
    actor = payload.get("user") if isinstance(payload.get("user"), dict) else payload.get("actor_chat") or {}
    actor_id = str(actor.get("id") or actor.get("username") or actor.get("title") or "unknown")
    reactions = [_reaction_text(item) for item in payload.get("new_reaction") or []]
    reactions = [item for item in reactions if item]
    raw_event = dict(message.raw_event) if isinstance(message.raw_event, dict) else {}
    history = list(raw_event.get("_xass_reaction_events") or [])[-99:]
    history.append(
        {
            "actor": actor_id[:128],
            "reactions": reactions,
            "date": _ts_to_datetime(payload.get("date")).isoformat()
            if payload.get("date")
            else datetime.now(timezone.utc).isoformat(),
        }
    )
    current_by_actor: dict[str, list[str]] = {}
    for event in history:
        if isinstance(event, dict):
            current_by_actor[str(event.get("actor") or "unknown")] = [
                str(item) for item in event.get("reactions") or []
            ]
    raw_event["_xass_reaction_events"] = history
    raw_event["_xass_reactions"] = [
        {"actor": key, "reaction": reaction}
        for key, values in current_by_actor.items()
        for reaction in values
    ]
    message.raw_event = raw_event


async def handle_update_logging(
    session: AsyncSession,
    update: dict[str, Any],
    *,
    config: AppConfig,
    owner_user_id: int,
    bot_client: TelegramBotClient | None,
) -> None:
    for key in CREATE_KEYS:
        message = update.get(key)
        if message:
            await log_single_message(
                session,
                message=message,
                event_type=MessageEventType.CREATE,
                config=config,
                owner_user_id=owner_user_id,
                bot_client=bot_client,
            )

    for key in EDIT_KEYS:
        message = update.get(key)
        if message:
            await log_single_message(
                session,
                message=message,
                event_type=MessageEventType.EDIT,
                config=config,
                owner_user_id=owner_user_id,
                bot_client=bot_client,
            )

    deleted_payload = update.get("deleted_business_messages")
    if deleted_payload:
        save_mode = SaveMode(config.save_mode)
        if save_mode != SaveMode.SAVE_OFF:
            await mark_deleted_messages(session, deleted_payload, save_mode=save_mode)

    reaction_payload = update.get("message_reaction")
    if isinstance(reaction_payload, dict):
        await store_message_reaction(session, reaction_payload)

    await session.commit()
