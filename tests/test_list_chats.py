import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from telethon.tl.types import Channel, ChannelForbidden, Chat, ChatAdminRights, User

from telegrom_mcp import server
from telegrom_mcp.client import GuardedTelegram
from telegrom_mcp.config import Settings
from telegrom_mcp.policy import ChatRef, Policy

BASE_TIME = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


@dataclass
class FakeMessage:
    id: int


class FakeDialog:
    def __init__(
        self,
        entity: Any,
        *,
        name: str,
        dialog_id: int,
        unread: int = 0,
        pinned: bool = False,
        archived: bool = False,
        folder_id: int | None = None,
        date: datetime | None = None,
        message_id: int = 1,
    ) -> None:
        self.entity = entity
        self.name = name
        self.id = dialog_id
        self.unread_count = unread
        self.pinned = pinned
        resolved_folder = folder_id if folder_id is not None else (1 if archived else None)
        self.dialog = SimpleNamespace(folder_id=resolved_folder)
        # Mirror Telethon's buggy Dialog.archived (`folder_id is not None`).
        self.archived = resolved_folder is not None
        self.date = date
        self.message: FakeMessage | None = FakeMessage(message_id) if date is not None else None
        self.input_entity = ("input_peer", dialog_id)


def _user(uid: int, *, username: str | None = None, bot: bool = False, name: str = "User") -> User:
    return User(id=uid, first_name=name, username=username, bot=bot)


def _group(gid: int, *, title: str, creator: bool = False, is_admin: bool = False) -> Chat:
    rights = ChatAdminRights() if is_admin else None
    return Chat(
        id=gid,
        title=title,
        photo=None,
        participants_count=5,
        date=BASE_TIME,
        version=1,
        creator=creator,
        admin_rights=rights,
    )


def _channel(
    cid: int,
    *,
    title: str,
    username: str | None = None,
    megagroup: bool = False,
    creator: bool = False,
    is_admin: bool = False,
) -> Channel:
    rights = ChatAdminRights() if is_admin else None
    return Channel(
        id=cid,
        title=title,
        photo=None,
        date=BASE_TIME,
        username=username,
        megagroup=megagroup,
        broadcast=not megagroup,
        creator=creator,
        admin_rights=rights,
    )


class FakeTelethonClient:
    def __init__(self, dialogs: list[FakeDialog]) -> None:
        self._dialogs = dialogs
        self.calls: list[dict[str, Any]] = []

    def iter_dialogs(
        self,
        *,
        limit: int | None = None,
        offset_date: datetime | None = None,
        offset_id: int = 0,
        offset_peer: Any = None,
        ignore_pinned: bool = False,
        ignore_migrated: bool = False,
        archived: bool | None = None,
    ) -> AsyncIterator[FakeDialog]:
        self.calls.append(
            {
                "limit": limit,
                "offset_date": offset_date,
                "offset_id": offset_id,
                "offset_peer": offset_peer,
                "ignore_pinned": ignore_pinned,
                "ignore_migrated": ignore_migrated,
                "archived": archived,
            }
        )

        async def _gen() -> AsyncIterator[FakeDialog]:
            for d in self._dialogs:
                is_arch = d.dialog.folder_id == 1
                # Mirror Telegram returning pinned main-folder dialogs inside folder_id=1 queries.
                if archived is True and not is_arch and not d.pinned:
                    continue
                if archived is False and is_arch:
                    continue
                if ignore_pinned and d.pinned:
                    continue
                if offset_date is not None:
                    if d.pinned:
                        continue
                    if d.date is None or d.date > offset_date:
                        continue
                yield d

        return _gen()


def _make_tg(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    dialogs: list[FakeDialog],
    *,
    policy: Policy | None = None,
    max_scan_dialogs: int = 500,
) -> tuple[GuardedTelegram, FakeTelethonClient]:
    fake = FakeTelethonClient(dialogs)
    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", lambda *a, **kw: fake)
    settings = Settings(
        api_id=1,
        api_hash="h",
        session_path=tmp_path / "s",
        policy=policy or Policy(),
        max_scan_dialogs=max_scan_dialogs,
    )
    return GuardedTelegram(settings), fake


def test_list_chats_returns_types_and_flags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1, username="alice", name="Alice"), name="Alice", dialog_id=1, date=BASE_TIME),
        FakeDialog(_user(2, username="helper_bot", bot=True), name="Helper", dialog_id=2, date=BASE_TIME),
        FakeDialog(_group(3, title="Friends", creator=True), name="Friends", dialog_id=-3, date=BASE_TIME),
        FakeDialog(
            _channel(4, title="News", username="news", megagroup=False, is_admin=True),
            name="News",
            dialog_id=-1000000000004,
            archived=True,
            date=BASE_TIME,
        ),
        FakeDialog(
            _channel(5, title="Team", megagroup=True, creator=True, is_admin=True),
            name="Team",
            dialog_id=-1000000000005,
            date=BASE_TIME,
        ),
    ]
    tg, fake = _make_tg(monkeypatch, tmp_path, dialogs)
    page = asyncio.run(tg.list_chats(10))

    assert fake.calls[0]["ignore_migrated"] is True
    assert not page.has_more
    assert page.next_cursor is None
    assert [(c.type, c.is_creator, c.is_admin, c.archived) for c in page.chats] == [
        ("user", False, False, False),
        ("bot", False, False, False),
        ("group", True, False, False),
        ("supergroup", True, True, False),
        ("channel", False, True, True),
    ]


def test_list_chats_filters_and_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1, username="alice"), name="Alice", dialog_id=1, date=BASE_TIME),
        FakeDialog(_group(2, title="My Group", creator=True), name="My Group", dialog_id=-2, date=BASE_TIME),
        FakeDialog(
            _channel(3, title="My Channel", username="mychan", creator=True),
            name="My Channel",
            dialog_id=-1000000000003,
            date=BASE_TIME,
        ),
        FakeDialog(
            _channel(4, title="Other Channel", username="other"),
            name="Other Channel",
            dialog_id=-1000000000004,
            date=BASE_TIME,
        ),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        created_channels = await tg.list_chats(10, chat_types=["CHANNEL"], creator_only=True)
        assert [c.name for c in created_channels.chats] == ["My Channel"]

        by_username = await tg.list_chats(10, search="MYCHAN")
        assert [c.name for c in by_username.chats] == ["My Channel"]

        by_title = await tg.list_chats(10, search="my group")
        assert [c.name for c in by_title.chats] == ["My Group"]

        with pytest.raises(ValueError, match="Unsupported chat type"):
            await tg.list_chats(10, chat_types=["invalid"])

    asyncio.run(_run())


def test_list_chats_pagination_beyond_50_no_duplicates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(
            _channel(i, title=f"Chan {i}", creator=(i % 3 == 0)),
            name=f"Chan {i}",
            dialog_id=-1000000000000 - i,
            date=BASE_TIME - timedelta(minutes=i),
            message_id=1000 - i,
        )
        for i in range(1, 66)
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = await tg.list_chats(25, cursor=cursor, creator_only=True)
            pages += 1
            collected.extend(c.name for c in page.chats)
            if not page.has_more:
                assert page.next_cursor is None
                break
            assert page.next_cursor is not None
            cursor = page.next_cursor

        expected = [f"Chan {i}" for i in range(3, 66, 3)]
        assert pages == 1
        assert collected == expected

        all_names: list[str] = []
        cursor = None
        while True:
            page = await tg.list_chats(5, cursor=cursor)
            all_names.extend(c.name for c in page.chats)
            if not page.has_more:
                break
            cursor = page.next_cursor

        assert all_names == [f"Chan {i}" for i in range(1, 66)]

    asyncio.run(_run())


def test_list_chats_pagination_handles_pinned_and_same_timestamp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    same_ts = BASE_TIME - timedelta(hours=1)
    dialogs = [
        FakeDialog(
            _group(1, title="Pinned Old", creator=True),
            name="Pinned Old",
            dialog_id=-1,
            pinned=True,
            date=BASE_TIME - timedelta(days=30),
        ),
        FakeDialog(_group(2, title="Pinned New"), name="Pinned New", dialog_id=-2, pinned=True, date=BASE_TIME),
        FakeDialog(_user(3), name="Recent 1", dialog_id=3, date=same_ts, message_id=10),
        FakeDialog(_user(4), name="Recent 2", dialog_id=4, date=same_ts, message_id=9),
        FakeDialog(_user(5), name="Older", dialog_id=5, date=same_ts - timedelta(seconds=1), message_id=8),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(10):
            page = await tg.list_chats(1, cursor=cursor)
            seen.extend(c.name for c in page.chats)
            if not page.has_more:
                assert page.next_cursor is None
                break
            cursor = page.next_cursor
        assert seen == ["Pinned Old", "Pinned New", "Recent 1", "Recent 2", "Older"]

    asyncio.run(_run())


def test_list_chats_policy_and_opaque_cursor_do_not_leak_denied(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret_id = -1000000000777
    dialogs = [
        FakeDialog(
            _channel(777, title="Bank Secret", username="secret_bank"),
            name="Bank Secret",
            dialog_id=secret_id,
            date=BASE_TIME,
        ),
        FakeDialog(_user(1, username="alice"), name="Alice", dialog_id=1, date=BASE_TIME - timedelta(minutes=1)),
    ]
    policy = Policy(deny=frozenset({ChatRef.parse("@secret_bank")}))
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs, policy=policy, max_scan_dialogs=1)

    async def _run() -> None:
        page1 = await tg.list_chats(10)
        assert page1.chats == []
        assert page1.has_more is True
        assert page1.next_cursor is not None
        assert "777" not in page1.next_cursor
        assert "secret_bank" not in page1.next_cursor

        page2 = await tg.list_chats(10, cursor=page1.next_cursor)
        assert [c.name for c in page2.chats] == ["Alice"]
        # Budget (max_scan_dialogs=1) is exhausted before scanning folder 1 (archive).
        assert page2.has_more is True
        assert page2.next_cursor is not None

        page3 = await tg.list_chats(10, cursor=page2.next_cursor)
        assert page3.chats == []
        assert not page3.has_more

    asyncio.run(_run())


def test_list_chats_cursor_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1), name="One", dialog_id=1, date=BASE_TIME),
        FakeDialog(_user(2), name="Two", dialog_id=2, date=BASE_TIME - timedelta(minutes=1)),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        with pytest.raises(ValueError, match="Invalid or expired cursor"):
            await tg.list_chats(1, cursor="nope")

        page_all = await tg.list_chats(1)
        assert page_all.next_cursor is not None
        with pytest.raises(ValueError, match="archived filter"):
            await tg.list_chats(1, cursor=page_all.next_cursor, archived=True)

    asyncio.run(_run())


def test_list_chats_archived_filter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1), name="Main Chat", dialog_id=1, archived=False, date=BASE_TIME),
        FakeDialog(_user(2), name="Archived Chat", dialog_id=2, archived=True, date=BASE_TIME),
    ]
    tg, fake = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        arch = await tg.list_chats(10, archived=True)
        assert [c.name for c in arch.chats] == ["Archived Chat"]
        assert fake.calls[-1]["archived"] is True

        main = await tg.list_chats(10, archived=False)
        assert [c.name for c in main.chats] == ["Main Chat"]
        assert fake.calls[-1]["archived"] is False

    asyncio.run(_run())


def test_list_chats_archived_none_walks_both_folders_without_duplicates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialogs = [
        FakeDialog(_user(1), name="Pinned Main", dialog_id=1, pinned=True, folder_id=None, date=BASE_TIME),
        FakeDialog(_user(2), name="Explicit Folder 0", dialog_id=2, folder_id=0, date=BASE_TIME - timedelta(minutes=1)),
        FakeDialog(_user(3), name="Archived One", dialog_id=3, folder_id=1, date=BASE_TIME - timedelta(minutes=2)),
        FakeDialog(_user(4), name="Archived Two", dialog_id=4, folder_id=1, date=BASE_TIME - timedelta(minutes=3)),
    ]
    tg, fake = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        # Both phases run in a single call when limit allows, never passing archived=None to Telethon.
        all_page = await tg.list_chats(10)
        assert [(c.name, c.archived) for c in all_page.chats] == [
            ("Pinned Main", False),
            ("Explicit Folder 0", False),
            ("Archived One", True),
            ("Archived Two", True),
        ]
        assert not all_page.has_more
        assert [c["archived"] for c in fake.calls] == [False, True]

        # archived=True excludes pinned main-folder dialogs returned by Telegram in folder_id=1.
        arch_page = await tg.list_chats(10, archived=True)
        assert [(c.name, c.archived) for c in arch_page.chats] == [
            ("Archived One", True),
            ("Archived Two", True),
        ]

        # archived=False reports folder_id == 0 dialogs as archived=False.
        main_page = await tg.list_chats(10, archived=False)
        assert [(c.name, c.archived) for c in main_page.chats] == [
            ("Pinned Main", False),
            ("Explicit Folder 0", False),
        ]

    asyncio.run(_run())


def test_list_chats_archived_none_cursor_boundary_handoff(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1), name="Main 1", dialog_id=1, folder_id=0, date=BASE_TIME),
        FakeDialog(_user(2), name="Main 2", dialog_id=2, folder_id=None, date=BASE_TIME - timedelta(minutes=1)),
        FakeDialog(_user(3), name="Arch 1", dialog_id=3, folder_id=1, date=BASE_TIME - timedelta(minutes=2)),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        page1 = await tg.list_chats(2)
        assert [c.name for c in page1.chats] == ["Main 1", "Main 2"]
        assert page1.has_more is True
        assert page1.next_cursor is not None

        with pytest.raises(ValueError, match="archived filter"):
            await tg.list_chats(2, cursor=page1.next_cursor, archived=True)

        page2 = await tg.list_chats(2, cursor=page1.next_cursor)
        assert [(c.name, c.archived) for c in page2.chats] == [("Arch 1", True)]
        assert page2.has_more is False
        assert page2.next_cursor is None

    asyncio.run(_run())


def test_list_chats_archived_none_scan_budget_shared_across_folders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialogs = [
        FakeDialog(_user(1), name="Main 1", dialog_id=1, folder_id=0, date=BASE_TIME),
        FakeDialog(_user(2), name="Main 2", dialog_id=2, folder_id=0, date=BASE_TIME - timedelta(minutes=1)),
        FakeDialog(_user(3), name="Arch 1", dialog_id=3, folder_id=1, date=BASE_TIME - timedelta(minutes=2)),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs, max_scan_dialogs=2)

    async def _run() -> None:
        page1 = await tg.list_chats(10)
        assert [c.name for c in page1.chats] == ["Main 1", "Main 2"]
        assert page1.has_more is True
        assert page1.next_cursor is not None

        page2 = await tg.list_chats(10, cursor=page1.next_cursor)
        assert [(c.name, c.archived) for c in page2.chats] == [("Arch 1", True)]
        assert page2.has_more is False

    asyncio.run(_run())


def test_is_archived_falls_back_when_raw_dialog_missing() -> None:
    from telegrom_mcp.client import _is_archived

    no_raw_true: Any = SimpleNamespace(dialog=None, archived=True)
    no_raw_false: Any = SimpleNamespace(dialog=None, archived=False)
    folder_zero: Any = SimpleNamespace(dialog=SimpleNamespace(folder_id=0), archived=True)
    folder_one: Any = SimpleNamespace(dialog=SimpleNamespace(folder_id=1), archived=False)

    assert _is_archived(no_raw_true) is True
    assert _is_archived(no_raw_false) is False
    assert _is_archived(folder_zero) is False
    assert _is_archived(folder_one) is True


def test_server_list_chats_returns_page_dict_and_maps_value_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dialogs = [
        FakeDialog(_channel(9, title="Mine", creator=True), name="Mine", dialog_id=-1000000000009, date=BASE_TIME)
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)
    monkeypatch.setattr(server, "_tg", tg)

    async def _run() -> None:
        res = await server.list_chats(limit=5, chat_types=["channel"], creator_only=True)
        assert res == {
            "chats": [
                {
                    "id": -1000000000009,
                    "name": "Mine",
                    "username": None,
                    "unread": 0,
                    "type": "channel",
                    "is_creator": True,
                    "is_admin": False,
                    "archived": False,
                }
            ],
            "has_more": False,
            "next_cursor": None,
        }

        with pytest.raises(ToolError, match="Unsupported chat type"):
            await server.list_chats(chat_types=["bogus"])

    asyncio.run(_run())


def test_list_chats_read_allowlist_and_bounded_iter_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dialogs = [
        FakeDialog(_user(1, username="allowed"), name="Allowed", dialog_id=1, date=BASE_TIME),
        FakeDialog(_user(2, username="other"), name="Other", dialog_id=2, date=BASE_TIME - timedelta(minutes=1)),
    ]
    policy = Policy(read_allow=frozenset({ChatRef.parse("@allowed")}))
    tg, fake = _make_tg(monkeypatch, tmp_path, dialogs, policy=policy, max_scan_dialogs=10)
    page = asyncio.run(tg.list_chats(5))
    assert [c.name for c in page.chats] == ["Allowed"]
    assert fake.calls[0]["limit"] == 11


def test_list_chats_channel_forbidden_and_date_none_pagination(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    forbidden_ch = ChannelForbidden(id=10, access_hash=1, title="Old Channel", broadcast=True)
    forbidden_sg = ChannelForbidden(id=11, access_hash=2, title="Old Group", megagroup=True)
    dialogs = [
        FakeDialog(forbidden_ch, name="Old Channel", dialog_id=-1000000000010, date=None),
        FakeDialog(_user(1), name="No Date 1", dialog_id=1, date=None),
        FakeDialog(forbidden_sg, name="Old Group", dialog_id=-1000000000011, date=None),
    ]
    tg, _ = _make_tg(monkeypatch, tmp_path, dialogs)

    async def _run() -> None:
        seen: list[tuple[str, str]] = []
        cursor: str | None = None
        for _ in range(5):
            page = await tg.list_chats(1, cursor=cursor)
            seen.extend((c.name, c.type) for c in page.chats)
            if not page.has_more:
                assert page.next_cursor is None
                break
            cursor = page.next_cursor
        assert seen == [("Old Channel", "channel"), ("No Date 1", "user"), ("Old Group", "supergroup")]

    asyncio.run(_run())
