import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from telegrom_mcp import server
from telegrom_mcp.client import GuardedTelegram
from telegrom_mcp.config import Settings
from telegrom_mcp.policy import Policy


def test_parse_args_defaults() -> None:
    args = server._parse_args([])
    assert args.transport == "stdio"
    assert args.host == "127.0.0.1"
    assert args.port == 8765
    assert args.path == "/mcp"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "localhost", "LOCALHOST"])
def test_parse_args_accepts_loopback_hosts(host: str) -> None:
    args = server._parse_args(["--transport", "streamable-http", "--host", host, "--port", "9000", "--path", "/tg"])
    assert args.transport == "streamable-http"
    assert args.host == host
    assert args.port == 9000
    assert args.path == "/tg"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.com"])  # noqa: S104
def test_parse_args_rejects_non_loopback_hosts(host: str) -> None:
    with pytest.raises(SystemExit, match="non-loopback"):
        server._parse_args(["--transport", "streamable-http", "--host", host])


@pytest.mark.parametrize("port", ["0", "65536"])
def test_parse_args_rejects_invalid_port(port: str) -> None:
    with pytest.raises(SystemExit, match="Port must be between"):
        server._parse_args(["--transport", "streamable-http", "--port", port])


def test_parse_args_rejects_invalid_path() -> None:
    with pytest.raises(SystemExit, match="must start with '/'"):
        server._parse_args(["--transport", "streamable-http", "--path", "mcp"])


def test_main_dispatches_stdio_and_streamable_http(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(server, "load_settings", lambda: None)
    monkeypatch.setattr(server.mcp, "run", lambda *a, **kw: calls.append((a, kw)))

    server.main([])
    server.main(["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8765", "--path", "/mcp"])

    assert calls == [
        (("stdio",), {}),
        (("streamable-http",), {"host": "127.0.0.1", "port": 8765, "streamable_http_path": "/mcp"}),
    ]


def test_connect_reports_clear_error_on_locked_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class LockedClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def connect(self) -> None:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", LockedClient)
    tg = GuardedTelegram(Settings(api_id=1, api_hash="h", session_path=tmp_path / "s", policy=Policy()))
    with pytest.raises(SystemExit, match=r"already in use.*streamable-http"):
        asyncio.run(tg.connect())


def test_connect_reraises_other_sqlite_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class BrokenClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def connect(self) -> None:
            raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", BrokenClient)
    tg = GuardedTelegram(Settings(api_id=1, api_hash="h", session_path=tmp_path / "s", policy=Policy()))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        asyncio.run(tg.connect())
