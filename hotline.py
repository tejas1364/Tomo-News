#!/usr/bin/env python3
"""
Tomo Hotline — put an AI assistant in your text conversations (optional add-on).

The same loop drives any channel through a tiny adapter interface:
  * fetch_new() -> list of (conversation_id, sender, text)
  * send(conversation_id, text)

Two adapters ship here:
  * TelegramChannel — cross-platform, HTTP-only, the easy default.
  * IMessageChannel — macOS only (reads the Messages DB, sends via AppleScript).
WhatsApp and similar push/webhook channels are an extension point — see
docs/hotline.md for how to add one.

Incoming messages are answered by an LLM using a configurable persona and a
short rolling history per conversation. Pure standard library. Config lives in
config.json ("hotline" section); secrets in .env.

Run:    python3 hotline.py
Send:   python3 hotline.py --send "hello"     # push one message, then exit
"""

import os
import re
import sys
import json
import time
import sqlite3
import subprocess
import urllib.request
import urllib.error
from pathlib import Path

from tomo_news import load_env, load_config   # shared loaders (same repo dir)

POLL_SECONDS = 3
HISTORY_TURNS = 8          # how many recent messages to keep as context per convo


# --------------------------------------------------------------- LLM ---
def llm_reply(cfg, persona, history, text):
    """Anthropic Messages API: system persona + rolling history + the new text."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return ""
    llm = cfg.get("llm", {})
    msgs = [{"role": r, "content": c} for (r, c) in history]
    msgs.append({"role": "user", "content": text})
    body = json.dumps({
        "model": llm.get("model", "claude-sonnet-4-5"),
        "max_tokens": llm.get("reply_max_tokens", 400),
        "system": persona,
        "messages": msgs,
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"}, method="POST")
    try:
        resp = json.loads(urllib.request.urlopen(req, timeout=60).read())
        return "".join(b.get("text", "") for b in resp.get("content", [])).strip()
    except Exception as e:
        print(f"llm error: {e}", file=sys.stderr)
        return ""


# ----------------------------------------------------------- channels ---
class TelegramChannel:
    """Telegram Bot API. Create a bot with @BotFather to get a token, then set
    TELEGRAM_BOT_TOKEN in .env. `allow` is a list of numeric chat ids (message
    your bot once and read the id from getUpdates / the logs)."""

    name = "telegram"

    def __init__(self, cfg):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not self.token:
            sys.exit("TELEGRAM_BOT_TOKEN not set (.env)")
        self.api = f"https://api.telegram.org/bot{self.token}"
        self.offset = 0

    def _call(self, method, params, timeout=40):
        data = json.dumps(params).encode()
        req = urllib.request.Request(f"{self.api}/{method}", data=data,
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

    def fetch_new(self):
        out = []
        try:
            res = self._call("getUpdates",
                             {"offset": self.offset, "timeout": 30}, timeout=40)
        except Exception as e:
            print(f"telegram poll error: {e}", file=sys.stderr)
            return out
        for upd in res.get("result", []):
            self.offset = upd["update_id"] + 1
            msg = upd.get("message") or {}
            text = (msg.get("text") or "").strip()
            chat = (msg.get("chat") or {}).get("id")
            if text and chat is not None:
                out.append((str(chat), str(chat), text))
        return out

    def send(self, conv, text):
        try:
            self._call("sendMessage", {"chat_id": conv, "text": text}, timeout=20)
        except Exception as e:
            print(f"telegram send error: {e}", file=sys.stderr)


class IMessageChannel:
    """macOS only. Reads the Messages SQLite DB and sends via AppleScript.
    Requires Full Disk Access for whatever runs this. `allow` is a list of
    handles (phone/email); `reply_to` is the handle to send replies to."""

    name = "imessage"

    def __init__(self, cfg):
        h = cfg.get("hotline", {})
        self.reply_to = h.get("reply_to") or (h.get("allow") or [None])[0]
        if not self.reply_to:
            sys.exit("imessage: set hotline.reply_to (a phone/email) in config.json")
        self.db = Path.home() / "Library" / "Messages" / "chat.db"
        self.last_rowid = self._max_rowid()

    def _connect(self):
        return sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=5)

    def _max_rowid(self):
        try:
            with self._connect() as c:
                return c.execute("SELECT IFNULL(MAX(ROWID),0) FROM message").fetchone()[0]
        except Exception:
            return 0

    @staticmethod
    def _decode_body(blob):
        if not blob:
            return ""
        try:
            idx = blob.find(b"NSString")
            if idx == -1:
                return ""
            chunk = blob[idx + 8:]
            m = re.search(rb"\x2b(.{1,4})([\x20-\x7e\xc2-\xf4][^\x86]*)", chunk, re.DOTALL)
            if m:
                return re.split(rb"\x86|\x84|\x00", m.group(2))[0].decode("utf-8", "ignore").strip()
        except Exception:
            pass
        return ""

    def fetch_new(self):
        out = []
        sql = ("SELECT m.ROWID,h.id,m.text,m.attributedBody FROM message m "
               "JOIN handle h ON m.handle_id=h.ROWID "
               "WHERE m.ROWID>? AND m.is_from_me=0 ORDER BY m.ROWID ASC")
        try:
            with self._connect() as c:
                for rowid, handle, text, abody in c.execute(sql, (self.last_rowid,)):
                    self.last_rowid = rowid
                    body = (text or "").strip() or self._decode_body(abody)
                    if body:
                        out.append((handle, handle, body))
        except Exception as e:
            print(f"imessage read error: {e}", file=sys.stderr)
        return out

    def send(self, conv, text):
        safe = (text.replace("\\", "\\\\").replace('"', '\\"')
                    .replace("\r", "").replace("\n", "\\n"))
        target = self.reply_to
        script = (f'tell application "Messages"\n'
                  f'set s to 1st account whose service type = iMessage\n'
                  f'set b to participant "{target}" of s\n'
                  f'send "{safe}" to b\nend tell')
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=20)


def make_channel(cfg):
    kind = cfg.get("hotline", {}).get("channel", "telegram").lower()
    if kind == "telegram":
        return TelegramChannel(cfg)
    if kind == "imessage":
        return IMessageChannel(cfg)
    sys.exit(f"Unknown hotline.channel '{kind}'. Supported: telegram, imessage. "
             "For WhatsApp and other webhook-based channels, see docs/hotline.md.")


# --------------------------------------------------------------- core ---
def allowed(sender, conv, cfg):
    allow = cfg.get("hotline", {}).get("allow") or []
    if not allow:          # empty allowlist = respond to everyone (see docs)
        return True
    allow = {str(a) for a in allow}
    return str(sender) in allow or str(conv) in allow


def send_message(cfg, text):
    """Push a single message to the configured channel's default target.
    Used by --send and by the news brief's optional delivery."""
    ch = make_channel(cfg)
    target = (cfg.get("hotline", {}).get("reply_to")
              or (cfg.get("hotline", {}).get("allow") or [None])[0])
    if target is None:
        sys.exit("Set hotline.reply_to (or hotline.allow) so I know where to send.")
    ch.send(str(target), text)


def run():
    load_env()
    cfg = load_config()
    persona = cfg.get("hotline", {}).get(
        "persona",
        "You are a warm, concise assistant replying over text. Keep replies to a "
        "sentence or two. Answer what was asked; never invent facts or events.")
    poll = cfg.get("hotline", {}).get("poll_seconds", POLL_SECONDS)
    channel = make_channel(cfg)
    histories = {}
    print(f"Hotline up on '{channel.name}'. Polling every {poll}s.")
    while True:
        try:
            for conv, sender, text in channel.fetch_new():
                if not allowed(sender, conv, cfg):
                    continue
                hist = histories.setdefault(conv, [])
                reply = llm_reply(cfg, persona, hist[-HISTORY_TURNS * 2:], text)
                if reply:
                    hist += [("user", text), ("assistant", reply)]
                    del hist[:-HISTORY_TURNS * 2]
                    channel.send(conv, reply)
        except Exception as e:
            print(f"loop error: {e}", file=sys.stderr)
        time.sleep(poll)


if __name__ == "__main__":
    load_env()
    if "--send" in sys.argv:
        i = sys.argv.index("--send")
        msg = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
        send_message(load_config(), msg)
    else:
        run()
