import asyncio
import io
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from telegrom_mcp import server
from telegrom_mcp.client import AccessDenied, GuardedTelegram
from telegrom_mcp.config import Settings, load_config, load_media_dirs
from telegrom_mcp.policy import ChatRef, Policy

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF_BYTES = b"GIF89a" + b"\x00" * 16
WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBP" + b"\x00" * 12

FRIEND_ENTITY = SimpleNamespace(id=100, username="friend", first_name="Friend", last_name=None, bot=False)
BANK_ENTITY = SimpleNamespace(id=200, username="bank_bot", first_name="Bank", last_name=None, bot=True)


class FakeTelegramClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.sent_messages: list[dict[str, Any]] = []
        self.sent_files: list[dict[str, Any]] = []
        self._next_id = 1

    async def get_entity(self, chat: str | int) -> Any:
        if chat in (100, "friend", "@friend"):
            return FRIEND_ENTITY
        if chat in (200, "bank_bot", "@bank_bot"):
            return BANK_ENTITY
        raise ValueError("unknown")

    async def send_message(
        self, entity: Any, text: str, *, reply_to: int | None = None, link_preview: bool = False
    ) -> Any:
        msg_id = self._next_id
        self._next_id += 1
        self.sent_messages.append({"entity": entity, "text": text, "reply_to": reply_to, "link_preview": link_preview})
        return SimpleNamespace(id=msg_id)

    async def send_file(
        self,
        entity: Any,
        file: Any,
        *,
        caption: str | None = None,
        reply_to: int | None = None,
        force_document: bool = False,
    ) -> Any:
        msg_id = self._next_id
        self._next_id += 1
        data = file.read() if hasattr(file, "read") else file
        name = getattr(file, "name", None)
        self.sent_files.append(
            {
                "entity": entity,
                "is_bytes_io": isinstance(file, io.BytesIO),
                "data": data,
                "name": name,
                "caption": caption,
                "reply_to": reply_to,
                "force_document": force_document,
            }
        )
        return SimpleNamespace(id=msg_id)


def _make_tg(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    media_dirs: tuple[Path, ...] = (),
    send_rate_per_minute: int = 10,
    max_image_bytes: int = 1024,
    max_message_chars: int = 4000,
    policy: Policy | None = None,
) -> tuple[GuardedTelegram, FakeTelegramClient]:
    fake = FakeTelegramClient()
    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", lambda *a, **kw: fake)
    monkeypatch.setattr("telegrom_mcp.client.utils.get_peer_id", lambda entity: entity.id)
    pol = policy or Policy(
        deny=frozenset({ChatRef.parse("@bank_bot")}),
        send_allow=frozenset({ChatRef.parse(100)}),
    )
    settings = Settings(
        api_id=1,
        api_hash="h",
        session_path=tmp_path / "session",
        policy=pol,
        media_dirs=media_dirs,
        send_rate_per_minute=send_rate_per_minute,
        max_image_bytes=max_image_bytes,
        max_message_chars=max_message_chars,
    )
    return GuardedTelegram(settings), fake


def test_load_media_dirs_defaults_and_validation(tmp_path: Path) -> None:
    assert load_media_dirs(tmp_path / "missing.toml") == ()

    cfg = tmp_path / "config.toml"
    cfg.write_text("[send]\nallow = [100]\n")
    assert load_media_dirs(cfg) == ()

    media = tmp_path / "media"
    cfg.write_text(f'[send]\nallow = [100]\nmedia_dirs = ["{media}"]\n')
    assert load_media_dirs(cfg) == (media,)

    cfg.write_text('[send]\nmedia_dirs = ["relative/path"]\n')
    with pytest.raises(ValueError, match="absolute paths"):
        load_media_dirs(cfg)

    cfg.write_text('[send]\nmedia_dirs = ["   "]\n')
    with pytest.raises(ValueError, match="must not be empty"):
        load_media_dirs(cfg)

    cfg.write_text('[send]\nmedia_dirs = "not-a-list"\n')
    with pytest.raises(ValueError, match="list of directory path strings"):
        load_media_dirs(cfg)

    cfg.write_text(f'[send]\nallow = [100]\nmedia_dirs = ["{media}"]\n')
    policy, dirs = load_config(cfg)
    assert dirs == (media,)
    assert policy.send_allow == frozenset({ChatRef.parse(100)})

    cfg.write_text('send = "invalid"\n')
    with pytest.raises(ValueError, match="send section must be a table"):
        load_config(cfg)


@pytest.mark.parametrize(
    ("filename", "content", "expected_name"),
    [
        ("cat.png", PNG_BYTES, "image.png"),
        ("dog.jpg", JPG_BYTES, "image.jpg"),
        ("bird.JPEG", JPG_BYTES, "image.jpg"),
        ("anim.gif", GIF_BYTES, "image.gif"),
        ("meme.webp", WEBP_BYTES, "image.webp"),
    ],
)
def test_send_image_happy_path_all_formats(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    content: bytes,
    expected_name: str,
) -> None:
    media = tmp_path / "media"
    sub = media / "sub"
    sub.mkdir(parents=True)
    img = sub / filename
    img.write_bytes(content)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    msg_id = asyncio.run(tg.send_image(100, str(img), caption="look", reply_to=42))

    assert msg_id == 1
    assert len(fake.sent_files) == 1
    sent = fake.sent_files[0]
    assert sent["is_bytes_io"] is True
    assert sent["data"] == content
    assert sent["name"] == expected_name
    assert sent["caption"] == "look"
    assert sent["reply_to"] == 42
    assert sent["force_document"] is False


def test_send_image_blank_caption_normalized_to_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    img = media / "ok.png"
    img.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    asyncio.run(tg.send_image(100, str(img), caption="   "))
    assert fake.sent_files[0]["caption"] is None


def test_send_image_disabled_when_media_dirs_empty(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    img = tmp_path / "ok.png"
    img.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=())

    async def fail_get_entity(_chat: str | int) -> Any:
        raise AssertionError("get_entity must not be called when media_dirs is empty")

    monkeypatch.setattr(fake, "get_entity", fail_get_entity)
    with pytest.raises(AccessDenied, match="disabled"):
        asyncio.run(tg.send_image(100, str(img)))
    assert fake.sent_files == []


def test_send_image_enforces_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    img = media / "ok.png"
    img.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    with pytest.raises(AccessDenied, match="not allowed"):
        asyncio.run(tg.send_image(200, str(img)))
    assert fake.sent_files == []


def test_send_image_rejects_outside_traversal_and_missing_with_same_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    secret = tmp_path / "secret.png"
    secret.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    candidates = [
        str(secret),
        f"{media}/../secret.png",
        f"{media}/sub/../ok.png",
        str(media / "missing.png"),
        "relative.png",
        f"{media}/ok.png\x00.txt",
        "",
    ]
    for path in candidates:
        with pytest.raises(AccessDenied) as exc_info:
            asyncio.run(tg.send_image(100, path))
        msg = str(exc_info.value)
        assert msg == "Image path is not allowed"
        assert str(tmp_path) not in msg
        assert "secret" not in msg
    assert fake.sent_files == []


def test_send_image_rejects_symlinks_and_parent_escape(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    sub = media / "sub"
    sub.mkdir(parents=True)
    real_in = sub / "real.png"
    real_in.write_bytes(PNG_BYTES)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_img = outside_dir / "leak.png"
    outside_img.write_bytes(PNG_BYTES)

    leaf_escape = media / "escape.png"
    leaf_escape.symlink_to(outside_img)
    leaf_internal = media / "alias.png"
    leaf_internal.symlink_to(real_in)
    dir_escape = media / "dir_link"
    dir_escape.symlink_to(outside_dir)
    dir_internal = media / "internal_dir_link"
    dir_internal.symlink_to(sub)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    for path in (leaf_escape, leaf_internal, dir_escape / "leak.png", dir_internal / "real.png"):
        with pytest.raises(AccessDenied, match=r"^Image path is not allowed$"):
            asyncio.run(tg.send_image(100, str(path)))
    assert fake.sent_files == []


def test_send_image_rejects_non_regular_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    subdir = media / "folder.png"
    subdir.mkdir(parents=True)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    with pytest.raises(AccessDenied, match=r"^Image path is not allowed$"):
        asyncio.run(tg.send_image(100, str(subdir)))

    if hasattr(os, "mkfifo"):
        pipe = media / "pipe.png"
        os.mkfifo(pipe)
        with pytest.raises(AccessDenied, match=r"^Image path is not allowed$"):
            asyncio.run(tg.send_image(100, str(pipe)))

    assert fake.sent_files == []


def test_send_image_rejects_disallowed_extension_and_spoofed_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    svg = media / "vector.svg"
    svg.write_text("<svg></svg>")
    spoof = media / "not_really.png"
    spoof.write_bytes(b"SECRET_TEXT_DATA")
    empty = media / "empty.png"
    empty.write_bytes(b"")

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    with pytest.raises(ValueError, match="Unsupported image format"):
        asyncio.run(tg.send_image(100, str(svg)))
    with pytest.raises(ValueError, match="Unsupported image format"):
        asyncio.run(tg.send_image(100, str(media / "nonexistent.env")))
    with pytest.raises(ValueError, match="does not match"):
        asyncio.run(tg.send_image(100, str(spoof)))
    with pytest.raises(ValueError, match="does not match"):
        asyncio.run(tg.send_image(100, str(empty)))
    assert fake.sent_files == []


def test_send_image_rejects_oversized_file_and_long_caption(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    big = media / "big.png"
    big.write_bytes(PNG_BYTES + b"\x00" * 100)
    ok = media / "ok.png"
    ok.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,), max_image_bytes=32, max_message_chars=10)
    with pytest.raises(ValueError, match="at most 32 bytes"):
        asyncio.run(tg.send_image(100, str(big)))
    with pytest.raises(ValueError, match="at most 10 characters"):
        asyncio.run(tg.send_image(100, str(ok), caption="x" * 11))
    assert fake.sent_files == []


def test_send_image_shares_rate_limit_with_send_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    img = media / "ok.png"
    img.write_bytes(PNG_BYTES)

    tg, fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,), send_rate_per_minute=2)
    assert asyncio.run(tg.send_message(100, "hello")) == 1
    assert asyncio.run(tg.send_image(100, str(img))) == 2
    with pytest.raises(AccessDenied, match="rate limit"):
        asyncio.run(tg.send_image(100, str(img)))
    with pytest.raises(AccessDenied, match="rate limit"):
        asyncio.run(tg.send_message(100, "third"))
    assert len(fake.sent_messages) == 1
    assert len(fake.sent_files) == 1


def test_server_send_image_tool_wraps_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    img = media / "ok.png"
    img.write_bytes(PNG_BYTES)

    tg, _fake = _make_tg(monkeypatch, tmp_path, media_dirs=(media,))
    monkeypatch.setattr(server, "_tg", tg)

    res = asyncio.run(server.send_image("100", str(img), caption="hi"))
    assert res == {"message_id": 1}

    with pytest.raises(ToolError, match="Image path is not allowed"):
        asyncio.run(server.send_image("100", str(tmp_path / "outside.png")))
