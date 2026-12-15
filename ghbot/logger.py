"""Bot logger: sends activity logs to a Telegram group/channel.

Log chat is taken from the DB (set via /setlog inside the group) or LOG_CHAT_ID env.
Tokens are NEVER logged.
"""
import asyncio
import html
import logging
import os

from ghbot import storage
from ghbot.emoji import strip_premium

_bot = None
_tasks: set = set()


def init(bot) -> None:
    global _bot
    _bot = bot


def esc(x) -> str:
    return html.escape(str(x))


def who(ev) -> str:
    """Clickable user tag from a Message / CallbackQuery / User."""
    u = getattr(ev, "from_user", None) or ev
    name = " ".join(x for x in (getattr(u, "first_name", None), getattr(u, "last_name", None)) if x) or str(u.id)
    un = f" @{esc(u.username)}" if getattr(u, "username", None) else ""
    return f'<a href="tg://user?id={u.id}">{esc(name)}</a>{un} (<code>{u.id}</code>)'


def chat_id() -> int | None:
    v = (storage.get_setting("log_chat", "") or os.getenv("LOG_CHAT_ID", "")).strip()
    return int(v) if v.lstrip("-").isdigit() else None


async def _send(text: str) -> bool:
    if not _bot:
        return False
    try:
        cid = await asyncio.to_thread(chat_id)
        if not cid:
            return False
    except Exception:
        return False
    for attempt in range(3):
        try:
            await _bot.send_message(cid, text[:4000], disable_web_page_preview=True)
            return True
        except Exception as ex:
            s = str(ex).lower()
            if "emoji" in s or "entit" in s or "can't parse" in s:
                text = strip_premium(text)
                continue
            retry = getattr(ex, "retry_after", None)
            if retry:
                await asyncio.sleep(retry)
                continue
            logging.warning("log send failed: %s", ex)
            return False
    return False


def tlog(text: str) -> None:
    """Fire-and-forget log line."""
    logging.info("LOG: %s", text.replace("\n", " | ")[:300])
    try:
        t = asyncio.get_running_loop().create_task(_send(text))
    except RuntimeError:
        return
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def tlog_wait(text: str) -> bool:
    return await _send(text)
