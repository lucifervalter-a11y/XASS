"""Only structured, recent, nonsecret status fields from the dedicated poller."""
import json
from datetime import datetime, timezone
from pathlib import Path

COUNTERS = frozenset({
    "processed", "archived", "created", "edited", "deleted", "skipped",
    "menu_ready", "commands_ready", "menu_retries", "notices", "telegram_errors",
    "failures", "live_cards", "summaries", "skip_invalid", "skip_outside_private",
    "skip_mode", "skip_connection", "skip_paused", "skip_before_enable", "skip_restricted",
    "owner_saved", "skip_connection_rejected", "skip_connection_disabled", "skip_connection_identity",
    "owner_binding_confirmed", "owner_check_unavailable",
    "skip_connection_invalid_id", "skip_connection_invalid_reply", "skip_connection_ungranted",
    "skip_duplicate", "skip_no_content", "skip_unchanged", "card_link_rejections",
    "confirmed_notices", "unknown_notices", "refused_notices",
})


def snapshot(filename, *, detailed=False):
    try:
        path = Path(filename)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
            raise ValueError
        data = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(data["time_utc"])
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if data.get("service") != "XASS Telegram" or not -10 <= age <= 150:
            raise ValueError
        state = data["phase"]
        if state not in {"online", "catchup", "conflict", "unauthorized", "stopped",
                         "retrying", "rate_limited", "starting", "handler_error", "waiting_for_telegram"}:
            state = "unknown"
        active = state in {"online", "catchup"}
        lag = data.get("last_ok_seconds")
        if type(lag) is int and lag + age > 180:
            state, active = "stale", False
        details = {}
        if detailed:
            details["counters"] = {key:value for key,value in data.items() if key in COUNTERS
                                   and type(value) is int and 0 <= value < 2**53}
            details["checked_at"] = stamp.isoformat()
        return {"available": active, "status": state, "state": state, **details,
                "last_ok_seconds": int(max(0,age)) + lag if type(lag) is int else None,
                "failures": data.get("failures") if type(data.get("failures")) is int else 0}
    except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError):
        return {"available": False, "status": "stale", "state": "stale",
                "message":"Нет свежего отчёта Telegram"}
