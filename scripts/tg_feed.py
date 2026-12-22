#!/usr/bin/env python3
"""抓取 Telegram 群消息（Bot API getUpdates），追加到 results/tg_feed.jsonl（data/ 在本仓库被 .gitignore 忽略）。

令牌只从环境变量 TELEGRAM_BOT_TOKEN 读取，任何时候都不打印令牌或完整请求地址。
getUpdates 只保留约 24 小时未取走的更新，所以要定时（每小时）运行。
只用标准库，无需额外依赖。

只收 @ChengeTG（交易员陈哥美股）和 @BtcMiaTchrTG（比特币米娅老师）。不存图片，只用 has_photo / media 标出附件。
每行字段：chat_username、chat_title、message_id、date_utc、from、text（文字或图片说明）、
has_photo、media、forward_from、reply_to_message_id、fetched_at_utc。
results/tg_feed_state.json 存 getUpdates 的 offset。本仓库公开，抓到的群消息公开可见。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEED = ROOT / "results" / "tg_feed.jsonl"
STATE = ROOT / "results" / "tg_feed_state.json"

# 只保留这些群（用户名，不区分大小写）
WATCH = {
    "chengetg": "交易员陈哥美股",
    "btcmiatchrtg": "比特币米娅老师",
}

MEDIA_KEYS = ["photo", "video", "animation", "document", "audio", "voice",
              "video_note", "sticker", "poll"]


def log(msg):
    print(f"[tg_feed] {msg}", flush=True)


def api(token, method, params):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as e:
        # 只报状态码和 Telegram 的说明，不带地址
        try:
            desc = json.load(e).get("description", "")
        except Exception:
            desc = ""
        raise RuntimeError(f"{method} 失败：HTTP {e.code} {desc}".strip()) from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"{method} 网络错误：{type(e.reason).__name__}") from None
    if not body.get("ok"):
        raise RuntimeError(f"{method} 返回错误：{body.get('description', '')}")
    return body["result"]


def display_name(user):
    if not user:
        return ""
    name = " ".join(x for x in [user.get("first_name"), user.get("last_name")] if x)
    return name or user.get("username") or ""


def forward_info(msg):
    origin = msg.get("forward_origin")
    if origin:
        t = origin.get("type")
        if t == "user":
            return display_name(origin.get("sender_user"))
        if t == "hidden_user":
            return origin.get("sender_user_name", "")
        if t in ("chat", "channel"):
            chat = origin.get("chat") or origin.get("sender_chat") or {}
            name = chat.get("title", "")
            if chat.get("username"):
                name += f" (@{chat['username']})"
            return name
    # 旧字段兜底
    if msg.get("forward_from_chat"):
        chat = msg["forward_from_chat"]
        name = chat.get("title", "")
        if chat.get("username"):
            name += f" (@{chat['username']})"
        return name
    if msg.get("forward_from"):
        return display_name(msg["forward_from"])
    if msg.get("forward_sender_name"):
        return msg["forward_sender_name"]
    return None


def to_record(msg):
    chat = msg.get("chat") or {}
    uname = (chat.get("username") or "").lower()
    if uname not in WATCH:
        return None
    sender = display_name(msg.get("from"))
    if msg.get("sender_chat"):
        sender = msg["sender_chat"].get("title", sender)
    media = [k for k in MEDIA_KEYS if k in msg]
    rec = {
        "chat_username": chat.get("username"),
        "chat_title": chat.get("title") or WATCH[uname],
        "message_id": msg.get("message_id"),
        "date_utc": datetime.fromtimestamp(msg.get("date", 0), timezone.utc)
                            .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "from": sender,
        "text": msg.get("text") or msg.get("caption") or "",
        "has_photo": "photo" in msg,
        "media": media,
        "forward_from": forward_info(msg),
        "reply_to_message_id": (msg.get("reply_to_message") or {}).get("message_id"),
        "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return rec


def load_seen():
    seen = set()
    if FEED.exists():
        with FEED.open(encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    seen.add(((r.get("chat_username") or "").lower(), r.get("message_id")))
                except Exception:
                    continue
    return seen


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        log("没有设置 TELEGRAM_BOT_TOKEN，跳过本次抓取。")
        return 0

    state = {}
    if STATE.exists():
        state = json.loads(STATE.read_text(encoding="utf-8"))
    offset = state.get("offset")

    seen = load_seen()
    new_records = []
    other_chats = {}
    total_updates = 0

    for _ in range(50):  # 最多 5000 条，防止死循环
        params = {"timeout": 0, "limit": 100,
                  "allowed_updates": json.dumps(["message", "channel_post"])}
        if offset is not None:
            params["offset"] = offset
        updates = api(token, "getUpdates", params)
        if not updates:
            break
        total_updates += len(updates)
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or u.get("channel_post")
            if not msg:
                continue
            rec = to_record(msg)
            if rec is None:
                c = msg.get("chat") or {}
                key = c.get("username") or c.get("title") or str(c.get("id"))
                other_chats[key] = other_chats.get(key, 0) + 1
                continue
            k = (rec["chat_username"].lower(), rec["message_id"])
            if k in seen:
                continue
            seen.add(k)
            new_records.append(rec)
        time.sleep(0.3)

    FEED.parent.mkdir(parents=True, exist_ok=True)
    if new_records:
        new_records.sort(key=lambda r: (r["date_utc"], r["message_id"]))
        with FEED.open("a", encoding="utf-8") as f:
            for r in new_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    per_chat = {}
    for r in new_records:
        per_chat[r["chat_username"]] = per_chat.get(r["chat_username"], 0) + 1

    # 只有 offset 前进时才写状态文件，没有新更新就不产生提交
    if offset is not None and offset != state.get("offset"):
        state["offset"] = offset
        state["updated_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    log(f"收到更新 {total_updates} 条，新增群消息 {len(new_records)} 条：{per_chat or '无'}")
    if other_chats:
        # 公开仓库的日志可见，只报数量，不报聊天名
        log(f"忽略了 {sum(other_chats.values())} 条来自其他聊天的消息")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        log(str(e))
        sys.exit(1)
