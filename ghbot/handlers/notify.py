"""Notification settings screen (the polling itself lives in notifier.py)."""
import asyncio

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from ghbot import storage
from ghbot.core import B, Kb, need_gh, show, tf, wl
from ghbot.emoji import e
from ghbot.logger import tlog

router = Router()
DEFAULTS = {"notif": True, "followers": True, "stars": True, "forks": True, "cc": False}
LABELS = {"notif": "nt.f_notif", "followers": "nt.f_followers", "stars": "nt.f_stars", "forks": "nt.f_forks", "cc": "nt.f_cc"}


def _flag(w: dict, key: str) -> bool:
    return bool(w.get(key, DEFAULTS[key]))


async def show_settings(ev):
    t = tf(ev)
    uid = ev.from_user.id
    w = await asyncio.to_thread(storage.get_watch, uid) or {}
    on = bool(w.get("on"))
    kb = Kb().row(B(("🟢 " if on else "🔴 ") + t("nt.master"), "nt:on", "bell"))
    for key in DEFAULTS:
        kb.row(B(("✅ " if _flag(w, key) else "⬜ ") + t(LABELS[key]), f"nt:{key}"))
    kb.row(B(t("btn.home"), "home"))
    await show(ev, t("nt.title", status=t("nt.status_on") if on else t("nt.status_off")), kb)


@router.callback_query(F.data == "nt")
async def cb_nt(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_settings(c)


@router.callback_query(F.data.startswith("nt:"))
async def cb_nt_toggle(c: CallbackQuery):
    uid = c.from_user.id
    key = c.data.split(":")[1]
    w = await asyncio.to_thread(storage.get_watch, uid) or {}
    if key == "on":
        if not w.get("on"):
            if not await need_gh(c):
                return await c.answer()
            # (re)start: baseline is rebuilt on the next poll so old activity is not replayed
            await asyncio.to_thread(storage.set_watch, uid, on=True, init=False, last_notif=None)
            tlog(f"{e('bell')} <b>Notifications enabled</b> — {wl(c)}")
        else:
            await asyncio.to_thread(storage.set_watch, uid, on=False)
            tlog(f"{e('bell')} <b>Notifications disabled</b> — {wl(c)}")
    elif key in DEFAULTS:
        await asyncio.to_thread(storage.set_watch, uid, **{key: not _flag(w, key)})
        if key != "cc":  # new baseline for the toggled category
            await asyncio.to_thread(storage.set_watch, uid, init=False)
    await c.answer("✅")
    await show_settings(c)
