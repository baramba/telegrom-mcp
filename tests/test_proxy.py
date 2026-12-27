from pathlib import Path
from typing import Any

import pytest

from telegrom_mcp.client import GuardedTelegram
from telegrom_mcp.config import Settings, load_proxy, load_settings, parse_proxy
from telegrom_mcp.policy import Policy


@pytest.mark.parametrize(
    ("url", "expected_type", "expected_addr", "expected_port"),
    [
        ("http://127.0.0.1:8080", "http", "127.0.0.1", 8080),
        ("http://[::1]:8080", "http", "::1", 8080),
        ("socks5://proxy.local:1080", "socks5", "proxy.local", 1080),
        ("socks5h://proxy.local:1080", "socks5", "proxy.local", 1080),
        ("socks4://proxy.local:1080", "socks4", "proxy.local", 1080),
        ("socks4a://proxy.local:1080", "socks4", "proxy.local", 1080),
    ],
)
def test_parse_proxy_schemes(url: str, expected_type: str, expected_addr: str, expected_port: int) -> None:
    assert parse_proxy(url) == {
        "proxy_type": expected_type,
        "addr": expected_addr,
        "port": expected_port,
        "rdns": True,
        "username": None,
        "password": None,
    }


def test_parse_proxy_auth_unquoted() -> None:
    assert parse_proxy("http://user%40ex:p%3Ass@127.0.0.1:3128") == {
        "proxy_type": "http",
        "addr": "127.0.0.1",
        "port": 3128,
        "rdns": True,
        "username": "user@ex",
        "password": "p:ss",
    }


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://alice:secret@127.0.0.1:8443",
        "http://alice:secret@127.0.0.1",
        "http://alice:secret@127.0.0.1:0",
        "http://alice:secret@127.0.0.1:99999",
        "http://alice:secret@127.0.0.1:abc",
        "http://alice:secret@[::1:8080",
    ],
)
def test_parse_proxy_invalid_does_not_leak_credentials(bad_url: str) -> None:
    with pytest.raises(ValueError, match="HTTP_PROXY") as exc:
        parse_proxy(bad_url, source="HTTP_PROXY")
    assert exc.value.__cause__ is None
    assert "secret" not in str(exc.value)
    assert "alice" not in str(exc.value)


def test_load_proxy_precedence_and_empty_skipped() -> None:
    assert load_proxy({}) is None
    assert load_proxy({"HTTP_PROXY": "  ", "http_proxy": "http://127.0.0.1:8080"}) == {
        "proxy_type": "http",
        "addr": "127.0.0.1",
        "port": 8080,
        "rdns": True,
        "username": None,
        "password": None,
    }
    res_lower = load_proxy({"telegram_proxy": "socks5://127.0.0.1:1080", "ALL_PROXY": "http://127.0.0.1:9000"})
    assert res_lower is not None and res_lower["proxy_type"] == "socks5" and res_lower["port"] == 1080
    res_upper = load_proxy(
        {
            "TELEGRAM_PROXY": "socks4://127.0.0.1:1081",
            "telegram_proxy": "socks5://127.0.0.1:1080",
        }
    )
    assert res_upper is not None and res_upper["proxy_type"] == "socks4" and res_upper["port"] == 1081


def test_load_settings_exits_cleanly_on_invalid_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TELEGRAM_API_ID", "12345")
    monkeypatch.setenv("TELEGRAM_API_HASH", "deadbeef")
    monkeypatch.setenv("TELEGRAM_PROXY", "http://alice:secret@127.0.0.1:0")
    monkeypatch.delenv("telegram_proxy", raising=False)
    monkeypatch.setattr("telegrom_mcp.config.CONFIG_DIR", tmp_path)
    with pytest.raises(SystemExit, match="TELEGRAM_PROXY") as exc:
        load_settings()
    assert "secret" not in str(exc.value)


def test_guarded_telegram_forwards_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, session: str, api_id: int, api_hash: str, *, proxy: Any = None) -> None:
            captured["proxy"] = proxy

    monkeypatch.setattr("telegrom_mcp.client.TelegramClient", FakeClient)
    proxy = parse_proxy("http://127.0.0.1:8080")
    GuardedTelegram(Settings(api_id=1, api_hash="h", session_path=tmp_path / "s", policy=Policy(), proxy=proxy))
    assert captured["proxy"] == proxy
