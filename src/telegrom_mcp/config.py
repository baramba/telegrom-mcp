"""Configuration: credentials from the environment, access policy from a TOML file."""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict
from urllib.parse import unquote, urlparse

from telegrom_mcp.policy import ChatRef, Policy

CONFIG_DIR = Path(os.environ.get("TELEGROM_HOME", "~/.config/telegrom-mcp")).expanduser()


class ProxyConfig(TypedDict):
    proxy_type: str
    addr: str
    port: int
    rdns: bool
    username: str | None
    password: str | None


_PROXY_ENV_VARS = (
    "TELEGRAM_PROXY",
    "telegram_proxy",
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)

_PROXY_SCHEMES = {
    "http": "http",
    "socks4": "socks4",
    "socks4a": "socks4",
    "socks5": "socks5",
    "socks5h": "socks5",
}


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    session_path: Path
    policy: Policy
    proxy: ProxyConfig | None = None
    max_message_chars: int = 4000
    max_read_limit: int = 50
    max_scan_dialogs: int = 500
    send_rate_per_minute: int = 10


def parse_proxy(url: str, source: str = "proxy") -> ProxyConfig:
    """Parse a proxy URL into the dict format accepted by Telethon / python-socks."""
    try:
        parsed = urlparse(url.strip())
        proxy_type = _PROXY_SCHEMES.get(parsed.scheme.lower())
        if proxy_type is None:
            raise ValueError(f"Unsupported proxy scheme in {source}; expected http, socks4, or socks5")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        if str(exc).startswith("Unsupported proxy scheme"):
            raise
        raise ValueError(f"Invalid proxy URL in {source}") from None
    if not hostname or not port:
        raise ValueError(f"Invalid proxy URL in {source}: host and port are required")
    return {
        "proxy_type": proxy_type,
        "addr": hostname,
        "port": port,
        "rdns": True,
        "username": unquote(parsed.username) if parsed.username is not None else None,
        "password": unquote(parsed.password) if parsed.password is not None else None,
    }


def load_proxy(env: Mapping[str, str] | None = None) -> ProxyConfig | None:
    """Read proxy settings from environment variables in standard precedence order."""
    src = os.environ if env is None else env
    for name in _PROXY_ENV_VARS:
        value = src.get(name, "").strip()
        if value:
            return parse_proxy(value, source=name)
    return None


def _refs(values: list[str | int]) -> frozenset[ChatRef]:
    return frozenset(ChatRef.parse(v) for v in values)


def load_policy(path: Path) -> Policy:
    """Missing file -> read-only for every chat, sending disabled."""
    if not path.exists():
        return Policy()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    read, send = raw.get("read", {}), raw.get("send", {})
    return Policy(
        deny=_refs(raw.get("deny", [])),
        read_allow=_refs(read.get("allow", [])),
        send_allow=_refs(send.get("allow", [])),
    )


def load_settings() -> Settings:
    try:
        api_id = int(os.environ["TELEGRAM_API_ID"])
        api_hash = os.environ["TELEGRAM_API_HASH"]
    except KeyError as exc:
        raise SystemExit(f"Environment variable {exc.args[0]} is required") from exc
    try:
        proxy = load_proxy()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    os.umask(0o077)  # session files must never be group/world readable
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        session_path=CONFIG_DIR / "session",
        policy=load_policy(CONFIG_DIR / "config.toml"),
        proxy=proxy,
    )
