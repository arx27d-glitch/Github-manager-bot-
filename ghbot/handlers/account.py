"""Start, home menu, language, GitHub token login, account settings, co-admins (delegates)."""
import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message

from ghbot import storage
from ghbot.core import (ADMINS, B, CTX, LANG, LANG_PROMPT, Kb, acting_owner, ask, ctx, err_text, esc, lang_kb,
                  need_gh, on_input, safe_send, show, tf)
from ghbot.github_api import GitHub
from ghbot.i18n import LANGS, tr
from ghbot.logger import tlog, who
from ghbot.emoji import e

router = Router()

HELP_VIDEO = Path(__file__).resolve().parents[2] / "help_video.mp4"  # repo root
_video_id = None  # Telegram file_id, so the video is uploaded only once per run


async def send_help_video(msg: Message):
    global _video_id
    if not HELP_VIDEO.is_file():
        return
    try:
        sent = await msg.answer_video(_video_id or FSInputFile(HELP_VIDEO))
        if sent.video:
            _video_id = sent.video.file_id
    except Exception as ex:  # help text must still work if the video fails
        logging.warning("Help video not sent: %s", ex)


# ------------------------------------------------------------------ home
async def home(ev):
    uid = ev.from_user.id
    t = tf(ev)
    owner = acting_owner(uid)
    login = await asyncio.to_thread(storage.get_login, owner)
    kb = Kb()
    if login:
        text = t("home.title") + "\n\n<blockquote>" + t("home.account", login=esc(login)) + "</blockquote>"
        kb.row(B(t("btn.repos"), "rps", "case"))
        kb.row(B(t("btn.newrepo"), "nr", "new"))
        kb.row(B(t("btn.profile"), "pf", "user"), B(t("btn.inbox"), "ib", "bell"))
        kb.row(B(t("btn.starred"), "ss", "star"), B(t("btn.network"), "fw:followers", "heart"))
        kb.row(B(t("btn.search"), "sr", "eye"), B(t("btn.gists"), "gl", "spark"))
        kb.row(B(t("btn.orgs"), "og", "globe"), B(t("btn.copilot"), "cp", "brain"))
        kb.row(B(t("btn.ai"), "ai", "brain"))
        if owner != uid:
            text += "\n" + t("home.acting", login=esc(login))
            kb.row(B(t("btn.back_mine"), "sa:0", "back"))
        else:
            kb.row(B(t("btn.notify"), "nt", "bell"), B(t("btn.account"), "acc", "gear"))
    else:
        text = t("home.welcome")
        kb.row(B(t("btn.connect"), "login", "lock"))
    if owner == uid:
        shared = await asyncio.to_thread(storage.owners_of, uid)
        if shared:
            kb.row(B(t("btn.shared"), "sa", "ninja"))
    kb.row(B(t("btn.help"), "help", "bulb"), B(t("btn.language"), "langm", "globe"))
    if uid in ADMINS:
        kb.row(B(t("btn.admin"), "ad", "crown"))
    links = (("👑 Owner", "OWNER_URL"), ("💬 Support", "SUPPORT_URL"), ("📢 Updates", "UPDATE_URL"))
    kb.row(*[B(name, url=os.getenv(var)) for name, var in links if os.getenv(var)])
    await show(ev, text, kb)


@router.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    await state.clear()
    await home(m)


@router.callback_query(F.data == "home")
async def cb_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await home(c)


@router.message(Command("cancel"))
async def cmd_cancel(m: Message, state: FSMContext):
    await state.clear()
    t = tf(m)
    await show(m, t("cancelled"), Kb().row(B(t("btn.home"), "home")))


@router.message(Command("menu"))
async def cmd_menu(m: Message, state: FSMContext):
    await state.clear()
    await home(m)


# ------------------------------------------------------------------ language
@router.callback_query(F.data == "langm")
async def cb_langm(c: CallbackQuery):
    await c.answer()
    await show(c, LANG_PROMPT, lang_kb())


@router.callback_query(F.data.startswith("lang:"))
async def cb_lang(c: CallbackQuery, state: FSMContext):
    lang = c.data.split(":")[1]
    await c.answer()
    if lang not in LANGS:
        return
    await asyncio.to_thread(storage.set_lang, c.from_user.id, lang)
    LANG[c.from_user.id] = lang
    await state.clear()
    await home(c)


# ------------------------------------------------------------------ help
@router.callback_query(F.data == "help")
async def cb_help(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    await send_help_video(c.message)
    await show(c, t("help.text") + "\n\n" + t("help.ai"), Kb().row(B(t("btn.home"), "home")),
               new=HELP_VIDEO.is_file())


# ------------------------------------------------------------------ token login / logout
@router.callback_query(F.data == "login")
async def cb_login(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "token", tf(c)("login.prompt"))


@on_input("token")
async def in_token(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    token = m.text.strip()
    try:
        await m.delete()
    except Exception:
        pass
    try:
        me = await GitHub(token).me()
    except Exception as ex:
        await show(m, err_text(ex, t) + "\n\n" + t("login.retry"))
        return False
    await asyncio.to_thread(storage.save_token, m.from_user.id, token, me["login"])
    CTX.pop(m.from_user.id, None)
    tlog(f"{e('lock')} <b>Token connected</b> — {who(m)}\nGitHub: <code>{esc(me['login'])}</code>")
    await show(m, t("login.ok", login=esc(me["login"])))
    await home(m)
    return True


@router.callback_query(F.data == "acc")
async def cb_acc(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    uid = c.from_user.id
    login = storage.get_login(uid)
    kb = (
        Kb()
        .row(B(t("btn.token_change"), "login", "lock"), B(t("btn.logout"), "logout", "no"))
        .row(B(t("btn.token_info"), "tinfo", "gear"), B(t("btn.coadmins"), "dg", "crown"))
        .row(B(t("btn.home"), "home"))
    )
    await show(c, t("acc.text", login=esc(login or "-")), kb)


@router.callback_query(F.data == "logout")
async def cb_logout(c: CallbackQuery):
    uid = c.from_user.id
    tlog(f"{e('no')} <b>Logout</b> — {who(c)} (GitHub <code>{esc(storage.get_login(uid))}</code>)")
    await asyncio.to_thread(storage.delete_token, uid)
    await asyncio.to_thread(storage.set_watch, uid, on=False)
    CTX.pop(uid, None)
    await c.answer(tf(c)("logout.done"))
    await home(c)


@router.callback_query(F.data == "tinfo")
async def cb_tinfo(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    g = await need_gh(c)
    if not g:
        return
    try:
        me, scopes, remaining, limit = await g.me_scopes()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "acc")))
    text = t(
        "tinfo.text", login=esc(me["login"]), scopes=esc(scopes or "(fine-grained token)"),
        remaining=esc(remaining), limit=esc(limit), plan=esc((me.get("plan") or {}).get("name", "-")),
        repos=me.get("public_repos", 0), private=me.get("total_private_repos", "-"),
    )
    await show(c, text, Kb().row(B(t("btn.back"), "acc")))


# ------------------------------------------------------------------ co-admins (users delegating their GitHub account)
async def _label(uid: int) -> str:
    p = await asyncio.to_thread(storage.get_profile, uid)
    if not p:
        return str(uid)
    return (p["name"] or str(uid)) + (f" @{p['username']}" if p["username"] else "")


@router.callback_query(F.data == "dg")
async def cb_dg(c: CallbackQuery, state: FSMContext):
    await c.answer()
    t = tf(c)
    uid = c.from_user.id
    ids = await asyncio.to_thread(storage.delegates_of, uid)
    kb = Kb()
    lines = []
    for d in ids:
        label = await _label(d)
        lines.append(f"• {esc(label)} <code>{d}</code>")
        kb.row(B(t("btn.remove_x", name=label[:30]), f"dgr:{d}", "no"))
    kb.row(B(t("btn.add_coadmin"), "dga", "ok"))
    kb.row(B(t("btn.back"), "acc"))
    body = "\n".join(lines) if lines else t("dg.none")
    await show(c, t("dg.title") + "\n\n" + body, kb)


@router.callback_query(F.data == "dga")
async def cb_dga(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "dg_add", tf(c)("dg.ask"), back="dg")


@on_input("dg_add")
async def in_dg_add(m: Message, state, bot: Bot, a):
    t = tf(m)
    if not m.text:
        return False
    txt = m.text.strip().lstrip("@")
    if txt.isdigit():
        did = int(txt)
    else:
        p = await asyncio.to_thread(storage.find_profile, txt)
        if not p:
            await show(m, t("dg.notfound"))
            return False
        did = p["tg_id"]
    if did == m.from_user.id:
        await show(m, t("dg.self"))
        return False
    await asyncio.to_thread(storage.add_delegate, m.from_user.id, did)
    tlog(f"{e('crown')} <b>Co-admin added</b> <code>{did}</code> — by {who(m)}")
    lang = await asyncio.to_thread(storage.get_lang, did)
    await safe_send(bot, did, tr(lang or "en", "dg.notify", owner=esc(storage.get_login(m.from_user.id) or "?")))
    await show(m, t("dg.added", id=did), Kb().row(B(t("btn.coadmins"), "dg", "crown")))
    return True


@router.callback_query(F.data.startswith("dgr:"))
async def cb_dgr(c: CallbackQuery, state: FSMContext):
    did = int(c.data.split(":")[1])
    await asyncio.to_thread(storage.remove_delegate, c.from_user.id, did)
    tlog(f"{e('no')} <b>Co-admin removed</b> <code>{did}</code> — by {who(c)}")
    await c.answer(tf(c)("dg.removed"))
    await cb_dg(c, state)


# ------------------------------------------------------------------ acting as another user's account
@router.callback_query((F.data == "sa") | F.data.startswith("sa:"))
async def cb_shared(c: CallbackQuery, state: FSMContext):
    """'sa' = list accounts shared with me, 'sa:<id>' = switch (0 = back to my own account)."""
    await c.answer()
    t = tf(c)
    uid = c.from_user.id
    await state.clear()
    if c.data == "sa":
        owners = await asyncio.to_thread(storage.owners_of, uid)
        kb = Kb()
        for o in owners:
            login = storage.get_login(o)
            if login:
                kb.row(B(f"🐙 {login}", f"sa:{o}"))
        kb.row(B(t("btn.home"), "home"))
        return await show(c, t("shared.title"), kb)
    oid = int(c.data.split(":")[1])
    if oid == 0:
        ctx(uid).clear()
        return await home(c)
    if not await asyncio.to_thread(storage.is_delegate, oid, uid):
        return await show(c, t("shared.denied"), Kb().row(B(t("btn.home"), "home")))
    ctx(uid).clear()
    ctx(uid)["as"] = oid
    tlog(f"{e('ninja')} <b>Co-admin session</b> — {who(c)} → <code>{esc(storage.get_login(oid))}</code>")
    await home(c)
