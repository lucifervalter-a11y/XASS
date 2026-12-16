"""Read-only, two-sided sharing of changes. Never changes the delivery recipient."""
import secrets
import time

from sqlalchemy import select, update

from app.inbox_models import InboxPreferences as Prefs
from app.models import AccessGrant, BusinessConnection
from app.services.inbox_ui import Screen
from app.services.personal_inbox import number, permitted, preferences

TTL = 600


def unlink(prefs):
    prefs.linked_to = prefs.link_requested_by = prefs.link_nonce = prefs.link_deadline = 0


def linked_ids(owner):
    """Must also be evaluated inside the feed query, not cached in the session."""
    return (select(Prefs.account_id).join(AccessGrant, AccessGrant.user_id == Prefs.account_id)
            .where(Prefs.linked_to == owner, Prefs.account_id != owner,
                   Prefs.enabled.is_(True), Prefs.erasure_requested_at == 0,
                   AccessGrant.is_active.is_(True), AccessGrant.can_business.is_(True),
                   AccessGrant.can_view_deleted.is_(True),
                   Prefs.account_id.in_(select(BusinessConnection.user_id).where(
                       BusinessConnection.user_id == BusinessConnection.user_chat_id,
                       BusinessConnection.is_enabled.is_(True)))))


def private_screen(prefs, owner):
    if prefs.account_id == owner:
        return Screen("<b>Мои аккаунты</b>\n\nНа дополнительном аккаунте откройте /myid. "
                      "Здесь отправьте /grant ID, если доступа ещё нет, затем /link ID.\n\n"
                      "На дополнительном аккаунте подключите Telegram Business, включите архив "
                      "в /settings и подтвердите /link за 10 минут. Для отвязки — /unlink ID.\n\n"
                      "В Mini App → Сервер будут только удаления и правки. Уведомления остаются раздельными.",
                      [[("Настройки", "settings")]])
    if prefs.linked_to:
        return Screen(f"<b>Доступ открыт для ID {prefs.linked_to}</b>\n\n"
                      "В Mini App доступны тексты удалений и правок. Уведомления получают только их владельцы.",
                      [[("Закрыть доступ", "unlink")], [("Назад", "settings")]])
    if (prefs.link_requested_by != owner or not prefs.link_nonce or prefs.link_deadline <= int(time.time())):
        return Screen("<b>Архив не связан</b>\n\nНет действующего запроса. Для привязки своего аккаунта "
                      f"запросите /link {prefs.account_id} из основной учётной записи.",
                      [[("Назад", "settings")]])
    if not prefs.enabled or prefs.erasure_requested_at:
        return Screen("Сначала включите личный архив в /settings и повторите /link.",
                      [[("Настройки", "settings")]])
    return Screen(f"<b>Дать аккаунту ID {owner} доступ к изменениям?</b>\n\n"
                  "Подтвердите, только если это ваш основной аккаунт. Ему станут доступны названия диалогов, "
                  "сохранённые и будущие удалённые тексты, старые и новые версии правок в Mini App. "
                  "Без остальных сообщений и файлов. Бот ничего не пересылает в другую личку.\n\n"
                  "Доступ действует до отзыва. Отключить: /unlink или /settings.",
                  [[("Это мой аккаунт · разрешить", f"linkok:{prefs.link_nonce}")],
                   [("Отклонить", f"linkno:{prefs.link_nonce}")]])


async def handle(session, settings, prefs, mode, args, *, callback):
    me, owner = prefs.account_id, settings.owner_user_id
    if mode == "link" and not args:
        return private_screen(prefs, owner)
    if me == owner:
        target = args[0] if not callback and len(args) == 1 else None
        if not number(target) or target == owner or mode not in {"link", "unlink"}:
            return private_screen(prefs, owner)
        if mode == "unlink":
            row = await session.get(Prefs, target)
            if row and owner in (row.linked_to, row.link_requested_by):
                unlink(row)
            return Screen("Запрос и доступ основного аккаунта отменены.", [[("К аккаунтам", "link")]])
        if not await permitted(session, target, settings, view=True):
            return Screen(f"Сначала разрешите этому аккаунту пользоваться ботом: /grant {target}. "
                          "Это само по себе не даёт вам доступ к его архиву.", [[("Назад", "link")]])
        row = await preferences(session, target, settings)
        if row.linked_to == owner or row.erasure_requested_at:
            return Screen("Аккаунт уже привязан или недоступен.", [[("Мои аккаунты", "link")]])
        row.link_requested_by = owner
        row.link_nonce = secrets.randbelow(10**15 - 1) + 1
        row.link_deadline = int(time.time()) + TTL
        return Screen(f"На аккаунте ID {target} откройте /link в течение 10 минут. "
                      "До подтверждения доступ закрыт. Бот сам ему не пишет.", [[("Мои аккаунты", "link")]])
    if mode == "unlink" and not args:
        unlink(prefs)
        return Screen("Доступ закрыт. Личный архив сохранён.", [[("Настройки", "settings")]])
    if callback and mode in {"linkok", "linkno"} and len(args) == 1 and number(args[0]):
        # A stale button cannot revive a cancelled, expired or superseded request.
        result = await session.execute(update(Prefs).where(
            Prefs.account_id == me, Prefs.linked_to == 0, Prefs.enabled.is_(True),
            Prefs.erasure_requested_at == 0, Prefs.link_requested_by == owner,
            Prefs.link_nonce == args[0], Prefs.link_deadline > int(time.time()),
        ).values(linked_to=owner if mode == "linkok" else 0,
                 link_requested_by=0, link_nonce=0, link_deadline=0))
        if result.rowcount == 1:
            return private_screen(prefs, owner)
    return Screen("Запрос недоступен или истёк. Проверьте /link.", [[("Настройки", "settings")]])
