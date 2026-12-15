"""Pieces shared by the AI assistant (handlers/ai.py) and the AI agent (handlers/agent.py)."""
import os
import re
import time

from ghbot.core import ADMINS, esc

MAX_INPUT = 12000  # characters of code / diff / message sent per request

_usage: dict[int, tuple[str, int]] = {}  # uid -> (day, count), resets on restart
busy: set[int] = set()                   # users with a running AI request


def _used_today(uid: int) -> int:
    day, n = _usage.get(uid, ("", 0))
    return n if day == time.strftime("%Y-%m-%d") else 0


def quota_exhausted(uid: int) -> bool:
    """Daily AI limit per user (AI_DAILY_LIMIT, admins are unlimited)."""
    return uid not in ADMINS and _used_today(uid) >= int(os.getenv("AI_DAILY_LIMIT", "20"))


def use_quota(uid: int) -> None:
    _usage[uid] = (time.strftime("%Y-%m-%d"), _used_today(uid) + 1)


def to_html(text: str, size: int = 3000) -> list[str]:
    """Split the answer into Telegram-sized parts; ``` blocks become <pre>."""
    parts, cur, length, code = [], "", 0, False
    for i, seg in enumerate(text.split("```")):
        code = i % 2 == 1
        if code:
            seg = re.sub(r"^[\w+#.-]*\n", "", seg)
        while seg:
            take = seg[: size - length]
            seg = seg[len(take):]
            cur += f"<pre>{esc(take)}</pre>" if code else esc(take)
            length += len(take)
            if length >= size:
                parts.append(cur)
                cur, length = "", 0
    if cur.strip():
        parts.append(cur)
    return parts or ["-"]
