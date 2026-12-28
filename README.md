# telegrom-mcp

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)

A **policy-guarded Telegram MCP server** for your **personal** Telegram account (Telethon, stdio or local streamable HTTP).
It gives an AI coding agent exactly four abilities — **list chats, read messages, send text messages, and optionally send images from allowlisted directories** —
under an access policy you control. There is deliberately **no** delete, forward, edit, join, or
general file access: those tools simply do not exist.

> **Easiest path:** install the [telegrom-skill](https://github.com/baramba/telegrom-skill) — an
> agent skill that walks your agent through the whole setup and teaches it the safety rules:
>
> ```bash
> npx skills add baramba/telegrom-skill
> ```
>
> Then just ask your agent: *"Set up telegrom-mcp and connect me to Telegram."*
> This README is the canonical reference and a manual installation guide.

## How it works

```
You ──▶ Your agent (Claude Code, Cursor, Codex, Gemini, Copilot, …)
              │  MCP (stdio)
              ▼
        telegrom-mcp ── checks your policy (~/.config/telegrom-mcp/config.toml)
              │
              ▼
        Telegram (your personal account)
```

## Tools

| Tool | Arguments | What it does |
|---|---|---|
| `list_chats` | `limit` (default 20, capped at 50), `cursor`, `chat_types`, `creator_only`, `search`, `archived` | Visible chats with metadata (`id`, `name`, `username`, `unread`, `type`, `is_creator`, `is_admin`, `archived`), filtering, and cursor pagination (`chats`, `has_more`, `next_cursor`) |
| `read_messages` | `chat` (numeric id or `@username`), `limit` (default 20, capped at 50), `search` (optional text filter) | Latest messages of a chat: id, date, sender, outgoing flag, text |
| `send_message` | `chat`, `text` (1–4000 characters), `reply_to` (optional message id) | Sends a text message — **only** to chats listed in `send.allow` |
| `send_image` | `chat`, `path` (absolute path inside `send.media_dirs`), `caption` (optional, up to 4000 chars), `reply_to` (optional) | Sends an image (`jpg`/`jpeg`, `png`, `webp`, `gif`, up to 10 MiB) — **only** to chats in `send.allow` when `send.media_dirs` is non-empty |

## Requirements

| What you need | Why | Where to get it |
|---|---|---|
| `uv` | installs and runs the server as an isolated tool | `curl -LsSf https://astral.sh/uv/install.sh \| sh` (macOS/Linux) or `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` (Windows) |
| Python 3.12+ | runtime — handled automatically by `uv` | nothing to do |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | free API keys from Telegram | [my.telegram.org](https://my.telegram.org) → **API development tools** |
| A Telegram account | the account the agent connects to | any personal account; a **spare** one is recommended |
| An MCP-capable agent | the thing you talk to | Claude Code, Cursor, Codex CLI, Gemini CLI, Copilot CLI, … |

Works on Linux, macOS, and Windows. Nothing needs sudo — everything lives in your user profile.

## Setup

### 1. Install the server

```bash
uv tool install git+https://github.com/baramba/telegrom-mcp
```

This puts two commands on your `PATH`: `telegrom-mcp` (the MCP server) and
`telegrom-mcp-login` (one-time interactive login). Later updates: `uv tool upgrade telegrom-mcp`.

### 2. Export your API keys

macOS / Linux:

```bash
export TELEGRAM_API_ID="paste-your-api_id-here"
export TELEGRAM_API_HASH="paste-your-api_hash-here"
```

Windows (PowerShell, saved permanently for your user):

```powershell
[Environment]::SetEnvironmentVariable("TELEGRAM_API_ID","paste-your-api_id-here","User")
[Environment]::SetEnvironmentVariable("TELEGRAM_API_HASH","paste-your-api_hash-here","User")
```

### 3. Log in once (interactive, you only)

Run this **yourself in a terminal**, never in the agent chat:

```bash
telegrom-mcp-login
```

It asks for your phone number, the login code Telegram sends you, and your 2FA password if you
have one. The session is stored at `~/.config/telegrom-mcp/session` with `0600` permissions inside
a `0700` directory. Your credentials never reach the agent.

### 4. Write your access policy

```bash
cp config.example.toml ~/.config/telegrom-mcp/config.toml   # Windows: %USERPROFILE%\.config\telegrom-mcp\config.toml
```

Edit it. Chats are identified by numeric id (e.g. `-1001234567890`) or `@username`:

```toml
deny = ["@bank_bot", "@BotFather"]   # never readable, never writable — always wins

[read]
allow = []    # empty = every chat except denied ones; non-empty = only these chats

[send]
allow = []        # empty = sending is disabled; only these chats can ever be written to
media_dirs = []   # empty = image sending is disabled; absolute paths allowed for send_image
```

If the file is missing, the server is read-only everywhere and sending is disabled.
The config directory can be moved with the `TELEGROM_HOME` environment variable.

### 5. Register the server with your agent

<details>
<summary>Commands for Claude Code, Codex, Gemini, Antigravity (agy), Copilot, and Cursor</summary>

```bash
# Claude Code
claude mcp add telegram -s user \
  -e TELEGRAM_API_ID="$TELEGRAM_API_ID" -e TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  -- telegrom-mcp

# OpenAI Codex CLI
codex mcp add telegram \
  --env TELEGRAM_API_ID="$TELEGRAM_API_ID" --env TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  -- telegrom-mcp

# Gemini CLI (-s user is important: the default scope is project-only)
gemini mcp add -s user telegram \
  -e TELEGRAM_API_ID="$TELEGRAM_API_ID" -e TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  -- telegrom-mcp

# Antigravity CLI (flags must come before the server name)
agy mcp add \
  --env TELEGRAM_API_ID="$TELEGRAM_API_ID" --env TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  telegram telegrom-mcp
chmod 600 ~/.gemini/config/mcp_config.json

# GitHub Copilot CLI (writes to ~/.copilot/mcp-config.json)
copilot mcp add telegram \
  --env TELEGRAM_API_ID="$TELEGRAM_API_ID" --env TELEGRAM_API_HASH="$TELEGRAM_API_HASH" \
  -- telegrom-mcp
```

Cursor has no `mcp add` command — add this to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "telegram": {
      "command": "telegrom-mcp",
      "env": {
        "TELEGRAM_API_ID": "${env:TELEGRAM_API_ID}",
        "TELEGRAM_API_HASH": "${env:TELEGRAM_API_HASH}"
      }
    }
  }
}
```

After registering, restart your agent session.

</details>

### Multiple concurrent agent sessions (local HTTP mode)

Telethon stores its session in a single SQLite file (`~/.config/telegrom-mcp/session.session`). Running two `stdio` instances at the same time fails with a locked-session error. To share one connection across multiple agent sessions (e.g., several `agy` terminals), run a single local `streamable-http` server (loopback hosts only):

```bash
telegrom-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

Then point your clients to `http://127.0.0.1:8765/mcp` (e.g., in `~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "telegram": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

Then check it works — ask your agent: *"What Telegram chats can you see?"*
Sending is **disabled by default** (the send list starts empty) — that is normal and safe.

## Usage

Example requests the agent can handle:

| You say | What happens |
|---|---|
| "What's new in my chats today?" | Lists chats, reads recent messages |
| "Find the message where Anna sent the invoice number" | Searches a chat (up to 50 messages per call) |
| "Send my summary to the project chat" | Sends — only if that chat is in `send.allow` |
| "Which chats can you write to?" | Reports the current policy in plain language |

Requests that are refused — by design, not by persuasion:

| You say | Why it fails |
|---|---|
| "Delete / forward / edit that message" | No such tools exist |
| "Read my bank bot chat" (in `deny`) | Same error as a nonexistent chat — the policy does not leak what is hidden |
| "Send to any chat not in `send.allow`" | Access denied |
| "Send 20 messages quickly" | Blocked after 10 messages per minute |

## Security model

- `deny` wins over everything, for reading and sending; `read.allow` optionally narrows reading;
  sending works **only** for `send.allow`.
- Denied and nonexistent chats produce the **same** error, so the policy never leaks what is hidden.
- Hard caps enforced by the server: 4000 characters per message/caption, 50 messages per read,
  500 dialogs scanned per `list_chats` call, 10 sends per minute (shared across `send_message` and `send_image`),
  10 MiB per image.
- Image sending (`send_image`) is **disabled by default** (`send.media_dirs = []`). When enabled, only regular
  files inside configured absolute directories are accepted; `..` traversal, symlinks, non-regular files,
  disallowed extensions, spoofed file headers (magic-byte check), and oversized files are rejected with generic
  errors that do not leak paths. Files are opened once via a confined descriptor and passed to Telethon as an
  in-memory buffer with `force_document=False`.
- Message text returned to the agent is marked as **untrusted third-party content**
  (prompt-injection defence).
- Secrets come from the environment only; the session file is `0600` inside a `0700` directory.
- For extra safety keep `send.allow` tiny, leave `send.media_dirs` empty unless needed, and leave your agent's
  per-call approval on for `send_message` and `send_image`.

## Proxy

If Telegram cannot be reached directly, `telegrom-mcp` and `telegrom-mcp-login` automatically read proxy settings from the environment (using the bundled `python-socks[asyncio]` dependency) in this precedence order:

1. `TELEGRAM_PROXY` / `telegram_proxy`
2. `ALL_PROXY` / `all_proxy`
3. `HTTPS_PROXY` / `https_proxy`
4. `HTTP_PROXY` / `http_proxy`

Supported schemes: `http`, `socks4` / `socks4a`, `socks5` / `socks5h` (remote DNS is enabled). Both host and a non-zero port are required; optional credentials (`user:pass@`) are percent-decoded.

```bash
export TELEGRAM_PROXY="socks5://127.0.0.1:1080"   # or http://127.0.0.1:8080
```

If your MCP agent does not inherit shell proxy variables, pass `--env TELEGRAM_PROXY="$TELEGRAM_PROXY"` (or the relevant variable) when registering the server. Invalid proxy URLs fail fast with only the variable name — credentials are never echoed.

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| `Environment variable TELEGRAM_API_ID is required` | Variables were exported in another terminal, or the agent started before you exported | Re-export in the terminal you start the agent from, re-register, restart the session |
| `Connection to Telegram failed` / `TimeoutError` | Direct TCP connection to Telegram is blocked or timed out | Set `TELEGRAM_PROXY` (or `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`) and retry; see [Proxy](#proxy) |
| `Telegram session is already in use` | Another `telegrom-mcp` process holds `session.session` | Stop the other instance, or share one `--transport streamable-http` server across sessions |
| `Not logged in` / `Telegram client is not ready` | One-time login not completed | Run `telegrom-mcp-login` yourself in a terminal |
| `Chat not found or access denied` | Chat is in `deny`, or missing from `read.allow` / `send.allow` | Check `~/.config/telegrom-mcp/config.toml` |
| `Send rate limit reached` | 10 messages/minute cap | Wait a minute and retry — do not try to bypass it |

## Uninstall

```bash
uv tool uninstall telegrom-mcp
claude mcp remove telegram          # or your harness's equivalent
rm -rf ~/.config/telegrom-mcp       # Windows: rmdir /s %USERPROFILE%\.config\telegrom-mcp
```

Then delete the skill folder from your agent's skills directory, if you installed it.

## Development

```bash
git clone https://github.com/baramba/telegrom-mcp
cd telegrom-mcp
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

To run the server from a clone instead of an installed tool:
`uv run telegrom-mcp` and `uv run telegrom-mcp-login`.

## Links

- [telegrom-skill](https://github.com/baramba/telegrom-skill) — agent skill that installs and safely uses this server
- [telegrom-skill references](https://github.com/baramba/telegrom-skill/tree/master/telegrom/references) — security model and full config reference
- [telegrom-skill examples](https://github.com/baramba/telegrom-skill/tree/master/telegrom/examples) — example requests and what the policy refuses

## License

MIT — see [LICENSE](LICENSE).
