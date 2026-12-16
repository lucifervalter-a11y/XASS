"""Private detail cards, only for a recipient's own eligible archive versions."""
from __future__ import annotations

from html import escape
import re

from app.services.personal_inbox import last_content, number
from app.services import inbox_ui as ui


def clip(text, limit):
    """Bound even astral characters in Telegram UTF-16 offsets; escape after clipping."""
    raw = text.encode("utf-16-le", "replace")
    if len(raw) > 2 * limit:
        text = raw[:2 * (limit - 1)].decode("utf-16-le", "ignore") + "…"
    else:
        text = raw.decode("utf-16-le")
    return escape(text, quote=False)


def difference(old, new):
    # Emit one bounded replacement hunk. Never truncate the generated markup.
    left = 0
    while left < min(len(old), len(new)) and old[left] == new[left]:
        left += 1
    end_old, end_new = len(old), len(new)
    while end_old > left and end_new > left and old[end_old-1] == new[end_new-1]:
        end_old -= 1
        end_new -= 1
    if old == new:
        return "Текст не менялся"
    removed = clip(old[left:end_old], 290)
    inserted = clip(new[left:end_new], 290)
    before = ("…" if left > 100 else "") + clip(old[max(0,left-100):left], 200)
    return (before + (f"<s>{removed}</s>" if removed else "")
            + (f"<b>{inserted}</b>" if inserted else "") + clip(new[end_new:], 200))


def excerpt(version, missing):
    if not version:
        return f"<i>{missing}</i>"
    media = "📎 " + ui.CAPTIONS.get(version.media_type, "Файл") if version.media_type else ""
    body = clip(version.body or "", 800)
    return "<blockquote>" + (media + ("\n" if media and body else "") + body or "Без текста") + "</blockquote>"


def source_links(item):
    if not number(item.chat_id) or not number(item.message_id):
        return ""
    handle = item.peer_username or ""
    # A private chat is not a public channel, so t.me/name/123 would not
    # resolve to the original message. Link to the peer, not a fictional post.
    links = []
    if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{3,31}", handle):
        links.append(f'<a href="https://t.me/{handle}">Открыть в чате</a>')
    links.append(f'<a href="tg://user?id={item.chat_id}">Открыть в Telegram</a>')
    return " · " + " | ".join(links)


async def render(session, item, version, settings, *, links=True):
    is_edit = version.kind == "edit"
    prev = await last_content(session, item, before=version if is_edit else None)
    contact = clip(" ".join((item.label or "Личный диалог").split()), 100)
    stamp = ui.when((item.sent_at or version.at) if not is_edit else version.at, settings)
    meta = f"<i>msg</i> <code>{item.message_id}</code>" + (source_links(item) if links else "")
    if is_edit:
        who = f"Вы изменили сообщение · {contact}" if item.outgoing else f"{contact} · изменено сообщение"
        lines = [f"✍️ <b>{who}</b>", f"<i>{stamp}</i> · {meta}", "",
                 "<b>Старый текст:</b>", excerpt(prev, "Предыдущая версия не сохранилась."), "",
                 "<b>Новый текст:</b>", excerpt(version, "Без текста")]
        if prev:
            old, new = prev.body or "", version.body or ""
            diff = (difference(old, new) if old != new else "Изменилось вложение")
            lines += ["", "<b>Изменилось:</b>", "<blockquote>" + diff + "</blockquote>"]
        keys = [ui.content_keys(prev, "Прежний файл"), ui.content_keys(version, "Новый файл")]
    else:
        direction = "→ Вы" if item.outgoing else "←"
        if not prev and not item.sent_at:
            direction = "диалог"
        lines = [f"🗑 <b>Удалено</b> — {direction} <b>{contact}</b> · {stamp}", meta, "",
                 excerpt(prev, "Пришёл только номер удаления. Исходного сообщения в архиве нет.")]
        keys = [ui.content_keys(prev)]
    keys = [row for row in keys if row]
    if len(keys) == 2:
        keys = [[(label if not action.startswith("text:") else "Текст " + part, action)
                 for label, action in row] for row, part in zip(keys, ("до", "после"))]
    return ui.Screen("\n".join(lines), keys)
