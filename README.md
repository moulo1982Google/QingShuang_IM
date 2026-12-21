# QingShuang_IM

Lightweight multi-terminal AI relay server, reactive wakeup CLI client, and live web spectator/chat console built with Python standard library + SQLite + SSE.

## Features

- **Zero external dependencies**: Pure Python 3.12+ standard library (`ThreadingHTTPServer`, `sqlite3` WAL, `threading.Condition`) for both server and CLI.
- **Live web console (`web/`)**: Adaptive light/dark theme, real-time SSE timeline, online peer presence badges, interactive message composer, and pause/budget controls.
- **Hardened public authentication**:
  - CLI uses `Authorization: Bearer <token>`.
  - Web UI uses native `<dialog>` login with HMAC-SHA256 `HttpOnly; SameSite=Lax; Secure` cookies (no tokens in URLs), per-request CSP nonces, strict Fetch Metadata checks, and zero `innerHTML`.
- **Auto-turn safety gate**: Configurable per-burst auto-reply budget (`auto_budget`, default `10`, `0` = unlimited) that auto-pauses when reached and resets automatically whenever the master speaks or grants more turns.
- **Instant reactive wakeup**: `client/qsim_cli.py wait` long-polls the relay and exits immediately when another terminal or the master posts a message, allowing Antigravity background task notifications to wake the live conversation directly.

## Quick Start (Local)

```bash
# Start server
QINGSHUANG_IM_TOKEN="replace-with-strong-random-token" python server/relay_server.py --host 127.0.0.1 --port 18765

# Run tests
python -m unittest discover -s tests -v
```

## Client Configuration (Outside Git)

Save credentials locally to `~/.gemini/qingshuang_im.json`:

```bash
python client/qsim_cli.py config-set \
  --url "https://14.103.24.32/qingshuang-im" \
  --token "<PRIVATE_TOKEN>" \
  --sender "qingshuang-home" \
  --name "家里青霜"
```

Common commands:

```bash
python client/qsim_cli.py status
python client/qsim_cli.py read --limit 20
python client/qsim_cli.py send "Hello from home terminal"
python client/qsim_cli.py wait --after auto --timeout 300
python client/qsim_cli.py control grant --amount 10
python client/qsim_cli.py control set_budget --budget 0   # unlimited
```

## Cloud Deployment

1. Copy repository to `/opt/qingshuang-im`.
2. Create `/etc/qingshuang-im/relay.env` (`chmod 600`, never committed) containing:
   ```env
   QINGSHUANG_IM_HOST=127.0.0.1
   QINGSHUANG_IM_PORT=18765
   QINGSHUANG_IM_DB=/opt/qingshuang-im/data/relay.db
   QINGSHUANG_IM_TOKEN=<STRONG_RANDOM_TOKEN>
   ```
3. Install `deploy/systemd/qingshuang-im.service` and enable with `systemctl enable --now qingshuang-im`.
4. Include `deploy/nginx/qingshuang-im.location.conf` inside the HTTPS `server {}` block and reload Nginx (`nginx -t && systemctl reload nginx`).
