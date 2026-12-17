"""Private bot screens. Buttons are selectors only; authorization never comes from callback_data."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select

from app.inbox_models import InboxMessage as Item, InboxVersion as Version
from app.models import BusinessConnection

KINDS = {"all": "Все изменения", "edit": "Правки", "delete": "Удалённые", "new": "Пропущенные"}
HOME = "home"
PREFIX = "xi:"
CAPTIONS = {"photo": "Фотография", "voice": "Голосовое", "video_note": "Видеосообщение",
            "video": "Видео", "document": "Документ", "sticker": "Стикер", "animation": "Анимация",
            "audio": "Аудио"}


@dataclass
class Screen:
    body: str
    keys: list
    web_view: str = ""

    @property
    def keyboard(self):
        rows = [[{"text": title, "callback_data": PREFIX + action}
                 for title, action in line] for line in self.keys if line]
        if self.web_view in ("inbox", "inbox-settings"):
            label = "Архив в XASS" if self.web_view == "inbox" else "Уведомления и проверка доставки"
            rows.append([{"text": label, "web_app": {"url": "https://redvps.site/miniapp.php?view=" + self.web_view}}])
        return {"inline_keyboard": rows}


def short(value, limit=72):
    return escape(" ".join((value or "").split())[:limit], quote=False)


def quote(value, limit=540):
    return "<blockquote>" + (escape(value[:limit], quote=False) + ("…" if len(value) > limit else "")) + "</blockquote>"


def when(timestamp, settings):
    try:
        zone = ZoneInfo(settings.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    try:
        return datetime.fromtimestamp(timestamp, zone).strftime("%d.%m.%Y · %H:%M")
    except (ValueError, OSError, OverflowError):
        return "время неизвестно"


def back():
    return [("‹  В меню", HOME)]


def business_scope(account, owner):
    # A connection's ID and both owner fields must match. A disabled historical
    # ID only allows the verified archive owner to see already stored versions.
    clauses = [BusinessConnection.user_id == account, BusinessConnection.user_chat_id == account]
    if account != owner:
        clauses.append(BusinessConnection.is_enabled.is_(True))
    return select(BusinessConnection.connection_id).where(*clauses)


def scoped(account, owner):
    return select(Version, Item).join(Item, Item.id == Version.item_id).where(
        Version.account_id == account, Item.account_id == account, Item.restricted.is_(False),
        (Item.chat_id != owner) if account != owner else True,
        Item.connection_id.in_(business_scope(account, owner)))


def changes(prefs, owner, mode, low=0, high=0):
    q = scoped(prefs.account_id, owner).where(Version.kind.in_(("delete", "edit")))
    if mode in {"edit", "delete"}:
        q = q.where(Version.kind == mode)
    if mode == "new":
        q = q.where(Version.notify.is_(True), Version.id > low)
    if high:
        q = q.where(Version.id <= high)
    return q


async def latest(session, prefs, owner):
    return await session.scalar(changes(prefs, owner, "new", prefs.read_id).with_only_columns(
        func.max(Version.id), maintain_column_froms=True)) or 0


async def dashboard(session, prefs, settings):
    who, owner = prefs.account_id, settings.owner_user_id
    connected = await session.scalar(select(BusinessConnection.id).where(
        BusinessConnection.user_id == who, BusinessConnection.user_chat_id == who,
        BusinessConnection.is_enabled.is_(True)).limit(1))
    state = "На паузе" if not prefs.enabled else "Подключено" if connected else "Ждём подключения Telegram Business"
    q = changes(prefs, owner, "all").subquery()
    counts = dict((await session.execute(select(q.c.kind, func.count()).group_by(q.c.kind))).all())
    new = await latest(session, prefs, owner)
    body = (f"<b>XASS</b>   ·   Личный архив\n<i>{state}</i>\n\n"
            f"<b>{counts.get('delete', 0)}</b> удалений    ·    <b>{counts.get('edit', 0)}</b> правок")
    keys = []
    if new:
        body += "\n\nЕсть изменения, которые вы ещё не открывали."
        keys.append([("Показать пропущенные", f"new:{prefs.read_id}:{new}:0")])
    elif not counts:
        body += "\n\nЗдесь появятся правки и удаления из подключённых диалогов."
    if not connected and prefs.enabled:
        body += "\n\nВ Telegram откройте «Настройки → Telegram для бизнеса → Чат-боты» и проверьте подключение XASS."
    keys += [[("Удалённые", "delete"), ("Правки", "edit")], [("Вся история изменений", "all")],
             [("Настройки", "settings"), ("Как это работает", "info")]]
    if who == owner:
        keys.append([("♫  Моя музыка", "music")])
    return Screen(body, keys, web_view="inbox")


def sound_enabled(prefs, owner):
    return prefs.notice_mode == "sound" or (prefs.notice_mode == "auto" and prefs.account_id == owner)


def live_cards(prefs, owner):
    return prefs.notice_format == "cards" or (
        prefs.notice_format == "auto" and prefs.account_id == owner)


def content_status(prev):
    """No personal content or identifiers in delivery checks."""
    if prev and (prev.body or prev.media_path):
        return "Содержимое сохранено"
    if prev and prev.file_status == "queued":
        return "Файл ещё загружается"
    if prev and prev.file_id:
        return "Есть ссылка на файл, копии нет"
    return "Пришёл только номер, исходника нет"


def deletion_status(version, prefs, quiet) -> tuple[str, str]:
    """A reserved send or 'later' is not proof of delivery or reading."""
    if not version.notify:
        return "disabled", "уведомление не назначено (настройки чата или архива)"
    if version.id <= prefs.read_id:
        return "read", "отмечено просмотренным в архиве"
    if version.id <= prefs.offered_id:
        state = getattr(version, "notice_state", "")
        if state in {"card", "quiet_card", "digest", "quiet_digest"}:
            kind = "карточку" if state.endswith("card") else "сводку"
            return state, f"Telegram принял {kind}" + (" без звука" if state.startswith("quiet_") else "") + "; это не отметка о прочтении"
        if state == "refused":
            return "refused", "Telegram отклонил отправку. Проверьте блокировку бота и /new"
        if state == "unknown":
            return "unknown", "доставка не подтверждена; повтора не будет, доступно в /new"
        return "offered", "повтора не будет, доступно в /new"
    if not prefs.enabled or prefs.erasure_requested_at:
        return "paused", "архив на паузе"
    if not prefs.digests:
        return "manual", "только по запросу"
    if prefs.notice_retry_at > int(time.time()):
        return "retry", "Telegram попросил подождать, запланирован повтор"
    if quiet:
        return "deferred", "ждёт окончания тихих часов"
    return "pending", "ожидает следующей отправки"


def deletion_notice(version, prefs, quiet):
    return deletion_status(version, prefs, quiet)[1]


async def diagnostics(session, prefs, settings, *, check=None):
    """Deliberately omit senders, identifiers, captions, and paths."""
    from app.models import AppConfig
    from app.services.heartbeat import is_quiet_hours
    from app.services.personal_inbox import last_content
    account, owner = prefs.account_id, settings.owner_user_id
    cfg = await session.get(AppConfig, 1)
    connected = await session.scalar(select(func.count()).select_from(BusinessConnection).where(
        BusinessConnection.user_id == account, BusinessConnection.user_chat_id == account,
        BusinessConnection.is_enabled.is_(True)))
    versions = scoped(account, owner)
    grouped = versions.subquery()
    files = dict((await session.execute(select(grouped.c.file_status, func.count()).where(
        grouped.c.file_status.is_not(None)).group_by(grouped.c.file_status))).all())
    stats = dict((await session.execute(select(grouped.c.kind, func.max(grouped.c.at)).where(
        grouped.c.event_key.like("tg:%")).group_by(grouped.c.kind))).all())
    last = (await session.execute(versions.where(Version.kind == "delete",
        Version.event_key.like("tg:%")).order_by(Version.id.desc()).limit(1))).first()
    mode = {"SAVE_BASIC": "текст", "SAVE_FULL": "текст и файлы",
            "SAVE_PRIVATE_ONLY": "текст личных чатов"}.get(cfg.save_mode if cfg else "")
    reason = "включено" if connected else "нет активной привязки"
    if check == "confirmed" and connected:
        reason = "подтверждено Telegram"
    elif check == "unavailable":
        reason = "проверка временно недоступна, попробуйте через минуту"
    elif check == "unconfirmed":
        reason = "Telegram не подтвердил привязку"
    sound = "со звуком" if sound_enabled(prefs, owner) else "без звука"
    quiet = cfg and is_quiet_hours(cfg, settings)
    from app.inbox_models import InboxDelivery
    option = await session.get(InboxDelivery, account)
    defer = quiet and not (option and option.silent_in_quiet)
    notice = ("на паузе" if not prefs.enabled else "только по запросу" if not prefs.digests
              else "отложены до конца тихих часов" if defer else
              "без звука в тихие часы" if quiet else sound)
    lines = ["<b>Проверка архива</b>", "", "Telegram Business: " + reason,
             "Сохранение: " + ((mode or "выключено для личных чатов") if prefs.enabled else "на паузе"),
             "Уведомления: " + notice,
             "Формат: " + ("карточки с текстом" if live_cards(prefs, owner) else "сводки без текста"), "",
             "Последнее сообщение: " + (when(stats["create"], settings) if stats.get("create") else "нет"),
             "Последняя правка: " + (when(stats["edit"], settings) if stats.get("edit") else "нет")]
    if last:
        prev = await last_content(session, last[1])
        lines += ["Последнее удаление: " + when(last[0].at, settings),
                  content_status(prev),
                  "Уведомление об удалении: " + deletion_notice(last[0], prefs, defer)]
    else:
        lines.append("Последнее удаление: нет")
    lines += ["", f"Файлы на сервере: {files.get('saved', 0) + files.get('legacy', 0)}",
              f"В очереди: {files.get('queued', 0)} · Без копии: {files.get('remote', 0)}",
              "", "После простоя приходит одна тихая сводка. Отключённые диалоги не вызывают уведомлений. "
              "Если нет звука, проверьте настройки этого чата в Telegram.",
              "Защищённые и одноразовые вложения не копируются."]
    if not connected or check == "unconfirmed":
        lines.append("В Telegram проверьте «Для бизнеса → Чат-боты» и список доступных диалогов.")
    return Screen("\n".join(lines), [[("Удалённые", "delete"), ("Правки", "edit")],
                                    [("Обновить", "diagnostics"), ("Настройки", "settings")], back()],
                  web_view="inbox-settings")


def settings_view(prefs, owner=None):
    saving = "включено" if prefs.enabled else "на паузе"
    sound = sound_enabled(prefs, owner)
    cards = live_cards(prefs, owner)
    mode = ("со звуком" if sound else "без звука") if prefs.digests else "только по запросу"
    body = (f"<b>Настройки архива</b>\n\nСохранение: <b>{saving}</b>\nУведомления: <b>{mode}</b>\n\n"
            "XASS сохраняет текст, правки и доступные вложения из подключённых личных диалогов "
            "для восстановления по запросу. Они хранятся на сервере до удаления или отзыва согласия. "
            "Пауза останавливает новые записи и сводки, но не удаляет историю.\n\n"
            "Карточки показывают имя и текст в вашей личке с ботом. Текст может появиться в уведомлениях телефона. "
            "Сводки скрывают имена и текст. После простоя или массового удаления приходит одна сводка. "
            "Звук также зависит от настроек чата в Telegram. Проверка — /diagnostics.\n\n"
            "В группах бот историю не показывает. Для отзыва согласия и удаления данных — /privacy.")
    restore = ([("Включить карточки со звуком", "restore")] if prefs.enabled and not
               (prefs.digests and sound and cards) else [])
    return Screen(body, [restore, [("Приостановить сохранение", "pause") if prefs.enabled else
                          ("Включить сохранение", "consent")],
                         [(("✓ " if cards else "") + "С текстом", "cards"),
                          (("" if cards else "✓ ") + "Без текста", "digest")],
                         [(("✓ " if prefs.digests and sound else "") + "Со звуком", "sound"),
                          (("✓ " if prefs.digests and not sound else "") + "Без звука", "silent")],
                         [(("✓ " if not prefs.digests else "") + "Только по запросу", "mute")],
                         [("Проверить архив", "diagnostics")],
                         [("Мои аккаунты" if prefs.account_id == owner else "Доступ к моему архиву", "link")],
                         [("Конфиденциальность", "privacy")], back()], web_view="inbox-settings")


def consent_view():
    return Screen("<b>Включить личный архив?</b>\n\nВ выбранных вами диалогах Telegram Business "
                  "XASS будет сохранять поступившие тексты, версии и доступные файлы на сервере "
                  "для возврата по вашему запросу. Только вам в личный чат.\n\n"
                  "Хранение — пока вы пользуетесь архивом, до удаления или отзыва согласия. "
                  "Можно поставить на паузу в настройках или отозвать согласие в /privacy.",
                  [[("Согласен, включить", "enable")], [("Отмена", "settings")]])


def info_view():
    return Screen("<b>Как работает восстановление</b>\n\n"
                  "• XASS показывает копию в этой личной переписке. Исходный чат не меняется.\n"
                  "• У правок можно сравнить обе версии. Стрелки переключают записи в одной карточке.\n"
                  "• Если Telegram прислал лишь номер удалённого сообщения и сохранённой версии нет, "
                  "восстановить текст нельзя. Прочитано ли оно, бот не знает.\n"
                  "• Защищённые, одноразовые сообщения и секретные чаты не копируются.\n\n"
                  "Карточки и звук настраиваются отдельно от сохранения. "
                  "Тестовое сообщение можно отправить себе из «Уведомления и проверка доставки».\n\n"
                  "/changes · /deleted · /edited · /privacy",
                  [[("Карточки и звук", "settings"), ("Проверка доставки", "diagnostics")], back()],
                  web_view="inbox-settings")


def prompt(low, high, deleted, edited, *, catchup):
    title = "XASS снова на связи" if catchup else (
        "Сообщение удалено" if deleted == 1 and not edited else
        "Сообщение изменено" if edited == 1 and not deleted else "Изменения в архиве")
    counts = f"Удалено: {deleted} · Изменено: {edited}\n" if deleted + edited > 1 or catchup else ""
    return Screen(f"<b>{title}</b>\n\n{counts}Показать доступные версии здесь, в личном чате?",
                  [[("Показать пропущенные" if catchup else "Посмотреть", f"new:{low}:{high}:0")],
                   [("Позже", f"later:{high}"), ("Настройки", "settings")]])


def decode(action):
    if not isinstance(action, str) or not action.startswith(PREFIX) or len(action) > 64:
        return None
    parts = action[len(PREFIX):].split(":")
    if len(parts) > 5 or any(not re.fullmatch(r"[0-9]{1,15}", s) for s in parts[1:]):
        return None
    return parts[0], tuple(map(int, parts[1:]))


def describe(version, missing):
    if not version:
        return f"<i>{missing}</i>"
    prefix = f"📎 {CAPTIONS.get(version.media_type, 'Файл')}\n" if version.file_id or version.media_path else ""
    return prefix + (quote(version.body) if version.body else ("" if prefix else f"<i>{missing}</i>"))


def content_keys(version, title="Открыть файл"):
    if not version:
        return []
    buttons = []
    if version.file_id or version.media_path:
        buttons.append((title, f"file:{version.id}"))
    if version.body and len(version.body) > 540:
        buttons.append(("Полный текст", f"text:{version.id}:0"))
    return buttons


def unavailable():
    return Screen("<b>Запись недоступна</b>\n\nОбновите меню, чтобы увидеть свою историю.", [back()])


async def card(session, prefs, settings, mode, args):
    from app.services.personal_inbox import last_content
    if mode not in KINDS or len(args) not in (0, 3):
        return unavailable()
    low, high, cursor = args or (prefs.read_id if mode == "new" else 0, 0, 0)
    query = changes(prefs, settings.owner_user_id, mode, low, high)
    if not high:
        high = await session.scalar(query.with_only_columns(func.max(Version.id), maintain_column_froms=True)) or 0
        query = query.where(Version.id <= high)
    where = query.where(Version.id == cursor) if cursor else query
    record = (await session.execute(where.order_by(Version.id.desc()).limit(1))).first()
    if not record:
        return unavailable() if cursor else Screen(
            f"<b>{KINDS[mode]}</b>\n\nПока нет сохранённых изменений в этом разделе.", [back()])
    version, item = record
    count = query.with_only_columns(func.count(), maintain_column_froms=True)
    total = await session.scalar(count)
    position = 1 + await session.scalar(count.where(Version.id > version.id))
    newer = await session.scalar(query.where(Version.id > version.id).with_only_columns(
        func.min(Version.id), maintain_column_froms=True))
    older = await session.scalar(query.where(Version.id < version.id).with_only_columns(
        func.max(Version.id), maintain_column_froms=True))
    template = f"{mode}:{low}:{high}:"
    nav = []
    if newer:
        nav.append(("‹  Новее", template+str(newer)))
    if older:
        nav.append(("Старее  ›", template+str(older)))
    title = short(item.label) or "Личный диалог"
    kind = "Удаление" if version.kind == "delete" else "Правка"
    direction = " · вы" if item.outgoing else ""
    lines = [f"<b>{KINDS[mode]}</b>   ·   {position} из {total}",
             f"<b>{title}</b>{direction}", f"<i>{kind} · {when(version.at, settings)}</i>", ""]
    controls = []
    if version.kind == "delete":
        previous = await last_content(session, item)
        lines.append(describe(previous, "Есть только отметка об удалении. Содержимого в архиве нет."))
        controls.append(content_keys(previous))
    else:
        previous = await last_content(session, item, before=version)
        lines.extend(["<b>Было</b>", describe(previous, "Предыдущая версия не сохранилась."),
                      "<b>Стало</b>", describe(version, "Без текста")])
        controls.extend([content_keys(previous, "Прежний файл"), content_keys(version, "Новый файл")])
    footer = [nav, *controls]
    if mode == "new":
        footer.append([("Все изменения одним отчётом", f"report:{low}:{high}")])
        footer.append([("Прочитано всё до этой сводки", f"done:{high}")])
    footer.append(back())
    return Screen("\n".join(lines), footer)


async def detail(session, prefs, settings, args):
    if len(args) != 2:
        return unavailable()
    id_, page = args
    q = scoped(prefs.account_id, settings.owner_user_id).where(Version.id == id_)
    record = (await session.execute(q)).first()
    if not record or not record[0].body:
        return unavailable()
    version = record[0]
    chunk = 1400
    start = chunk * page
    if start >= len(version.body):
        return unavailable()
    nav = []
    for num, title in ((page-1, "‹  Назад"), (page+1, "Дальше  ›")):
        if 0 <= num * chunk < len(version.body):
            nav.append((title, f"text:{id_}:{num}"))
    return Screen(f"<b>Полный текст</b>   ·   {page+1} из {(len(version.body)+chunk-1)//chunk}\n\n"
                  + quote(version.body[start:start+chunk], chunk), [nav, [("К изменениям", "all")], back()])
