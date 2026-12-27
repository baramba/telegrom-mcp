"""Telethon wrapper that enforces the policy on every operation."""

import secrets
import sqlite3
import time
from collections import OrderedDict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, get_args

from telethon import TelegramClient, utils
from telethon.tl.custom import Dialog
from telethon.tl.types import Channel, ChannelForbidden, InputPeerEmpty, Message, User

from telegrom_mcp.config import Settings
from telegrom_mcp.policy import ResolvedChat

ChatType = Literal["user", "bot", "group", "supergroup", "channel"]
_VALID_CHAT_TYPES: frozenset[str] = frozenset(get_args(ChatType))
_MAX_CURSORS = 128


class AccessDenied(Exception):
    """Raised when policy forbids an operation. Message is safe to show to the model."""


@dataclass(frozen=True)
class ChatInfo:
    id: int
    name: str
    username: str | None
    unread: int
    type: ChatType
    is_creator: bool
    is_admin: bool
    archived: bool


@dataclass(frozen=True)
class ChatPage:
    chats: list[ChatInfo]
    has_more: bool
    next_cursor: str | None


@dataclass(frozen=True)
class _DialogCursor:
    offset_date: datetime | None
    offset_id: int
    offset_peer: Any
    ignore_pinned: bool
    skip_ids: frozenset[int]
    archived: bool | None


@dataclass(frozen=True)
class MessageInfo:
    id: int
    date: str
    sender: str
    outgoing: bool
    text: str


def _resolved(entity: Any) -> ResolvedChat:
    return ResolvedChat(utils.get_peer_id(entity), getattr(entity, "username", None))


def _chat_type(entity: Any) -> ChatType:
    if isinstance(entity, User):
        return "bot" if entity.bot else "user"
    if isinstance(entity, (Channel, ChannelForbidden)):
        return "supergroup" if entity.megagroup else "channel"
    return "group"


def _normalize_chat_types(chat_types: Sequence[str] | None) -> frozenset[str] | None:
    if not chat_types:
        return None
    normalized = frozenset(t.strip().lower() for t in chat_types)
    invalid = sorted(normalized - _VALID_CHAT_TYPES)
    if invalid:
        allowed = ", ".join(sorted(_VALID_CHAT_TYPES))
        raise ValueError(f"Unsupported chat type(s): {', '.join(invalid)}. Expected: {allowed}")
    return normalized


def _sender_name(entity: Any) -> str:
    if isinstance(entity, User):
        return " ".join(p for p in (entity.first_name, entity.last_name) if p) or entity.username or str(entity.id)
    return getattr(entity, "title", None) or str(getattr(entity, "id", "?"))


class GuardedTelegram:
    def __init__(self, settings: Settings) -> None:
        self._s = settings
        self._client = TelegramClient(
            str(settings.session_path),
            settings.api_id,
            settings.api_hash,
            proxy=settings.proxy,
        )
        self._sent: deque[float] = deque()
        self._cursors: OrderedDict[str, _DialogCursor] = OrderedDict()

    async def connect(self) -> None:
        try:
            await self._client.connect()
        except sqlite3.OperationalError as exc:
            err_code = getattr(exc, "sqlite_errorcode", None)
            if err_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or "database is locked" in str(exc).lower():
                raise SystemExit(
                    "Telegram session is already in use by another telegrom-mcp process. "
                    "Stop it, or run one shared server with --transport streamable-http."
                ) from exc
            raise
        if not await self._client.is_user_authorized():
            raise SystemExit("Not logged in. Run: uv run telegrom-mcp-login")

    async def disconnect(self) -> None:
        await self._client.disconnect()

    async def _entity(self, chat: str | int) -> Any:
        if isinstance(chat, str) and chat.lstrip("-").isdigit():
            chat = int(chat)
        try:
            return await self._client.get_entity(chat)
        except (ValueError, TypeError):
            # Unknown and denied chats look identical to the caller.
            raise AccessDenied("Chat not found or access denied") from None

    def _trim(self, text: str) -> str:
        limit = self._s.max_message_chars
        return text if len(text) <= limit else text[:limit] + "…[truncated]"

    def _save_cursor(self, cursor: _DialogCursor) -> str:
        token = secrets.token_urlsafe(12)
        self._cursors[token] = cursor
        while len(self._cursors) > _MAX_CURSORS:
            self._cursors.popitem(last=False)
        return token

    async def list_chats(
        self,
        limit: int = 20,
        *,
        cursor: str | None = None,
        chat_types: Sequence[str] | None = None,
        creator_only: bool = False,
        search: str | None = None,
        archived: bool | None = None,
    ) -> ChatPage:
        allowed_types = _normalize_chat_types(chat_types)
        search_norm = search.strip().lower() if search and search.strip() else None
        limit = max(1, min(limit, self._s.max_read_limit))
        max_scan = max(1, self._s.max_scan_dialogs)

        active = _DialogCursor(
            offset_date=None,
            offset_id=0,
            offset_peer=InputPeerEmpty(),
            ignore_pinned=False,
            skip_ids=frozenset(),
            archived=archived,
        )
        if cursor is not None:
            saved = self._cursors.get(cursor)
            if saved is None:
                raise ValueError("Invalid or expired cursor")
            if saved.archived != archived:
                raise ValueError("Cursor does not match archived filter")
            self._cursors.move_to_end(cursor)
            active = saved

        pinned_seen: set[int] = set(active.skip_ids) if not active.ignore_pinned else set()
        seen_from_start: set[int] = set(active.skip_ids) if active.offset_date is None else set()
        boundary_date: datetime | None = active.offset_date if active.ignore_pinned else None
        boundary_ids: set[int] = set(active.skip_ids) if active.ignore_pinned else set()

        result: list[ChatInfo] = []
        last_dialog: Dialog | None = None
        scanned = 0
        has_more = False

        async for d in self._client.iter_dialogs(
            limit=max_scan + len(active.skip_ids) + 1,
            offset_date=active.offset_date,
            offset_id=active.offset_id,
            offset_peer=active.offset_peer,
            ignore_pinned=active.ignore_pinned,
            ignore_migrated=True,
            archived=archived,
        ):
            dialog: Dialog = d
            if dialog.id in active.skip_ids:
                continue
            if len(result) >= limit or scanned >= max_scan:
                has_more = True
                break

            scanned += 1
            last_dialog = dialog
            if active.offset_date is None:
                seen_from_start.add(dialog.id)
            if dialog.pinned:
                pinned_seen.add(dialog.id)
            else:
                if dialog.date != boundary_date:
                    boundary_date = dialog.date
                    boundary_ids = set()
                boundary_ids.add(dialog.id)

            if not self._s.policy.can_read(_resolved(dialog.entity)):
                continue

            kind = _chat_type(dialog.entity)
            if allowed_types is not None and kind not in allowed_types:
                continue

            is_creator = bool(getattr(dialog.entity, "creator", False))
            if creator_only and not is_creator:
                continue

            username: str | None = getattr(dialog.entity, "username", None)
            if search_norm is not None:
                name_match = search_norm in (dialog.name or "").lower()
                user_match = username is not None and search_norm in username.lower()
                if not name_match and not user_match:
                    continue

            result.append(
                ChatInfo(
                    id=dialog.id,
                    name=dialog.name,
                    username=username,
                    unread=dialog.unread_count,
                    type=kind,
                    is_creator=is_creator,
                    is_admin=bool(getattr(dialog.entity, "admin_rights", None)),
                    archived=bool(dialog.archived),
                )
            )

        next_cursor: str | None = None
        if has_more and last_dialog is not None:
            if last_dialog.pinned:
                next_state = _DialogCursor(
                    offset_date=None,
                    offset_id=0,
                    offset_peer=InputPeerEmpty(),
                    ignore_pinned=False,
                    skip_ids=frozenset(pinned_seen),
                    archived=archived,
                )
            elif last_dialog.date is None:
                next_state = _DialogCursor(
                    offset_date=None,
                    offset_id=0,
                    offset_peer=InputPeerEmpty(),
                    ignore_pinned=True,
                    skip_ids=frozenset(seen_from_start),
                    archived=archived,
                )
            else:
                offset_id = int(last_dialog.message.id) if last_dialog.message is not None else 0
                next_state = _DialogCursor(
                    offset_date=last_dialog.date,
                    offset_id=offset_id,
                    offset_peer=last_dialog.input_entity,
                    ignore_pinned=True,
                    skip_ids=frozenset(boundary_ids),
                    archived=archived,
                )
            next_cursor = self._save_cursor(next_state)

        return ChatPage(chats=result, has_more=has_more, next_cursor=next_cursor)

    async def read_messages(self, chat: str | int, limit: int, search: str | None = None) -> list[MessageInfo]:
        entity = await self._entity(chat)
        if not self._s.policy.can_read(_resolved(entity)):
            raise AccessDenied("Chat not found or access denied")
        limit = max(1, min(limit, self._s.max_read_limit))
        out: list[MessageInfo] = []
        async for m in self._client.iter_messages(entity, limit=limit, search=search or None):
            msg: Message = m
            sender = await msg.get_sender()
            out.append(
                MessageInfo(
                    msg.id,
                    msg.date.isoformat() if msg.date else "",
                    _sender_name(sender),
                    bool(msg.out),
                    self._trim(msg.message or "[non-text message]"),
                )
            )
        return out

    async def send_message(self, chat: str | int, text: str, reply_to: int | None = None) -> int:
        entity = await self._entity(chat)
        if not self._s.policy.can_send(_resolved(entity)):
            raise AccessDenied("Sending to this chat is not allowed")
        if not text.strip() or len(text) > self._s.max_message_chars:
            raise ValueError(f"Text must be 1..{self._s.max_message_chars} characters")
        now = time.monotonic()
        while self._sent and now - self._sent[0] > 60:
            self._sent.popleft()
        if len(self._sent) >= self._s.send_rate_per_minute:
            raise AccessDenied("Send rate limit reached, try again later")
        self._sent.append(now)
        sent = await self._client.send_message(entity, text, reply_to=reply_to, link_preview=False)
        return int(sent.id)
