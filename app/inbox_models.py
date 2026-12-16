"""Private, per-connection Business archive for the NAS bot worker."""
from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class InboxPreferences(Base):
    """Private DM settings. A delegate opts in before any archive data is stored."""

    __tablename__ = "inbox_preferences"
    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    digests: Mapped[bool] = mapped_column(Boolean, default=True)
    # "auto" preserves quiet delivery for delegates. The owner gets live
    # notifications only after the startup queue has been drained.
    notice_mode: Mapped[str] = mapped_column(String(12), default="auto", server_default="auto")
    # Independent of the sound choice. Only the original owner's panel opts
    # into live cards by default; other accounts must choose this explicitly.
    notice_format: Mapped[str] = mapped_column(String(12), default="auto", server_default="auto")
    enabled_at: Mapped[int] = mapped_column(BigInteger, default=0)
    offered_id: Mapped[int] = mapped_column(Integer, default=0)
    read_id: Mapped[int] = mapped_column(Integer, default=0)
    last_offer_at: Mapped[int] = mapped_column(BigInteger, default=0)
    notice_retry_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    last_action_at: Mapped[int] = mapped_column(BigInteger, default=0)
    erasure_requested_at: Mapped[int] = mapped_column(BigInteger, default=0)
    # A grant to use the bot is NOT permission to read an account's history.
    # Only an explicit, time-bound challenge in the secondary account's DM
    # may promote link_requested_by to linked_to.
    link_requested_by: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    link_nonce: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    link_deadline: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    linked_to: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class InboxDelivery(Base):
    """One bounded private-DM request and quiet-hours choice per verified user.

    Web cannot send or choose a recipient. Only the single Telegram worker can
    claim requests. A missing ACK never causes an automatic resend.
    """
    __tablename__ = "inbox_delivery"
    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    silent_in_quiet: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    requested_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    kind: Mapped[str] = mapped_column(String(12), default="", server_default="")
    version_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    state: Mapped[str] = mapped_column(String(16), default="", server_default="", index=True)


class InboxMessage(Base):
    """Never use chat_id + message_id alone: they collide across Business accounts."""

    __tablename__ = "inbox_messages"
    __table_args__ = (
        UniqueConstraint("account_id", "connection_id", "chat_id", "message_id", name="uq_inbox_scope"),
        Index("ix_inbox_chat", "account_id", "chat_id", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(BigInteger)
    connection_id: Mapped[str] = mapped_column(String(128))
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    label: Mapped[str] = mapped_column(String(128), default="")
    peer_username: Mapped[str | None] = mapped_column(String(32))
    outgoing: Mapped[bool] = mapped_column(Boolean, default=False)
    sent_at: Mapped[int | None] = mapped_column(BigInteger)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    legacy_id: Mapped[int | None] = mapped_column(Integer, unique=True)


class InboxVersion(Base):
    """Immutable content versions; a deletion is a marker, never a replacement."""

    __tablename__ = "inbox_versions"
    __table_args__ = (
        UniqueConstraint("item_id", "event_key", name="uq_inbox_version"),
        Index("ix_inbox_changes", "account_id", "kind", "id"),
        Index("ix_inbox_digest", "account_id", "notify", "id"),
        Index("ix_inbox_revision", "item_id", "at", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(BigInteger)
    item_id: Mapped[int] = mapped_column(ForeignKey("inbox_messages.id", ondelete="CASCADE"))
    event_key: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(12))
    at: Mapped[int] = mapped_column(BigInteger)
    body: Mapped[str | None] = mapped_column(Text)
    media_type: Mapped[str | None] = mapped_column(String(32))
    file_id: Mapped[str | None] = mapped_column(String(512))
    file_status: Mapped[str | None] = mapped_column(String(24), index=True)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    media_path: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[int] = mapped_column(BigInteger, default=0)
    notify: Mapped[bool] = mapped_column(Boolean, default=False)
    notice_state: Mapped[str] = mapped_column(String(16), default="", server_default="")


class InboxReceipt(Base):
    __tablename__ = "inbox_receipts"
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[int] = mapped_column(BigInteger, index=True)
