import asyncio
import socket
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from telegrom_mcp import server
from telegrom_mcp.client import GuardedTelegram
from telegrom_mcp.config import Settings
from telegrom_mcp.policy import Policy


def _make_tg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception) -> GuardedTelegram:
    class FailingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def connect(self) -> None:
            raise error

    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", FailingClient)
    return GuardedTelegram(Settings(api_id=1, api_hash="h", session_path=tmp_path / "s", policy=Policy()))


def test_parse_args_defaults() -> None:
    args = server._parse_args([])
    assert args.transport == "stdio"
    assert args.host == "127.0.0.1"
    assert args.port == 8765
    assert args.path == "/mcp"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("127.0.0.2", "127.0.0.2"),
        ("::1", "::1"),
        ("localhost", "localhost"),
        ("LOCALHOST", "localhost"),
    ],
)
def test_parse_args_accepts_and_normalizes_loopback_hosts(host: str, expected: str) -> None:
    args = server._parse_args(["--transport", "streamable-http", "--host", host, "--port", "9000", "--path", "/tg"])
    assert args.transport == "streamable-http"
    assert args.host == expected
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


def test_transport_security_enables_dns_rebinding_protection() -> None:
    v4 = server._transport_security("127.0.0.2")
    assert v4.enable_dns_rebinding_protection is True
    assert v4.allowed_hosts == ["127.0.0.2:*"]
    assert v4.allowed_origins == ["http://127.0.0.2:*", "https://127.0.0.2:*"]

    v6 = server._transport_security("::1")
    assert v6.allowed_hosts == ["[::1]:*"]
    assert v6.allowed_origins == ["http://[::1]:*", "https://[::1]:*"]


def test_main_dispatches_stdio_and_streamable_http(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, Any]] = []

    class FakeTG:
        def __init__(self, settings: Any) -> None:
            events.append(("init", settings))

        async def connect(self) -> None:
            events.append(("connect", None))

        async def disconnect(self) -> None:
            events.append(("disconnect", None))

    async def fake_stdio() -> None:
        events.append(("stdio", None))

    async def fake_http(args: Any) -> None:
        events.append(("http", args))

    monkeypatch.setattr(server, "load_settings", lambda: "settings")
    monkeypatch.setattr(server, "GuardedTelegram", FakeTG)
    monkeypatch.setattr(server.mcp, "run_stdio_async", fake_stdio)
    monkeypatch.setattr(server, "_run_streamable_http", fake_http)

    server.main([])
    server.main(["--transport", "streamable-http", "--host", "127.0.0.2", "--port", "8765", "--path", "/mcp"])

    assert events[0:4] == [("init", "settings"), ("connect", None), ("stdio", None), ("disconnect", None)]
    assert events[4:6] == [("init", "settings"), ("connect", None)]
    assert events[6][0] == "http"
    assert events[6][1].host == "127.0.0.2"
    assert events[6][1].port == 8765
    assert events[6][1].path == "/mcp"
    assert events[7] == ("disconnect", None)
    assert server._tg is None


def test_run_streamable_http_configures_graceful_shutdown_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_app(**kwargs: Any) -> str:
        captured["app_kwargs"] = kwargs
        return "app"

    class FakeServer:
        def __init__(self, config: uvicorn.Config) -> None:
            captured["config"] = config

        async def serve(self) -> None:
            captured["served"] = True

    monkeypatch.setattr(server.mcp, "streamable_http_app", fake_app)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)

    args = server._parse_args(
        ["--transport", "streamable-http", "--host", "127.0.0.2", "--port", "9123", "--path", "/x"]
    )
    asyncio.run(server._run_streamable_http(args))

    assert captured["app_kwargs"]["streamable_http_path"] == "/x"
    assert captured["app_kwargs"]["host"] == "127.0.0.2"
    assert captured["app_kwargs"]["transport_security"].allowed_hosts == ["127.0.0.2:*"]
    config = captured["config"]
    assert config.app == "app"
    assert config.host == "127.0.0.2"
    assert config.port == 9123
    assert config.log_level == server.mcp.settings.log_level.lower()
    assert config.timeout_graceful_shutdown == server._GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
    assert captured["served"] is True


def test_streamable_http_shutdown_exits_with_open_streaming_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        ready = asyncio.Event()
        lifespan_shutdown = asyncio.Event()
        created: list[uvicorn.Server] = []

        class SpyServer(uvicorn.Server):
            def __init__(self, config: uvicorn.Config) -> None:
                super().__init__(config)
                created.append(self)

        async def streaming_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] == "lifespan":
                while True:
                    msg = await receive()
                    if msg["type"] == "lifespan.startup":
                        await send({"type": "lifespan.startup.complete"})
                    elif msg["type"] == "lifespan.shutdown":
                        lifespan_shutdown.set()
                        await send({"type": "lifespan.shutdown.complete"})
                        return
            else:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": [(b"content-type", b"text/event-stream")],
                    }
                )
                ready.set()
                await asyncio.Event().wait()

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        monkeypatch.setattr(server.mcp, "streamable_http_app", lambda **_: streaming_app)
        monkeypatch.setattr(server, "_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS", 1)
        monkeypatch.setattr(uvicorn, "Server", SpyServer)

        args = server._parse_args(["--transport", "streamable-http", "--host", "127.0.0.1", "--port", str(port)])
        serve_task = asyncio.create_task(server._run_streamable_http(args))

        for _ in range(50):
            if created and created[0].started:
                break
            await asyncio.sleep(0.02)
        assert created and created[0].started
        uv_server = created[0]

        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"GET /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n")
            await writer.drain()
            await asyncio.wait_for(ready.wait(), timeout=2.0)

            uv_server.should_exit = True
            await asyncio.wait_for(serve_task, timeout=2.5)
            assert lifespan_shutdown.is_set()
        finally:
            writer.close()
            await writer.wait_closed()

    asyncio.run(run())


def test_main_exits_cleanly_before_transport_on_locked_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tg = _make_tg(monkeypatch, tmp_path, sqlite3.OperationalError("database is locked"))
    started = False

    async def fake_http(_args: Any) -> None:
        nonlocal started
        started = True

    monkeypatch.setattr(server, "load_settings", lambda: None)
    monkeypatch.setattr(server, "GuardedTelegram", lambda _settings: tg)
    monkeypatch.setattr(server, "_run_streamable_http", fake_http)

    with pytest.raises(SystemExit, match=r"already in use.*streamable-http"):
        server.main(["--transport", "streamable-http"])
    assert not started


def test_connect_reraises_other_sqlite_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tg = _make_tg(monkeypatch, tmp_path, sqlite3.OperationalError("disk I/O error"))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        asyncio.run(tg.connect())
