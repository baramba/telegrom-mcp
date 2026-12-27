import pytest

from telegrom_mcp.config import load_proxy, parse_proxy


@pytest.mark.parametrize(
    ("url", "expected_type", "expected_addr", "expected_port"),
    [
        ("http://127.0.0.1:8080", "http", "127.0.0.1", 8080),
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


def test_parse_proxy_invalid_does_not_leak_credentials() -> None:
    with pytest.raises(ValueError, match="HTTP_PROXY") as exc:
        parse_proxy("https://alice:secret@127.0.0.1:8443", source="HTTP_PROXY")
    assert "secret" not in str(exc.value)
    assert "alice" not in str(exc.value)


def test_parse_proxy_requires_host_and_port() -> None:
    with pytest.raises(ValueError, match="ALL_PROXY"):
        parse_proxy("http://127.0.0.1", source="ALL_PROXY")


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
    res = load_proxy(
        {
            "TELEGRAM_PROXY": "socks5://127.0.0.1:1080",
            "ALL_PROXY": "http://127.0.0.1:9000",
            "https_proxy": "http://127.0.0.1:8080",
        }
    )
    assert res is not None and res["proxy_type"] == "socks5" and res["port"] == 1080
