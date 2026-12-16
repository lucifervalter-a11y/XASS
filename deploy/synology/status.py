"""Token-free status for File Station. No API payloads, strings from exceptions or stable IDs."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from app.services.server_migration import _no_symlinks
from app.services.integration_route import MESSAGES

FILENAME = "XASS-status.json"
SIGN = b"XASS Telegram status marker v1. Read XASS-status.json for current time and details.\n"
LABELS = {
    "route_missing": "Не задан прокси",
    "byedpi_offline": "Не отвечает контейнер ByeDPI",
    "byedpi_upstream": "ByeDPI не видит Telegram",
    "mihomo_offline": "Модуль VPN XASS не отвечает",
    "mihomo_upstream": "VPN XASS не видит сервис",
    "route_invalid": "Ошибка настройки прокси",
    "route_unavailable": "Нет связи через прокси",
    "route_auth": "Проверить авторизацию прокси",
    "route_denied": "Прокси отклонил CONNECT",
    "route_tls": "Ошибка TLS",
    "waiting_for_telegram": "Нет связи с Telegram",
    "online": "На связи",
    "catchup": "Разбор очереди",
    "stopped": "Остановлен",
    "conflict": "Другой экземпляр",
    "rate_limited": "Лимит Telegram",
    "retrying": "Повтор подключения",
    "preflight_blocked": "Требуется проверка",
    "unauthorized": "Проверить авторизацию",
    "handler_error": "Ошибка обработки",
    "interrupted": "Прервано",
    "verifying_snapshot": "Проверка базы",
    "working_copy_ready": "База готова",
    "preflight_ok": "Telegram ответил",
    "starting": "Запуск",
    "stale": "Превышено время ожидания",
    "invalid_copy": "Ошибка копии",
}


def indicator(phase):
    return "XASS — " + LABELS[phase] + ".txt"


def is_indicator(path):
    return (path.name in {indicator(key) for key in LABELS} and not path.is_symlink() and path.is_file()
            and path.stat().st_nlink == 1 and path.stat().st_size == len(SIGN) and path.read_bytes() == SIGN)


def show_phase(root, phase):
    current = root / indicator(phase)
    if current.exists() or current.is_symlink():
        return
    for candidate in root.glob("XASS — *.txt"):
        if is_indicator(candidate):
            candidate.rename(current)
            return
    with current.open("xb") as file:
        file.write(SIGN)


STATES = {
    **MESSAGES,
    "verifying_snapshot": "Проверка резервной копии",
    "working_copy_ready": "Рабочая база готова",
    "waiting_for_telegram": "Нет ответа Telegram. Очередь ещё не читается",
    "preflight_ok": "Telegram ответил, проверка очереди",
    "starting": "Запуск",
    "catchup": "Приём накопленных событий",
    "online": "Бот принимает события",
    "retrying": "Связь прервалась, повтор подключения",
    "rate_limited": "Telegram просит подождать",
    "handler_error": "Ошибка обработки, повтор без сброса события",
    "conflict": "Обнаружена другая копия бота, опрос остановлен",
    "unauthorized": "Проверить полномочия бота",
    "stopped": "Служба остановлена",
    "interrupted": "Работа прервана",
    "stale": "Превышено время ответа",
    "preflight_blocked": "Проверьте подключение, бот или вебхук",
    "invalid_copy": "Ошибка проверки копии. Запуск остановлен",
}
METRICS = {"processed", "archived", "skipped", "notices", "failures", "retry_seconds",
           "queued", "attempts", "last_ok_seconds", "messages", "telegram_errors",
           "files_saved", "files_waiting", "enabled_connections", "imported_changes",
           "created", "edited", "deleted", "protected_skips", "business_skips",
           "skip_invalid", "skip_outside_private", "skip_mode", "skip_connection",
           "owner_saved", "skip_connection_rejected", "skip_connection_disabled", "skip_connection_identity",
           "owner_binding_confirmed", "owner_check_unavailable",
           "skip_connection_invalid_id", "skip_connection_invalid_reply", "skip_connection_ungranted",
           "skip_paused", "skip_before_enable", "skip_restricted", "skip_duplicate",
           "skip_no_content", "skip_unchanged", "menu_ready", "commands_ready", "menu_retries",
           "live_cards", "summaries", "card_link_rejections",
           "confirmed_notices", "refused_notices", "unknown_notices"}


def payload(phase, **metrics):
    if phase not in STATES:
        raise ValueError("Invalid status")
    counts = {k: v for k, v in metrics.items() if k in METRICS and type(v) is int and 0 <= v < 2**53}
    return {"service": "XASS Telegram", "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "phase": phase, "status": STATES[phase], **counts}


def emit(root: Path, phase, **metrics):
    """Atomically publish a fixed allow-list; inability to publish must not lose queued updates."""
    record = payload(phase, **metrics)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    if root is None:
        return
    try:
        _no_symlinks(root / FILENAME)
        fd, tmp = tempfile.mkstemp(prefix=".status-", dir=root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write((json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, root / FILENAME)
            show_phase(root, phase)
        finally:
            Path(tmp).unlink(missing_ok=True)
    except (OSError, ValueError):
        print('{"phase":"status_write_failed"}', flush=True)
