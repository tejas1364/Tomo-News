# Hotline — AI in your text conversations (optional)

`hotline.py` is an optional companion to Tomo News. It does two things:

1. **Receive the brief as a text** — the daily job can message you the headline +
   link when a new edition publishes (no separate process needed).
2. **Chat with an AI over text** — run the hotline as a small daemon and it
   answers incoming messages on your chosen channel using an LLM with a persona
   you define.

It is **channel-agnostic**. A tiny adapter interface drives the whole thing:

```python
class Channel:
    def fetch_new(self): ...   # -> list of (conversation_id, sender, text)
    def send(self, conversation_id, text): ...
```

Two adapters ship in the box: **Telegram** (cross-platform, the easy default)
and **iMessage** (macOS). Anything else is a new adapter — see the bottom.

---

## Option 1 — Receive the brief as a Telegram message

No daemon required; this piggybacks on the normal `tomo_news.py` run.

1. In Telegram, message **@BotFather**, send `/newbot`, follow the prompts, and
   copy the **bot token**. Put it in `.env`:
   ```
   TELEGRAM_BOT_TOKEN=123456:ABC-...
   ```
2. Open a chat with your new bot and send it any message (so it can message you
   back). Get your numeric **chat id**: run `python3 hotline.py` once and send
   the bot a message — the loop logs incoming chats — or visit
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read `message.chat.id`.
3. Put the chat id in `config.json`:
   ```json
   "notify": { "telegram": { "chat_id": "123456789" } }
   ```

Now every `python3 tomo_news.py` that deploys also texts you the brief link.

---

## Option 2 — Run the Hotline (AI replies to your texts)

Configure the `hotline` block in `config.json`:

```json
"hotline": {
  "channel": "telegram",
  "persona": "You are a warm, concise assistant replying over text...",
  "allow": ["123456789"],
  "reply_to": "",
  "poll_seconds": 3
}
```

- `channel`: `telegram` or `imessage`.
- `persona`: the system prompt that defines the assistant's voice and rules.
- `allow`: who it will respond to (Telegram chat ids, or iMessage handles). **An
  empty list means it replies to everyone who messages it** — set this unless
  you want an open bot.
- `reply_to`: (iMessage only) the handle to send replies to.
- `poll_seconds`: how often to check for new messages.

Run it:

```bash
python3 hotline.py            # start the daemon
python3 hotline.py --send "test"   # push one message and exit
```

It keeps a short rolling history per conversation for context. Requires
`ANTHROPIC_API_KEY` in `.env` (replies use the same model as the brief).

### Telegram channel
Use the bot token + chat id from Option 1. That's it.

### iMessage channel (macOS)
Set `"channel": "imessage"` and `"reply_to": "+15551234567"` (or an email).
Whatever runs `hotline.py` needs **Full Disk Access** (System Settings →
Privacy & Security) to read the Messages database, and the Mac must be signed
into iMessage. `allow` is a list of handles permitted to talk to it.

> Note: iMessage has no official API; this reads the local SQLite DB and sends
> via AppleScript. It only works on a Mac that's signed in and awake.

---

## Adding another channel (WhatsApp, Slack, SMS, …)

Implement the two-method `Channel` interface and add it to `make_channel()`.

Pollable channels (you can ask for new messages) fit the loop directly, like
Telegram's `getUpdates`. **Push/webhook channels — WhatsApp (Meta Cloud API or
Twilio), Slack Events, inbound SMS — deliver messages to a URL you host**, so
they need a small web server to receive them rather than the poll loop. The
clean pattern there is: run a tiny HTTP endpoint that, on each inbound message,
calls `llm_reply(...)` and the channel's send API. Outbound-only delivery (e.g.
texting yourself the brief via Twilio) is just a `send()` and works without a
receiver.
