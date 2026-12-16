from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import random
import time

from app.bot_api import TelegramApiError, TelegramBotClient
from app.services.integration_route import MESSAGES
from app.config import Settings
from app.db import SessionLocal
from app.telegram_handler import TelegramUpdateHandler

logger = logging.getLogger(__name__)

ALLOWED_UPDATES = [
    "message",
    "edited_message",
    "callback_query",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
    "business_connection",
]


@dataclass
class PollStatus:
    state: str = "starting"
    last_ok: float | None = None
    failures: int = 0
    retry_at: float = 0
    processed: int = 0

    def snapshot(self, timeout: int) -> dict:
        now = time.monotonic()
        age = None if self.last_ok is None else max(0, int(now - self.last_ok))
        status = self.state
        if status == "online" and age is not None and age > timeout + 30:
            status = "stale"
        return dict(state=status, **({"message": MESSAGES[status]} if status in MESSAGES else {}),
                    last_ok_seconds=age, failures=self.failures,
                    retry_in_seconds=max(0, int(self.retry_at - now + .99)), processed=self.processed)


def retry_delay(base: float, failures: int, code: int | None, retry_after: int | None) -> float:
    initial = min(60.0, max(.001, base))
    delay = min(60.0, initial * 2 ** min(8, max(0, failures - 1)))
    if code in (401, 403, 409):
        delay = max(delay, 30)
    # Jitter reconnects, but never shorten Telegram's flood-control deadline.
    return max(delay * random.uniform(.85, 1.15), float(min(86400, retry_after or 0)))


async def telegram_polling_loop(
    settings: Settings,
    bot_client: TelegramBotClient | None,
    update_handler: TelegramUpdateHandler,
    stop_event: asyncio.Event,
    status: PollStatus | None = None,
    *,
    stop_on_conflict: bool = False,
    after_batch=None,
) -> None:
    status = status or PollStatus()
    if not bot_client:
        if status.state in MESSAGES:
            logger.error("Telegram: %s", MESSAGES[status.state])
            return
        status.state = "unconfigured"
        logger.warning("Polling requested but BOT_TOKEN is empty")
        return

    # A standby must never delete the live webhook. Switching mode is a
    # one-off operator action, not an automatic side effect of every restart.
    offset: int | None = None
    try:
        if getattr(settings, "polling_drop_pending_updates", False):
            logger.warning("Ignoring POLLING_DROP_PENDING_UPDATES: startup never discards updates")
        while not stop_event.is_set():
            handling = False
            try:
                updates = await bot_client.get_updates(
                    offset=offset,
                    timeout=settings.polling_request_timeout_sec,
                    allowed_updates=ALLOWED_UPDATES,
                )
                for update in updates:
                    if stop_event.is_set():
                        return
                    update_id = update.get("update_id") if isinstance(update, dict) else None
                    if type(update_id) is not int or update_id < 0:
                        raise ValueError("Invalid Telegram update ID")
                    if offset is not None and update_id < offset:
                        continue
                    handling = True
                    async with SessionLocal() as session:
                        await update_handler.handle_update(session, update)
                    # Do not acknowledge an update until session cleanup succeeded.
                    offset = update_id + 1
                    status.processed += 1
                    handling = False
                if after_batch is not None and not stop_event.is_set():
                    handling = True
                    await after_batch(len(updates))
                    handling = False
                status.state = "online"
                status.last_ok = time.monotonic()
                status.retry_at = 0
                status.failures = 0
            except Exception as exc:
                code = wait = None
                if isinstance(exc, TelegramApiError):
                    code = exc.error_code or exc.status_code
                    wait = exc.retry_after
                status.failures += 1
                status.state = ("rate_limited" if code == 429 else "handler_error" if handling else
                                "conflict" if code == 409 else "unauthorized" if code in (401, 403) else "retrying")
                if isinstance(exc, TelegramApiError) and exc.route_error in MESSAGES:
                    status.state = exc.route_error
                if stop_on_conflict and status.state in {"conflict", "unauthorized"}:
                    # Do not keep kicking a second consumer off getUpdates, or
                    # keep trying a revoked token. No offset or webhook change.
                    status.retry_at = 0
                    logger.error("Polling halted (%s); operator review required", status.state)
                    return
                delay = retry_delay(settings.polling_retry_delay_sec, status.failures, code, wait)
                status.retry_at = time.monotonic() + delay
                logger.warning("Telegram %s (%s); retry in %.1fs", MESSAGES.get(status.state, status.state),
                               type(exc).__name__, delay)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
    finally:
        if not (stop_on_conflict and status.state in {"conflict", "unauthorized"}):
            status.state = "stopped" if stop_event.is_set() else "interrupted"
