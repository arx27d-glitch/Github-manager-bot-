"""Bot admin panel (English only): stats, users, ban/allow, broadcast, access mode, admins, logger group."""
import asyncio
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ghbot import storage
from ghbot.core import ADMINS, OWNERS, B, IsAdmin, Kb, ask, ctx, esc, on_input, show
from ghbot.emoji import e
from ghbot.logger import chat_id, tlog, tlog_wait, who

router = Router()
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())
PAGE = 8


def fmt_ts(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d %b %Y %H:%M UTC") if ts else "-"


async def admin_home(ev):
    s = await asyncio.to_thread(storage.stats)
    is_open = storage.get_setting("open", "1") == "1"
    text = (
        f"{e('crown')} <b>Admin Panel</b>\n\n"
        f"{e('user')} Users: <b>{s['total']}</b> • {e('lock')} With token: <b>{s['with_token']}</b>\n"
        f"{e('new')} New (24h): <b>{s['new24']}</b> • {e('bolt')} Active (24h): <b>{s['active24']}</b>\n"
        f"{e('no')} Banned: <b>{s['banned']}</b>\n\n"
        f"Access: <b>{'🌐 Open — anyone can use the bot' if is_open else '🔒 Closed — admins and allowed users only'}</b>"
    )
    kb = (
        Kb()
        .row(B("👥 Users", "adu:0", "user"), B("🔎 Find user", "adfind", "eye"))
        .row(B("📢 Broadcast", "adbc", "bell"), B("Close access" if is_open else "Open access", "adop", "lock"))
        .row(B("👑 Admins", "adm", "crown"), B("📝 Logger", "adlg", "chat"))
        .row(B("🏠 Home", "home"))
    )
    await show(ev, text, kb)


@router.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext):
    await state.clear()
    await admin_home(m)


@router.callback_query(F.data == "ad")
async def cb_ad(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await admin_home(c)


@router.callback_query(F.data == "adop")
async def cb_op(c: CallbackQuery):
    cur = storage.get_setting("open", "1")
    storage.set_setting("open", "0" if cur == "1" else "1")
    tlog(f"{e('gear')} <b>Access {'CLOSED' if cur == '1' else 'OPENED'}</b> — {who(c)}")
    await c.answer("Access changed")
    await admin_home(c)


# ------------------------------------------------------------------ users
@router.callback_query(F.data.startswith("adu:"))
async def cb_users(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    page = int(c.data.split(":")[1])
    rows = await asyncio.to_thread(storage.list_profiles, page * PAGE, PAGE + 1)
    more = len(rows) > PAGE
    kb = Kb()
    for r in rows[:PAGE]:
        icon_ = "🚫" if r["banned"] else ("🔑" if r["has_token"] else "👤")
        kb.row(B(f"{icon_} {(r['name'] or str(r['tg_id']))[:22]}" + (f" @{r['username']}" if r["username"] else ""), f"adx:{r['tg_id']}"))
    nav = []
    if page > 0:
        nav.append(B("⬅️ Prev", f"adu:{page - 1}"))
    if more:
        nav.append(B("Next ➡️", f"adu:{page + 1}"))
    if nav:
        kb.row(*nav)
    kb.row(B("⬅️ Admin", "ad"))
    await show(c, f"{e('user')} <b>Users</b> (page {page + 1})\n🔑 has token • 👤 no token • 🚫 banned", kb)


async def user_card(ev, uid: int):
    p = await asyncio.to_thread(storage.get_profile, uid)
    if not p:
        return await show(ev, f"{e('no')} User not found.", Kb().row(B("⬅️ Admin", "ad")))
    is_admin = uid in ADMINS
    lang = await asyncio.to_thread(storage.get_lang, uid)
    text = (
        f"{e('user')} <b>{esc(p['name'] or '-')}</b> @{esc(p['username'] or '-')}\n"
        f"ID: <code>{uid}</code>{'  👑 admin' if is_admin else ''} • lang: {esc(lang or '-')}\n"
        f"GitHub: <code>{esc(p['login'] or 'not connected')}</code>\n"
        f"Joined: {fmt_ts(p['joined'])}\nLast seen: {fmt_ts(p['last_seen'])}\n"
        f"Banned: <b>{'yes' if p['banned'] else 'no'}</b> • Allowed (closed mode): <b>{'yes' if p['allowed'] else 'no'}</b>"
    )
    kb = Kb()
    if not is_admin:
        kb.row(
            B("✅ Unban" if p["banned"] else "🚫 Ban", f"adf:banned:{uid}:{0 if p['banned'] else 1}", "no"),
            B("➖ Disallow" if p["allowed"] else "➕ Allow", f"adf:allowed:{uid}:{0 if p['allowed'] else 1}", "ok"),
        )
    if p["has_token"]:
        kb.row(B("🔌 Remove token", f"adt:{uid}", "lock"))
    kb.row(B("⬅️ Users", "adu:0"), B("Admin", "ad"))
    await show(ev, text, kb)


@router.callback_query(F.data.startswith("adx:"))
async def cb_user_card(c: CallbackQuery):
    await c.answer()
    await user_card(c, int(c.data.split(":")[1]))


@router.callback_query(F.data.startswith("adf:"))
async def cb_flag(c: CallbackQuery):
    _, field, uid, val = c.data.split(":")
    uid = int(uid)
    if uid in ADMINS:
        return await c.answer("Not allowed on admins", show_alert=True)
    await asyncio.to_thread(storage.set_flag, uid, field, val == "1")
    tlog(f"{e('gear')} <b>{field} = {val == '1'}</b> for <code>{uid}</code> — by {who(c)}")
    await c.answer("Done")
    await user_card(c, uid)


@router.callback_query(F.data.startswith("adt:"))
async def cb_rm_token(c: CallbackQuery):
    uid = int(c.data.split(":")[1])
    await asyncio.to_thread(storage.delete_token, uid)
    await asyncio.to_thread(storage.set_watch, uid, on=False)
    tlog(f"{e('no')} <b>Token removed by admin</b> for <code>{uid}</code> — {who(c)}")
    from ghbot.core import CTX

    CTX.pop(uid, None)
    await c.answer("Token removed")
    await user_card(c, uid)


@router.callback_query(F.data == "adfind")
async def cb_find(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "ad_find", f"{e('eye')} Send the user's <b>Telegram ID</b> or <b>@username</b>.", back="ad")


@on_input("ad_find")
async def in_find(m: Message, state, bot, a):
    if not m.text:
        return False
    p = await asyncio.to_thread(storage.find_profile, m.text)
    if not p and m.text.strip().isdigit():  # pre-create so admin can ban/allow before first /start
        await asyncio.to_thread(storage.set_flag, int(m.text.strip()), "banned", False)
        p = await asyncio.to_thread(storage.get_profile, int(m.text.strip()))
    if not p:
        await show(m, f"{e('no')} Not found (usernames only work for users who started the bot). Try again.")
        return False
    await user_card(m, p["tg_id"])
    return True


# ------------------------------------------------------------------ broadcast
@router.callback_query(F.data == "adbc")
async def cb_bc(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "ad_bc", f"{e('bell')} <b>Broadcast</b>\nSend the message for everyone (text, photo, file — formatting and premium emoji are kept).", back="ad")


@on_input("ad_bc")
async def in_bc(m: Message, state, bot, a):
    ctx(m.from_user.id)["bc"] = (m.chat.id, m.message_id)
    n = len(await asyncio.to_thread(storage.all_ids))
    kb = Kb().row(B(f"Send to {n} users", "adbcy", "ok"), B("Cancel", "ad", "no"))
    await show(m, f"{e('warn')} This message will be sent to <b>{n}</b> users. Confirm?", kb)
    return True


@router.callback_query(F.data == "adbcy")
async def cb_bc_send(c: CallbackQuery, bot: Bot):
    bc = ctx(c.from_user.id).pop("bc", None)
    if not bc:
        return await c.answer("Expired", show_alert=True)
    await c.answer("Sending…")
    ids = await asyncio.to_thread(storage.all_ids)
    ok = fail = 0
    for t in ids:
        for _ in range(2):
            try:
                await bot.copy_message(t, bc[0], bc[1])
                ok += 1
                break
            except TelegramRetryAfter as ex:
                await asyncio.sleep(ex.retry_after)
            except Exception:
                fail += 1
                break
        await asyncio.sleep(0.05)
    tlog(f"{e('bell')} <b>Broadcast</b> by {who(c)} — ✅ {ok} / ❌ {fail}")
    await show(c, f"{e('ok')} Broadcast done: ✅ {ok} • ❌ {fail}", Kb().row(B("⬅️ Admin", "ad")), new=True)


# ------------------------------------------------------------------ bot admins
@router.callback_query(F.data == "adm")
async def cb_admins(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    is_owner = c.from_user.id in OWNERS
    kb = Kb()
    lines = []
    for uid in sorted(ADMINS):
        p = await asyncio.to_thread(storage.get_profile, uid)
        label = (p["name"] if p and p["name"] else str(uid))[:24] + (f" @{p['username']}" if p and p["username"] else "")
        if uid in OWNERS:
            lines.append(f"🔒 <b>{esc(label)}</b> <code>{uid}</code> — owner")
        else:
            lines.append(f"👑 {esc(label)} <code>{uid}</code>")
            if is_owner:
                kb.row(B(f"🗑 Remove {label}", f"adr:{uid}", "no"))
    kb.row(B("➕ Add admin", "adadd", "ok")).row(B("⬅️ Admin", "ad"))
    note = "" if is_owner else "\n\n<i>Only owners (ADMIN_IDS) can remove admins.</i>"
    await show(c, f"{e('crown')} <b>Bot admins</b>\n\n" + "\n".join(lines) + note, kb)


@router.callback_query(F.data == "adadd")
async def cb_add_admin(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "ad_add", f"{e('crown')} <b>New admin</b>\nSend a Telegram ID (or @username if they started the bot).", back="adm")


@on_input("ad_add")
async def in_add_admin(m: Message, state, bot: Bot, a):
    if not m.text:
        return False
    t = m.text.strip()
    if t.lstrip("@").isdigit():
        uid = int(t.lstrip("@"))
    else:
        p = await asyncio.to_thread(storage.find_profile, t)
        if not p:
            await show(m, f"{e('no')} Username not found. Send a numeric ID.")
            return False
        uid = p["tg_id"]
    await asyncio.to_thread(storage.add_admin, uid, m.from_user.id)
    ADMINS.invalidate()
    tlog(f"{e('crown')} <b>Admin added</b> <code>{uid}</code> — by {who(m)}")
    try:
        await bot.send_message(uid, f"{e('crown')} You are now an admin of this bot. Use /admin")
    except Exception:
        pass
    await show(m, f"{e('ok')} <code>{uid}</code> is now an admin.", Kb().row(B("👑 Admins", "adm", "crown")))
    return True


@router.callback_query(F.data.startswith("adr:"))
async def cb_rm_admin(c: CallbackQuery, state: FSMContext):
    uid = int(c.data.split(":")[1])
    if c.from_user.id not in OWNERS:
        return await c.answer("Only owners can remove admins", show_alert=True)
    if uid in OWNERS:
        return await c.answer("Owners cannot be removed", show_alert=True)
    await asyncio.to_thread(storage.remove_admin, uid)
    ADMINS.invalidate()
    tlog(f"{e('no')} <b>Admin removed</b> <code>{uid}</code> — by {who(c)}")
    await c.answer("Removed")
    await cb_admins(c, state)


# ------------------------------------------------------------------ logger group
async def logger_menu(ev):
    cid = await asyncio.to_thread(chat_id)
    text = (
        f"{e('chat')} <b>Logger</b>\n\nStatus: <b>{'✅ ON — <code>' + str(cid) + '</code>' if cid else '❌ OFF'}</b>\n\n"
        "<b>Setup:</b>\n1. Create a group/channel and add the bot (channels: make it admin).\n"
        "2. Send <code>/setlog</code> there (admins only).\n"
        "Logged: new users, token connect/logout, repo/branch/release/file changes, uploads, merges, admin actions, errors. "
        "<b>Tokens are never logged.</b>"
    )
    kb = Kb().row(B("🧪 Test log", "adlt", "test"), B("🗑 Disable", "adlu", "no")).row(B("⬅️ Admin", "ad"))
    await show(ev, text, kb)


@router.callback_query(F.data == "adlg")
async def cb_logger(c: CallbackQuery):
    await c.answer()
    await logger_menu(c)


@router.callback_query(F.data == "adlt")
async def cb_log_test(c: CallbackQuery):
    ok = await tlog_wait(f"{e('test')} <b>Test log</b> — {who(c)}")
    await c.answer("✅ Sent" if ok else "❌ Log chat not set or bot is not in the group", show_alert=not ok)


@router.callback_query(F.data == "adlu")
async def cb_log_off(c: CallbackQuery):
    await asyncio.to_thread(storage.del_setting, "log_chat")
    await c.answer("Logger disabled (LOG_CHAT_ID env still applies if set)")
    await logger_menu(c)


@router.message(Command("setlog"))
async def cmd_setlog(m: Message):
    if m.chat.type == "private":
        return await show(m, f"{e('warn')} Send this command inside the <b>group/channel</b> that should receive logs (the bot must be a member).")
    await asyncio.to_thread(storage.set_setting, "log_chat", str(m.chat.id))
    await m.answer("✅ Logger set. Bot logs will appear here.")
    tlog(f"{e('ok')} <b>Logger enabled</b> in this chat — by {who(m)}")


@router.message(Command("unsetlog"))
async def cmd_unsetlog(m: Message):
    await asyncio.to_thread(storage.del_setting, "log_chat")
    await m.answer("🗑 Logger disabled.")
