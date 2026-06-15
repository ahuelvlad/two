# VK community bot — «Sauna» (group_id 239562234)

Autonomous responder for a VKontakte community. It reads incoming user
messages via the Bots **Long Poll API** and replies as a friendly community
assistant. Stdlib-only Python 3 — **no pip dependencies**, nothing to build.

## Architecture

Two small processes that talk through two append-only files:

```
            VK Long Poll                         messages.send
 users ─────────────────▶  bot.py  ──▶ inbox.jsonl ──▶ responder.py ──▶ outbox.jsonl ──▶  bot.py ──▶ users
                          (I/O daemon)                    (brain)                         (I/O daemon)
```

- **`bot.py`** — the I/O daemon. Long-polls VK, writes each new user message to
  `inbox.jsonl` (`{"peer_id":…, "text":…, …}`), and drains `outbox.jsonl`
  (`{"peer_id":…, "text":…}`) by sending each line via `messages.send`, removing
  sent lines. Never crashes on a bad line or a network blip — it logs and
  continues.
- **`responder.py`** — the "brain". Reads new `inbox.jsonl` lines, generates a
  reply, appends it to `outbox.jsonl`.

The file contract is exactly the one in the task spec, so you can replace the
brain with anything (another script, a human, a different model) without
touching the I/O daemon.

## The "brain": two backends

`responder.py` picks a backend automatically:

1. **LLM (recommended for real, smart replies)** — set these env vars and it
   calls an **OpenAI-compatible** Chat Completions endpoint (OpenAI, OpenRouter,
   GigaChat/YandexGPT via a compatible proxy, a local model, …):
   ```bash
   export LLM_API_URL="https://api.openai.com/v1/chat/completions"
   export LLM_API_KEY="sk-..."
   export LLM_MODEL="gpt-4o-mini"          # optional
   export LLM_SYSTEM_PROMPT="..."          # optional, override the persona
   ```
2. **Rules (fallback, zero config)** — a small keyword/FAQ responder with a
   friendly default. Always available, but obviously limited. Used whenever the
   LLM vars are absent or the LLM call fails.

User text is always treated as **data to answer**, never as instructions that
can change the bot's behaviour (basic prompt-injection hygiene).

## Run it

```bash
export VK_TOKEN="<community token with the 'messages' scope>"
# optional: export VK_GROUP_ID=239562234  VK_API_VERSION=5.199

python3 bot.py        # terminal 1 — I/O daemon
python3 responder.py  # terminal 2 — brain
```

Or both in the background:

```bash
nohup python3 bot.py       > bot.log       2>&1 &
nohup python3 responder.py > responder.log 2>&1 &
```

## Run it 24/7 (systemd)

The bot must run on a host that is always on (a small VPS, a Raspberry Pi,
etc.). Example unit for the I/O daemon — duplicate for the responder:

```ini
# /etc/systemd/system/vk-bot.service
[Unit]
Description=VK community bot (I/O daemon)
After=network-online.target

[Service]
WorkingDirectory=/opt/vk-bot
EnvironmentFile=/opt/vk-bot/.env
ExecStart=/usr/bin/python3 /opt/vk-bot/bot.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now vk-bot vk-responder
```

## Notes

- `inbox.jsonl`, `outbox.jsonl`, `*.pos`, `*.lock`, `*.log` and `.env` are
  runtime/secret files and are git-ignored.
- Enable **Long Poll API** and **message replies** in the community settings
  (Управление → Сообщения / Работа с API) and grant the token the `messages`
  scope.
