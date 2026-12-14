"""Telegram GitHub Manager Bot (aiogram 3) with premium emoji support."""
import asyncio
import html
import io
import logging
import os
import re
import time
import zipfile
from datetime import datetime, timezone

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart, Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

import storage
from emoji import e, icon, strip_premium
from logger import init as log_init, tlog, tlog_wait, who
from github_api import GitHub, GitHubError

load_dotenv()
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.environ["BOT_TOKEN"]
def _ids(name):
    """Accepts any separator: 111,222 / 111 222 / newline / ; ..."""
    return {int(x) for x in re.findall(r"\d+", os.getenv(name, ""))}


OWNERS = _ids("ADMIN_IDS")  # env admins: can never be removed from the panel


class AdminSet:
    """OWNERS (env) + admins added from the panel (MongoDB, cached 30s)."""

    def __init__(self, owners):
        self.owners = set(owners)
        self._db: set[int] = set()
        self._ts = 0.0

    def _refresh(self):
        if time.time() - self._ts > 30:
            try:
                self._db = set(storage.list_admin_ids())
            except Exception:
                logging.exception("admin refresh failed")
            self._ts = time.time()

    def invalidate(self):
        self._ts = 0.0

    def __contains__(self, uid):
        if uid in self.owners:
            return True
        self._refresh()
        return uid in self._db

    def __iter__(self):
        self._refresh()
        return iter(self.owners | self._db)


ADMINS = AdminSet(OWNERS)  # admin panel + always allowed
SEED_ALLOWED = _ids("ALLOWED_USERS")  # pre-approved users (matter only when access is closed)
TG_MAX_DOWNLOAD = 20 * 1024 * 1024  # Bot API limit for getFile
MAX_FILES = 3000
MAX_TOTAL = 60 * 1024 * 1024
PAGE = 8
LIST_PAGE = 16

router = Router()
CTX: dict[int, dict] = {}  # per-user working context
FLAGS = {"emoji": True, "icons": os.getenv("BUTTON_ICONS", "1") == "1"}


def ctx(uid: int) -> dict:
    return CTX.setdefault(uid, {})


# ------------------------------------------------------------------ UI helpers
class Kb:
    def __init__(self):
        self.rows: list[list[dict]] = []

    def row(self, *btns):
        self.rows.append(list(btns))
        return self

    def build(self, icons=True) -> InlineKeyboardMarkup:
        out = []
        for r in self.rows:
            line = []
            for b in r:
                kw = {"text": b["text"]}
                if b.get("url"):
                    kw["url"] = b["url"]
                else:
                    kw["callback_data"] = b["cb"]
                if icons and b.get("icon"):
                    kw["icon_custom_emoji_id"] = b["icon"]
                line.append(InlineKeyboardButton(**kw))
            out.append(line)
        return InlineKeyboardMarkup(inline_keyboard=out)


def B(text, cb=None, ic=None, url=None):
    return {"text": text, "cb": cb, "icon": icon(ic) if ic else None, "url": url}


async def show(ev, text, kb: Kb | None = None, new=False):
    """Edit (callback) or send (message); degrades gracefully if premium
    emoji / button icons are not allowed for this bot."""
    msg = ev.message if isinstance(ev, CallbackQuery) else ev
    editing = isinstance(ev, CallbackQuery) and not new
    for _ in range(4):
        t = text if FLAGS["emoji"] else strip_premium(text)
        markup = kb.build(FLAGS["icons"]) if kb else None
        try:
            if editing:
                await msg.edit_text(t, reply_markup=markup)
            else:
                await msg.answer(t, reply_markup=markup)
            return
        except TelegramBadRequest as ex:
            s = str(ex).lower()
            if "not modified" in s:
                return
            if editing and ("no text in the message" in s or "can't be edited" in s):
                editing = False
                continue
            if "icon" in s and FLAGS["icons"]:
                FLAGS["icons"] = False
                continue
            if ("emoji" in s or "entit" in s) and FLAGS["emoji"]:
                FLAGS["emoji"] = False
                continue
            raise


def esc(x) -> str:
    return html.escape(str(x))


def err_text(ex: Exception) -> str:
    if isinstance(ex, GitHubError):
        hint = ""
        if ex.status == 401:
            hint = "\nToken invalid/expired hai. /start → Account se naya token do."
        elif ex.status == 403:
            hint = "\nToken ke paas permission nahi hai (repo / delete_repo scope?) ya rate limit."
        elif ex.status == 429:
            hint = "\nGitHub rate limit laga hai — 2-5 minute ruk kar dobara try karo (bar-bar click mat karo)."
        elif ex.status == 404:
            hint = "\nNot found (ya token ko access nahi)."
        elif ex.status == 422:
            hint = "\nValidation error (naam already exist / invalid)."
        return f"{e('alarm')} <b>GitHub error</b>\n<code>{esc(ex.message)}</code>{hint}"
    return f"{e('alarm')} <b>Error</b>\n<code>{esc(ex)}</code>"


def gh_for(uid: int) -> GitHub | None:
    t = storage.get_token(uid)
    return GitHub(t) if t else None


async def need_gh(ev) -> GitHub | None:
    g = gh_for(ev.from_user.id)
    if not g:
        await show(
            ev,
            f"{e('lock')} Pehle GitHub token add karo.",
            Kb().row(B("Add token", "login", "lock")),
            new=True,
        )
    return g


# ------------------------------------------------------------------ states
class S(StatesGroup):
    token = State()
    new_name = State()
    new_desc = State()
    collect = State()
    edit_file = State()
    new_file_name = State()
    new_file_text = State()
    rename = State()
    describe = State()
    confirm_delete = State()
    adm_find = State()
    adm_bc = State()
    adm_add = State()


# ------------------------------------------------------------------ access control
class Access(BaseMiddleware):
    def __init__(self):
        self.hits: dict[int, list[float]] = {}

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if not user or user.is_bot:
            return
        uid = user.id
        if chat and chat.type != "private":
            msg = getattr(event, "message", None)
            cmd = ((getattr(msg, "text", None) or "").split() or [""])[0].split("@")[0]
            if uid in ADMINS and cmd in ("/setlog", "/unsetlog"):
                return await handler(event, data)
            return
        bot = data["bot"]
        if uid not in ADMINS:  # simple anti-flood
            now = time.monotonic()
            q = [t for t in self.hits.get(uid, []) if now - t < 10] + [now]
            self.hits[uid] = q
            if len(q) > 25:
                return
        name = " ".join(x for x in (user.first_name, user.last_name) if x)
        prof, is_new = await asyncio.to_thread(storage.touch_profile, uid, user.username, name)
        if is_new:
            tlog(f"{e('new')} <b>New user</b> — {who(user)}")
        if uid in ADMINS:
            return await handler(event, data)
        if prof["banned"]:
            await bot.send_message(uid, "🚫 Aapko is bot se ban kar diya gaya hai.")
            return
        is_open = await asyncio.to_thread(storage.get_setting, "open", "1")
        if is_open != "1" and not prof["allowed"]:
            await bot.send_message(uid, "🔒 Bot abhi private hai. Admin se access maango.")
            return
        return await handler(event, data)


# ------------------------------------------------------------------ home / account
async def home(ev):
    uid = ev.from_user.id
    login = storage.get_login(uid)
    kb = Kb()
    if login:
        text = (
            f"{e('bolt')} <b>GitHub Control Panel</b>\n\n"
            f"{e('user')} Account: <code>{esc(login)}</code>\n"
            f"{e('spark')} Repos create karo, zip/files upload karo, purane repos edit karo — sab yahin se."
        )
        kb.row(B("📂 My Repos", "rp:1", "case"), B("Naya Repo", "nr", "new"))
        kb.row(B("Account", "acc", "gear"), B("Help", "help", "bulb"))
    else:
        text = (
            f"{e('wave')} <b>Welcome!</b>\n\n"
            f"{e('lock')} Shuru karne ke liye apna GitHub token add karo."
        )
        kb.row(B("Add GitHub Token", "login", "lock"))
        kb.row(B("Help", "help", "bulb"))
    if uid in ADMINS:
        kb.row(B("Admin Panel", "ad", "crown"))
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
    await show(m, f"{e('ok')} Cancelled.", Kb().row(B("🏠 Home", "home")))


@router.callback_query(F.data == "help")
async def cb_help(c: CallbackQuery):
    await c.answer()
    text = (
        f"{e('bulb')} <b>Help</b>\n\n"
        "<b>Token kaise banaye?</b>\n"
        "GitHub → Settings → Developer settings → Personal access tokens.\n"
        "• Classic token: scopes <code>repo</code> (+ <code>delete_repo</code> agar repo delete karna ho)\n"
        "• Fine-grained: Contents (R/W), Administration (R/W), Metadata\n\n"
        "<b>Upload:</b> zip ya files bhejo. Caption mein path likho (e.g. <code>src/app.py</code>) "
        "to file usi path par jayegi. Zip automatically extract hoti hai.\n\n"
        "<b>Commands:</b> /start /cancel\n"
        f"{e('warn')} Telegram bot sirf 20MB tak ki file download kar sakta hai."
    )
    await show(c, text, Kb().row(B("🏠 Home", "home")))


@router.callback_query(F.data == "acc")
async def cb_acc(c: CallbackQuery):
    await c.answer()
    login = storage.get_login(c.from_user.id)
    kb = (
        Kb()
        .row(B("Token change", "login", "lock"), B("Logout", "logout", "no"))
        .row(B("🏠 Home", "home"))
    )
    await show(c, f"{e('user')} <b>Account</b>\nLogin: <code>{esc(login)}</code>", kb)


@router.callback_query(F.data == "logout")
async def cb_logout(c: CallbackQuery):
    tlog(f"{e('no')} <b>Logout</b> — {who(c)} (GitHub <code>{esc(storage.get_login(c.from_user.id))}</code>)")
    storage.delete_token(c.from_user.id)
    CTX.pop(c.from_user.id, None)
    await c.answer("Token delete ho gaya")
    await home(c)


@router.callback_query(F.data == "login")
async def cb_login(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.token)
    await show(
        c,
        f"{e('lock')} <b>GitHub token bhejo</b>\n\n"
        "<code>ghp_...</code> ya <code>github_pat_...</code>\n"
        "Message verify hote hi chat se delete kar diya jayega aur token encrypted store hoga.\n\n"
        f"{e('warn')} <b>Tip:</b> sirf zaroori scopes wala token do (fine-grained best hai). "
        "Bot-host (admin) technically server access rakhta hai, isliye <code>delete_repo</code> scope tabhi do jab zaroorat ho. "
        "Kabhi bhi Account → Logout se token delete kar sakte ho.\n\n/cancel",
        new=True,
    )


@router.message(StateFilter(S.token), F.text)
async def got_token(m: Message, state: FSMContext):
    token = m.text.strip()
    try:
        await m.delete()
    except Exception:
        pass
    try:
        me = await GitHub(token).me()
    except Exception as ex:
        await show(m, err_text(ex) + "\n\nDobara token bhejo ya /cancel.")
        return
    storage.save_token(m.from_user.id, token, me["login"])
    tlog(f"{e('lock')} <b>Token connected</b> — {who(m)}\nGitHub: <code>{esc(me['login'])}</code>")
    CTX.pop(m.from_user.id, None)
    await state.clear()
    await show(m, f"{e('ok')} Login ho gaya: <code>{esc(me['login'])}</code>")
    await home(m)


# ------------------------------------------------------------------ repo list
@router.callback_query(F.data.startswith("rp:"))
async def cb_repos(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    page = int(c.data.split(":")[1])
    try:
        repos = await g.list_repos(page, PAGE)
    except Exception as ex:
        return await show(c, err_text(ex), Kb().row(B("🏠 Home", "home")))
    cx = ctx(c.from_user.id)
    cx["repos"] = repos
    kb = Kb()
    for i, r in enumerate(repos):
        kb.row(B(("🔒 " if r["private"] else "🌐 ") + r["full_name"], f"ro:{i}"))
    nav = []
    if page > 1:
        nav.append(B("⬅️ Prev", f"rp:{page-1}"))
    if len(repos) == PAGE:
        nav.append(B("Next ➡️", f"rp:{page+1}"))
    if nav:
        kb.row(*nav)
    kb.row(B("Naya Repo", "nr", "new"), B("🏠 Home", "home"))
    text = f"{e('case')} <b>Your repositories</b> (page {page})" + ("" if repos else "\n\nKoi repo nahi mila.")
    await show(c, text, kb)


@router.callback_query(F.data.startswith("ro:"))
async def cb_open_repo(c: CallbackQuery, state: FSMContext):
    await state.clear()
    cx = ctx(c.from_user.id)
    try:
        r = cx["repos"][int(c.data.split(":")[1])]
    except (KeyError, IndexError):
        await c.answer("Session expire, repos dobara kholo", show_alert=True)
        return
    cx.update(repo=r["full_name"], branch=r["default_branch"], path="")
    await c.answer()
    await repo_menu(c)


async def repo_menu(ev):
    uid = ev.from_user.id
    cx = ctx(uid)
    g = await need_gh(ev)
    if not g:
        return
    try:
        r = await g.get_repo(cx["repo"])
    except Exception as ex:
        return await show(ev, err_text(ex), Kb().row(B("🏠 Home", "home")))
    cx["private"] = r["private"]
    cx["default_branch"] = r["default_branch"]
    cx["url"] = r["html_url"]
    text = (
        f"{e('case')} <b>{esc(r['full_name'])}</b>\n"
        f"{esc(r['description'] or '— no description —')}\n\n"
        f"{'🔒 Private' if r['private'] else '🌐 Public'}  •  "
        f"{e('star')} {r['stargazers_count']}  •  🍴 {r['forks_count']}\n"
        f"🌿 Branch: <code>{esc(cx['branch'])}</code>  •  {esc(r.get('language') or '-')}\n"
        f"🕒 Updated: {esc(r['pushed_at'] or r['updated_at'])}"
    )
    kb = (
        Kb()
        .row(B("📁 Files", "fb0", "case"), B("⬆️ Upload", "up", "up"))
        .row(B("📝 New file", "nf", "spark"), B("🌿 Branches", "br"), B("🧾 Commits", "cm"))
        .row(B("Edit info", "ed", "gear"), B("📦 ZIP", "zip", "down"))
        .row(B("Open on GitHub", url=r["html_url"], ic="link"), B("🗑 Delete", "rdel", "bomb"))
        .row(B("⬅️ Repos", "rp:1"), B("🏠 Home", "home"))
    )
    await show(ev, text, kb)


@router.callback_query(F.data == "rm")
async def cb_rm(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await repo_menu(c)


# ------------------------------------------------------------------ file browser
def _sorted_items(items):
    return sorted(items, key=lambda x: (x["type"] != "dir", x["name"].lower()))


async def browse(ev, page=0):
    uid = ev.from_user.id
    cx = ctx(uid)
    g = await need_gh(ev)
    if not g:
        return
    try:
        items = await g.contents(cx["repo"], cx["path"], cx["branch"])
    except Exception as ex:
        return await show(ev, err_text(ex), Kb().row(B("⬅️ Repo", "rm")))
    if not isinstance(items, list):
        items = [items]
    items = _sorted_items(items)
    cx["items"] = items
    cx["page"] = page
    chunk = items[page * LIST_PAGE : (page + 1) * LIST_PAGE]
    kb = Kb()
    for i, it in enumerate(chunk, start=page * LIST_PAGE):
        kb.row(B(("📁 " if it["type"] == "dir" else "📄 ") + it["name"], f"fi:{i}"))
    nav = []
    if page > 0:
        nav.append(B("⬅️", f"pg:{page-1}"))
    if (page + 1) * LIST_PAGE < len(items):
        nav.append(B("➡️", f"pg:{page+1}"))
    if nav:
        kb.row(*nav)
    kb.row(B("⬆️ Upload here", "up", "up"), B("📝 New file", "nf", "spark"))
    if cx["path"]:
        kb.row(B("🔼 Up", "fup"), B("⬅️ Repo", "rm"))
    else:
        kb.row(B("⬅️ Repo", "rm"))
    where = "/" + cx["path"]
    await show(
        ev,
        f"{e('case')} <b>{esc(cx['repo'])}</b>\n📍 <code>{esc(where)}</code> "
        f"(🌿 {esc(cx['branch'])})  •  {len(items)} items",
        kb,
    )


@router.callback_query(F.data == "fb0")
async def cb_fb0(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    ctx(c.from_user.id)["path"] = ""
    await browse(c)


@router.callback_query(F.data == "fup")
async def cb_fup(c: CallbackQuery):
    await c.answer()
    cx = ctx(c.from_user.id)
    cx["path"] = cx["path"].rsplit("/", 1)[0] if "/" in cx["path"] else ""
    await browse(c)


@router.callback_query(F.data.startswith("pg:"))
async def cb_pg(c: CallbackQuery):
    await c.answer()
    await browse(c, int(c.data.split(":")[1]))


@router.callback_query(F.data == "fl")
async def cb_fl(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await browse(c, ctx(c.from_user.id).get("page", 0))


@router.callback_query(F.data.startswith("fi:"))
async def cb_item(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    try:
        it = cx["items"][int(c.data.split(":")[1])]
    except (KeyError, IndexError):
        return await c.answer("Session expire. Repo dobara kholo.", show_alert=True)
    await c.answer()
    if it["type"] == "dir":
        cx["path"] = it["path"]
        return await browse(c)
    cx["file"] = it["path"]
    g = await need_gh(c)
    if not g:
        return
    try:
        sha, data = await g.get_file(cx["repo"], it["path"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex), Kb().row(B("⬅️ Back", "fl")))
    cx["file_sha"] = sha
    try:
        preview = data.decode("utf-8")
        is_text = True
    except UnicodeDecodeError:
        preview, is_text = "", False
    body = (
        f"<pre>{esc(preview[:1500])}{'…' if len(preview) > 1500 else ''}</pre>"
        if is_text
        else "<i>Binary file — preview available nahi.</i>"
    )
    kb = Kb()
    if is_text:
        kb.row(B("✏️ Edit", "fe", "spark"), B("⬇️ Download", "fx", "down"))
    else:
        kb.row(B("⬇️ Download", "fx", "down"), B("♻️ Replace", "fe"))
    kb.row(B("🗑 Delete file", "fd", "no"), B("⬅️ Back", "fl"))
    await show(
        c,
        f"📄 <b>{esc(it['path'])}</b>  •  {len(data)} bytes\n{body}",
        kb,
    )


@router.callback_query(F.data == "fx")
async def cb_fx(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    g = await need_gh(c)
    if not g:
        return
    await c.answer("Bhej raha hoon…")
    try:
        _, data = await g.get_file(cx["repo"], cx["file"], cx["branch"])
        await c.message.answer_document(BufferedInputFile(data, cx["file"].rsplit("/", 1)[-1]))
    except Exception as ex:
        await show(c, err_text(ex), new=True)


@router.callback_query(F.data == "fd")
async def cb_fd(c: CallbackQuery):
    await c.answer()
    cx = ctx(c.from_user.id)
    kb = Kb().row(B("Haan, delete", "fdy", "bomb"), B("Cancel", "fl"))
    await show(c, f"{e('warn')} <b>Delete?</b>\n<code>{esc(cx['file'])}</code>", kb)


@router.callback_query(F.data == "fdy")
async def cb_fdy(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    g = await need_gh(c)
    if not g:
        return
    await c.answer()
    try:
        await g.delete_file(
            cx["repo"], cx["file"], cx["file_sha"], f"Delete {cx['file']} via Telegram bot", cx["branch"]
        )
    except Exception as ex:
        return await show(c, err_text(ex), Kb().row(B("⬅️ Back", "fl")))
    tlog(f"{e('bomb')} <b>File deleted</b> — {who(c)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['file'])}</code>")
    await show(c, f"{e('ok')} Deleted <code>{esc(cx['file'])}</code>", Kb().row(B("⬅️ Files", "fl")))


# ---- edit a file (text message OR replacement document)
@router.callback_query(F.data == "fe")
async def cb_fe(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.edit_file)
    await show(
        c,
        f"{e('spark')} <b>Edit:</b> <code>{esc(ctx(c.from_user.id)['file'])}</code>\n\n"
        "Naya poora content <b>text message</b> mein bhejo, ya replacement <b>file</b> upload karo.\n/cancel",
        new=True,
    )


@router.message(StateFilter(S.edit_file), F.text | F.document)
async def got_edit(m: Message, state: FSMContext, bot: Bot):
    cx = ctx(m.from_user.id)
    g = await need_gh(m)
    if not g:
        return
    if m.document:
        if (m.document.file_size or 0) > TG_MAX_DOWNLOAD:
            return await show(m, f"{e('no')} File 20MB se badi hai.")
        buf = await bot.download(m.document, destination=io.BytesIO())
        data = buf.getvalue()
    else:
        data = m.text.encode()
    try:
        await g.put_file(
            cx["repo"], cx["file"], data, f"Update {cx['file']} via Telegram bot", cx["branch"], cx.get("file_sha")
        )
    except Exception as ex:
        return await show(m, err_text(ex))
    await state.clear()
    tlog(f"{e('spark')} <b>File edited</b> — {who(m)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['file'])}</code>")
    await show(m, f"{e('ok')} <b>Updated</b> <code>{esc(cx['file'])}</code>", Kb().row(B("⬅️ Files", "fl"), B("Repo", "rm")))


# ---- new text file
@router.callback_query(F.data == "nf")
async def cb_nf(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.new_file_name)
    cx = ctx(c.from_user.id)
    base = cx.get("path", "")
    await show(
        c,
        f"{e('new')} <b>New file</b>\nFile ka naam/path bhejo (e.g. <code>README.md</code> ya <code>src/main.py</code>).\n"
        f"Current folder: <code>/{esc(base)}</code>\n/cancel",
        new=True,
    )


@router.message(StateFilter(S.new_file_name), F.text)
async def got_nf_name(m: Message, state: FSMContext):
    cx = ctx(m.from_user.id)
    name = m.text.strip().strip("/")
    if not name or ".." in name.split("/"):
        return await show(m, f"{e('no')} Invalid path.")
    cx["new_file"] = f"{cx.get('path','')}/{name}".strip("/") if "/" not in name else name
    await state.set_state(S.new_file_text)
    await show(m, f"{e('pin')} <code>{esc(cx['new_file'])}</code>\nAb content bhejo (text ya file).")


@router.message(StateFilter(S.new_file_text), F.text | F.document)
async def got_nf_text(m: Message, state: FSMContext, bot: Bot):
    cx = ctx(m.from_user.id)
    g = await need_gh(m)
    if not g:
        return
    if m.document:
        buf = await bot.download(m.document, destination=io.BytesIO())
        data = buf.getvalue()
    else:
        data = m.text.encode()
    try:
        await g.put_file(cx["repo"], cx["new_file"], data, f"Add {cx['new_file']} via Telegram bot", cx["branch"])
    except Exception as ex:
        return await show(m, err_text(ex))
    await state.clear()
    tlog(f"{e('new')} <b>File created</b> — {who(m)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['new_file'])}</code>")
    await show(m, f"{e('ok')} Created <code>{esc(cx['new_file'])}</code>", Kb().row(B("⬅️ Repo", "rm")))


# ------------------------------------------------------------------ branches / commits
@router.callback_query(F.data == "br")
async def cb_br(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        brs = await g.branches(cx["repo"])
    except Exception as ex:
        return await show(c, err_text(ex), Kb().row(B("⬅️ Repo", "rm")))
    cx["branches"] = [b["name"] for b in brs]
    kb = Kb()
    for i, b in enumerate(cx["branches"]):
        kb.row(B(("✅ " if b == cx["branch"] else "🌿 ") + b, f"bs:{i}"))
    kb.row(B("⬅️ Repo", "rm"))
    await show(c, f"{e('bolt')} <b>Branch chuno</b> (edits isi branch par commit honge)", kb)


@router.callback_query(F.data.startswith("bs:"))
async def cb_bs(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    try:
        cx["branch"] = cx["branches"][int(c.data.split(":")[1])]
    except (KeyError, IndexError):
        return await c.answer("Expired", show_alert=True)
    cx["path"] = ""
    await c.answer(f"Branch: {cx['branch']}")
    await repo_menu(c)


@router.callback_query(F.data == "cm")
async def cb_cm(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        cs = await g.commits(cx["repo"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex), Kb().row(B("⬅️ Repo", "rm")))
    lines = []
    for x in cs:
        msg = x["commit"]["message"].splitlines()[0][:60]
        lines.append(f"• <code>{x['sha'][:7]}</code> {esc(msg)}")
    await show(
        c,
        f"{e('chat')} <b>Latest commits</b> (🌿 {esc(cx['branch'])})\n\n" + "\n".join(lines),
        Kb().row(B("⬅️ Repo", "rm")),
    )


# ------------------------------------------------------------------ repo settings
@router.callback_query(F.data == "ed")
async def cb_ed(c: CallbackQuery):
    await c.answer()
    cx = ctx(c.from_user.id)
    kb = (
        Kb()
        .row(B("✏️ Rename", "rn"), B("📝 Description", "ds"))
        .row(B("Make Public" if cx.get("private") else "Make Private", "vis", "lock"))
        .row(B("⬅️ Repo", "rm"))
    )
    await show(c, f"{e('gear')} <b>Edit info</b> — <code>{esc(cx['repo'])}</code>", kb)


@router.callback_query(F.data == "rn")
async def cb_rn(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.rename)
    await show(c, f"{e('pin')} Naya repo naam bhejo.\n/cancel", new=True)


NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


@router.message(StateFilter(S.rename), F.text)
async def got_rename(m: Message, state: FSMContext):
    name = m.text.strip()
    if not NAME_RE.match(name):
        return await show(m, f"{e('no')} Sirf letters, numbers, <code>. _ -</code> allowed.")
    g = await need_gh(m)
    cx = ctx(m.from_user.id)
    try:
        r = await g.update_repo(cx["repo"], name=name)
    except Exception as ex:
        return await show(m, err_text(ex))
    tlog(f"{e('pin')} <b>Repo renamed</b> — {who(m)}\n<code>{esc(cx['repo'])}</code> → <code>{esc(r['full_name'])}</code>")
    cx["repo"] = r["full_name"]
    await state.clear()
    await show(m, f"{e('ok')} Renamed → <code>{esc(r['full_name'])}</code>", Kb().row(B("⬅️ Repo", "rm")))


@router.callback_query(F.data == "ds")
async def cb_ds(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.describe)
    await show(c, f"{e('pin')} Nayi description bhejo (<code>-</code> = khali).\n/cancel", new=True)


@router.message(StateFilter(S.describe), F.text)
async def got_desc(m: Message, state: FSMContext):
    g = await need_gh(m)
    cx = ctx(m.from_user.id)
    text = "" if m.text.strip() == "-" else m.text.strip()[:350]
    try:
        await g.update_repo(cx["repo"], description=text)
    except Exception as ex:
        return await show(m, err_text(ex))
    await state.clear()
    await show(m, f"{e('ok')} Description updated.", Kb().row(B("⬅️ Repo", "rm")))


@router.callback_query(F.data == "vis")
async def cb_vis(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        r = await g.update_repo(cx["repo"], private=not cx.get("private"))
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex), Kb().row(B("⬅️ Repo", "rm")))
    await c.answer("Visibility changed")
    cx["private"] = r["private"]
    tlog(f"{e('globe')} <b>Visibility</b> — {who(c)}\n<code>{esc(cx['repo'])}</code> → {'🔒 private' if r['private'] else '🌐 public'}")
    await repo_menu(c)


@router.callback_query(F.data == "zip")
async def cb_zip(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    await c.answer("ZIP ban rahi hai…")
    try:
        data = await g.zipball(cx["repo"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex), new=True)
    if len(data) > 49 * 1024 * 1024:
        return await show(c, f"{e('no')} ZIP 50MB se badi hai, Telegram se nahi bheji ja sakti.", new=True)
    name = cx["repo"].split("/")[-1] + f"-{cx['branch']}.zip"
    tlog(f"{e('down')} <b>Repo ZIP downloaded</b> — {who(c)}\n<code>{esc(cx['repo'])}</code>")
    await c.message.answer_document(BufferedInputFile(data, name))


@router.callback_query(F.data == "rdel")
async def cb_rdel(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    await state.set_state(S.confirm_delete)
    await show(
        c,
        f"{e('bomb')} <b>REPO DELETE</b>\n<code>{esc(cx['repo'])}</code>\n\n"
        f"{e('warn')} Ye permanent hai. Confirm karne ke liye repo ka <b>poora naam</b> type karo "
        f"(<code>{esc(cx['repo'])}</code>).\n/cancel",
        new=True,
    )


@router.message(StateFilter(S.confirm_delete), F.text)
async def got_del(m: Message, state: FSMContext):
    cx = ctx(m.from_user.id)
    if m.text.strip() != cx["repo"]:
        return await show(m, f"{e('no')} Naam match nahi hua. /cancel se wapas jao.")
    g = await need_gh(m)
    try:
        await g.delete_repo(cx["repo"])
    except Exception as ex:
        return await show(m, err_text(ex))
    await state.clear()
    tlog(f"{e('skull')} <b>REPO DELETED</b> — {who(m)}\n<code>{esc(cx['repo'])}</code>")
    await show(m, f"{e('skull')} Deleted <code>{esc(cx['repo'])}</code>", Kb().row(B("📂 Repos", "rp:1")))


# ------------------------------------------------------------------ new repo wizard
@router.callback_query(F.data == "nr")
async def cb_nr(c: CallbackQuery, state: FSMContext):
    await c.answer()
    if not await need_gh(c):
        return
    await state.set_state(S.new_name)
    await show(
        c,
        f"{e('new')} <b>Naya repository</b>\nRepo ka naam bhejo (e.g. <code>my-project</code>).\n/cancel",
        new=True,
    )


@router.message(StateFilter(S.new_name), F.text)
async def got_new_name(m: Message, state: FSMContext):
    name = m.text.strip()
    if not NAME_RE.match(name):
        return await show(m, f"{e('no')} Sirf letters, numbers, <code>. _ -</code> allowed. Dobara bhejo.")
    ctx(m.from_user.id)["new"] = {"name": name}
    await state.set_state(S.new_desc)
    await show(m, f"{e('pin')} Description bhejo (ya <code>-</code> skip ke liye).")


@router.message(StateFilter(S.new_desc), F.text)
async def got_new_desc(m: Message, state: FSMContext):
    d = "" if m.text.strip() == "-" else m.text.strip()[:350]
    ctx(m.from_user.id)["new"]["desc"] = d
    await state.clear()
    kb = Kb().row(B("🔒 Private", "nv:1", "lock"), B("🌐 Public", "nv:0", "globe"))
    await show(m, f"{e('gear')} Visibility chuno:", kb)


@router.callback_query(F.data.startswith("nv:"))
async def cb_nv(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    if "new" not in cx:
        return await show(c, "Session expire. /start")
    cx["new"]["private"] = c.data.endswith("1")
    cx["collect"] = {"mode": "new", "files": {}, "dir": ""}
    await state.set_state(S.collect)
    kb = Kb().row(B("Sirf empty repo banao", "cdone:m", "ok"), B("Cancel", "ccancel", "no"))
    await show(
        c,
        f"{e('up')} <b>Files / ZIP bhejo</b>\n"
        "Zip, ya ek-ek karke files bhej sakte ho (caption = destination path).\n"
        "Jab ho jaye to <b>Done</b> dabao.",
        kb,
        new=True,
    )


# ------------------------------------------------------------------ upload to existing repo
@router.callback_query(F.data == "up")
async def cb_up(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    cx["collect"] = {"mode": "existing", "files": {}, "dir": cx.get("path", "")}
    await state.set_state(S.collect)
    kb = Kb().row(B("Cancel", "ccancel", "no"))
    await show(
        c,
        f"{e('up')} <b>Upload → {esc(cx['repo'])}</b>\n"
        f"📍 Folder: <code>/{esc(cx['collect']['dir'])}</code>  (🌿 {esc(cx['branch'])})\n\n"
        "ZIP ya files bhejo. Zip extract hoke repo mein merge hoti hai. "
        "File caption mein path do to wahin jayegi.\n"
        "Jab ho jaye to <b>Done</b> dabao.",
        kb,
        new=True,
    )


def extract_zip(data: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = []
        for info in z.infolist():
            if info.is_dir():
                continue
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts or ".." in parts or ".git" in parts or parts[0] == "__MACOSX":
                continue
            if parts[-1] in (".DS_Store", "Thumbs.db"):
                continue
            entries.append((info, parts))
        if len(entries) > MAX_FILES:
            raise ValueError(f"Zip mein {len(entries)} files hain (max {MAX_FILES}).")
        if entries and all(len(p) > 1 for _, p in entries) and len({p[0] for _, p in entries}) == 1:
            entries = [(i, p[1:]) for i, p in entries]  # strip single top-level folder
        for info, parts in entries:
            total += info.file_size
            if total > MAX_TOTAL:
                raise ValueError("Zip bahut bada hai (max 60MB uncompressed).")
            files["/".join(parts)] = z.read(info)
    return files


@router.message(StateFilter(S.collect), F.document)
async def got_doc(m: Message, bot: Bot):
    cx = ctx(m.from_user.id)
    col = cx.get("collect")
    if not col:
        return await show(m, "Session expire. /start")
    doc = m.document
    if (doc.file_size or 0) > TG_MAX_DOWNLOAD:
        return await show(m, f"{e('no')} <code>{esc(doc.file_name)}</code> 20MB se badi hai (Telegram bot limit).")
    buf = await bot.download(doc, destination=io.BytesIO())
    data = buf.getvalue()
    prefix = col["dir"].strip("/")
    added = {}
    try:
        if (doc.file_name or "").lower().endswith(".zip") and zipfile.is_zipfile(io.BytesIO(data)):
            for p, d in extract_zip(data).items():
                added[f"{prefix}/{p}".strip("/")] = d
        else:
            cap = (m.caption or "").strip().strip("/")
            if cap and ".." in cap.split("/"):
                raise ValueError("Invalid path in caption")
            name = cap if cap else f"{prefix}/{doc.file_name or 'file'}".strip("/")
            added[name] = data
    except Exception as ex:
        return await show(m, err_text(ex))
    col["files"].update(added)
    kb = Kb()
    if col["mode"] == "existing":
        kb.row(B("Done (merge)", "cdone:m", "ok"), B("Done (replace all)", "cdone:r", "bomb"))
    else:
        kb.row(B("Done — repo banao", "cdone:r", "ok"))
    kb.row(B("Cancel", "ccancel", "no"))
    await show(
        m,
        f"{e('ok')} +{len(added)} file(s)  •  total <b>{len(col['files'])}</b> pending",
        kb,
    )


@router.message(StateFilter(S.collect))
async def collect_other(m: Message):
    await show(m, f"{e('bulb')} Yahan sirf file/zip bhejo. Text file banana ho to repo menu → New file.")


@router.callback_query(F.data == "ccancel")
async def cb_ccancel(c: CallbackQuery, state: FSMContext):
    await state.clear()
    ctx(c.from_user.id).pop("collect", None)
    await c.answer("Cancelled")
    await home(c)


@router.callback_query(F.data.startswith("cdone:"))
async def cb_cdone(c: CallbackQuery, state: FSMContext):
    uid = c.from_user.id
    cx = ctx(uid)
    col = cx.get("collect")
    g = await need_gh(c)
    if not g:
        return
    if not col:
        return await c.answer("Session expire", show_alert=True)
    replace = c.data.endswith(":r")
    await c.answer("Ho raha hai…")
    await state.clear()
    try:
        if col["mode"] == "new":
            n = cx["new"]
            repo = await g.create_repo(n["name"], n.get("desc", ""), n["private"])
            cx.update(repo=repo["full_name"], branch=repo["default_branch"], path="")
            if col["files"]:
                await g.commit_files(
                    repo["full_name"], repo["default_branch"], col["files"],
                    f"Initial upload ({len(col['files'])} files) via Telegram bot", replace=True,
                )
            done = f"{e('fire')} <b>Repo ban gaya!</b>\n<code>{esc(repo['full_name'])}</code> — {len(col['files'])} files"
        else:
            if not col["files"]:
                return await show(c, f"{e('no')} Koi file nahi mili. Pehle kuch bhejo.", new=True)
            await g.commit_files(
                cx["repo"], cx["branch"], col["files"],
                f"{'Replace' if replace else 'Upload'} {len(col['files'])} files via Telegram bot",
                replace=replace,
            )
            done = f"{e('ok')} <b>Committed</b> {len(col['files'])} files → <code>{esc(cx['repo'])}</code>"
    except Exception as ex:
        return await show(c, err_text(ex) + "\n\nFiles pending hain — dobara Done dabao.", new=True)
    tlog(
        f"{e('up')} <b>{'Repo created' if col['mode'] == 'new' else ('Replace' if replace else 'Upload')}</b> — {who(c)}\n"
        f"<code>{esc(cx['repo'])}</code> • {len(col['files'])} files"
    )
    cx.pop("collect", None)
    cx.pop("new", None)
    await show(c, done, Kb().row(B("📂 Open repo", "rm"), B("🏠 Home", "home")), new=True)


# ------------------------------------------------------------------ admin panel
admin = Router()


class IsAdmin(Filter):
    async def __call__(self, event) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and u.id in ADMINS)


admin.message.filter(IsAdmin())
admin.callback_query.filter(IsAdmin())
ADM_PAGE = 8


def fmt_ts(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d %b %Y %H:%M UTC") if ts else "-"


async def admin_home(ev):
    s = await asyncio.to_thread(storage.stats)
    is_open = storage.get_setting("open", "1") == "1"
    text = (
        f"{e('crown')} <b>Admin Panel</b>\n\n"
        f"{e('user')} Users: <b>{s['total']}</b>  •  {e('lock')} Token added: <b>{s['with_token']}</b>\n"
        f"{e('new')} Naye (24h): <b>{s['new24']}</b>  •  {e('bolt')} Active (24h): <b>{s['active24']}</b>\n"
        f"{e('no')} Banned: <b>{s['banned']}</b>\n\n"
        f"Access: <b>{'🌐 Open — koi bhi use kar sakta hai' if is_open else '🔒 Closed — sirf allowed users'}</b>"
    )
    kb = (
        Kb()
        .row(B("👥 Users", "au:0", "user"), B("🔎 Find user", "af", "eye"))
        .row(B("📢 Broadcast", "ab", "bell"), B("Close access" if is_open else "Open access", "aop", "lock"))
        .row(B("👑 Admins", "adm", "crown"), B("📝 Logger", "alg", "chat"))
        .row(B("🏠 Home", "home"))
    )
    await show(ev, text, kb)


@admin.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext):
    await state.clear()
    await admin_home(m)


@admin.callback_query(F.data == "ad")
async def cb_ad(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await admin_home(c)


@admin.callback_query(F.data == "aop")
async def cb_aop(c: CallbackQuery):
    cur = storage.get_setting("open", "1")
    storage.set_setting("open", "0" if cur == "1" else "1")
    tlog(f"{e('gear')} <b>Access {'CLOSED' if cur == '1' else 'OPENED'}</b> — {who(c)}")
    await c.answer("Access changed")
    await admin_home(c)


@admin.callback_query(F.data.startswith("au:"))
async def cb_au(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    page = int(c.data.split(":")[1])
    rows = await asyncio.to_thread(storage.list_profiles, page * ADM_PAGE, ADM_PAGE + 1)
    more = len(rows) > ADM_PAGE
    rows = rows[:ADM_PAGE]
    kb = Kb()
    for r in rows:
        icon_ = "🚫" if r["banned"] else ("🔑" if r["has_token"] else "👤")
        label = f"{icon_} {(r['name'] or str(r['tg_id']))[:22]}" + (f" @{r['username']}" if r["username"] else "")
        kb.row(B(label, f"ax:{r['tg_id']}"))
    nav = []
    if page > 0:
        nav.append(B("⬅️ Prev", f"au:{page-1}"))
    if more:
        nav.append(B("Next ➡️", f"au:{page+1}"))
    if nav:
        kb.row(*nav)
    kb.row(B("⬅️ Admin", "ad"))
    await show(c, f"{e('user')} <b>Users</b> (page {page+1})\n🔑 token added  •  👤 no token  •  🚫 banned", kb)


async def user_card(ev, uid: int):
    p = await asyncio.to_thread(storage.get_profile, uid)
    if not p:
        return await show(ev, f"{e('no')} User nahi mila.", Kb().row(B("⬅️ Admin", "ad")))
    is_admin = uid in ADMINS
    text = (
        f"{e('user')} <b>{esc(p['name'] or '-')}</b> @{esc(p['username'] or '-')}\n"
        f"ID: <code>{uid}</code>{'  👑 admin' if is_admin else ''}\n"
        f"GitHub: <code>{esc(p['login'] or 'not connected')}</code>\n"
        f"Joined: {fmt_ts(p['joined'])}\nLast seen: {fmt_ts(p['last_seen'])}\n"
        f"Banned: <b>{'yes' if p['banned'] else 'no'}</b>  •  Allowed (closed mode): <b>{'yes' if p['allowed'] else 'no'}</b>"
    )
    kb = Kb()
    if not is_admin:
        kb.row(
            B("✅ Unban" if p["banned"] else "🚫 Ban", f"aa:banned:{uid}:{0 if p['banned'] else 1}", "no"),
            B("➖ Disallow" if p["allowed"] else "➕ Allow", f"aa:allowed:{uid}:{0 if p['allowed'] else 1}", "ok"),
        )
    if p["has_token"]:
        kb.row(B("🔌 Remove token", f"at:{uid}", "lock"))
    kb.row(B("⬅️ Users", "au:0"), B("Admin", "ad"))
    await show(ev, text, kb)


@admin.callback_query(F.data.startswith("ax:"))
async def cb_ax(c: CallbackQuery):
    await c.answer()
    await user_card(c, int(c.data.split(":")[1]))


@admin.callback_query(F.data.startswith("aa:"))
async def cb_aa(c: CallbackQuery):
    _, field, uid, val = c.data.split(":")
    uid = int(uid)
    if uid in ADMINS:
        return await c.answer("Admin par ye action nahi ho sakta", show_alert=True)
    await asyncio.to_thread(storage.set_flag, uid, field, val == "1")
    tlog(f"{e('gear')} <b>{field} = {val == '1'}</b> for <code>{uid}</code> — by {who(c)}")
    await c.answer("Done")
    await user_card(c, uid)


@admin.callback_query(F.data.startswith("at:"))
async def cb_at(c: CallbackQuery):
    uid = int(c.data.split(":")[1])
    await asyncio.to_thread(storage.delete_token, uid)
    tlog(f"{e('no')} <b>Token removed by admin</b> for <code>{uid}</code> — {who(c)}")
    CTX.pop(uid, None)
    await c.answer("Token removed")
    await user_card(c, uid)


@admin.callback_query(F.data == "af")
async def cb_af(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.adm_find)
    await show(c, f"{e('eye')} User ka <b>Telegram ID</b> ya <b>@username</b> bhejo.\n/cancel", new=True)


@admin.message(StateFilter(S.adm_find), F.text)
async def got_find(m: Message, state: FSMContext):
    if m.text.startswith("/cancel"):
        await state.clear()
        return await admin_home(m)
    p = await asyncio.to_thread(storage.find_profile, m.text)
    if not p and m.text.strip().isdigit():  # pre-create so admin can ban/allow before first /start
        await asyncio.to_thread(storage.set_flag, int(m.text.strip()), "banned", False)
        p = await asyncio.to_thread(storage.get_profile, int(m.text.strip()))
    if not p:
        return await show(m, f"{e('no')} Nahi mila (username sirf unka jo bot start kar chuke hain). Dobara bhejo ya /cancel.")
    await state.clear()
    await user_card(m, p["tg_id"])


@admin.callback_query(F.data == "ab")
async def cb_ab(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.adm_bc)
    await show(
        c,
        f"{e('bell')} <b>Broadcast</b>\nJo message sabko bhejna hai wo bhejo (text, photo, file — premium emoji/formatting same rahegi).\n/cancel",
        new=True,
    )


@admin.message(StateFilter(S.adm_bc))
async def got_bc(m: Message, state: FSMContext):
    if (m.text or "").startswith("/cancel"):
        await state.clear()
        return await admin_home(m)
    ctx(m.from_user.id)["bc"] = (m.chat.id, m.message_id)
    await state.clear()
    n = len(await asyncio.to_thread(storage.all_ids))
    kb = Kb().row(B(f"Send to {n} users", "aby", "ok"), B("Cancel", "ad", "no"))
    await show(m, f"{e('warn')} Ye message <b>{n}</b> users ko jayega. Confirm?", kb)


@admin.callback_query(F.data == "aby")
async def cb_aby(c: CallbackQuery, bot: Bot):
    bc = ctx(c.from_user.id).pop("bc", None)
    if not bc:
        return await c.answer("Expired", show_alert=True)
    await c.answer("Bhej raha hoon…")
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
    await show(c, f"{e('ok')} Broadcast done: ✅ {ok}  •  ❌ {fail}", Kb().row(B("⬅️ Admin", "ad")), new=True)


# ---- admin management
@admin.callback_query(F.data == "adm")
async def cb_adm(c: CallbackQuery, state: FSMContext):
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
    kb.row(B("➕ Add admin", "ada", "ok"))
    kb.row(B("⬅️ Admin", "ad"))
    note = "" if is_owner else "\n\n<i>Admin remove sirf owner (ADMIN_IDS) kar sakta hai.</i>"
    await show(c, f"{e('crown')} <b>Admins</b>\n\n" + "\n".join(lines) + note, kb)


@admin.callback_query(F.data == "ada")
async def cb_ada(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.set_state(S.adm_add)
    await show(
        c,
        f"{e('crown')} <b>Naya admin</b>\nUska <b>Telegram ID</b> bhejo (ya @username agar usne bot start kiya ho).\n/cancel",
        new=True,
    )


@admin.message(StateFilter(S.adm_add), F.text)
async def got_adm_add(m: Message, state: FSMContext, bot: Bot):
    if m.text.startswith("/cancel"):
        await state.clear()
        return await admin_home(m)
    t = m.text.strip()
    if t.lstrip("@").isdigit():
        uid = int(t.lstrip("@"))
    else:
        p = await asyncio.to_thread(storage.find_profile, t)
        if not p:
            return await show(m, f"{e('no')} Username nahi mila. Numeric ID bhejo ya /cancel.")
        uid = p["tg_id"]
    await asyncio.to_thread(storage.add_admin, uid, m.from_user.id)
    ADMINS.invalidate()
    await state.clear()
    tlog(f"{e('crown')} <b>Admin added</b> <code>{uid}</code> — by {who(m)}")
    try:
        await bot.send_message(uid, f"{e('crown')} Aapko is bot ka <b>admin</b> bana diya gaya hai. /admin")
    except Exception:
        pass
    await show(m, f"{e('ok')} <code>{uid}</code> ab admin hai.", Kb().row(B("👑 Admins", "adm", "crown")))


@admin.callback_query(F.data.startswith("adr:"))
async def cb_adr(c: CallbackQuery):
    uid = int(c.data.split(":")[1])
    if c.from_user.id not in OWNERS:
        return await c.answer("Sirf owner remove kar sakta hai", show_alert=True)
    if uid in OWNERS:
        return await c.answer("Owner remove nahi ho sakta", show_alert=True)
    await asyncio.to_thread(storage.remove_admin, uid)
    ADMINS.invalidate()
    tlog(f"{e('no')} <b>Admin removed</b> <code>{uid}</code> — by {who(c)}")
    await c.answer("Removed")
    await _adm_refresh(c)


async def _adm_refresh(c: CallbackQuery):
    ADMINS.invalidate()
    kb = Kb().row(B("👑 Admins", "adm", "crown"))
    await show(c, f"{e('ok')} Admin remove ho gaya.", kb)


# ---- logger group
async def logger_menu(ev):
    from logger import chat_id

    cid = await asyncio.to_thread(chat_id)
    text = (
        f"{e('chat')} <b>Logger</b>\n\n"
        f"Status: <b>{'✅ ON — <code>' + str(cid) + '</code>' if cid else '❌ OFF'}</b>\n\n"
        "<b>Setup:</b>\n1. Ek group/channel banao, bot ko add karo (channel mein admin banao).\n"
        "2. Group mein <code>/setlog</code> bhejo (sirf admin ka kaam karega).\n"
        "Logs: naye users, token connect/logout, repo create/delete/rename, uploads, file edit/delete, "
        "admin actions, errors. <b>Token kabhi log nahi hota.</b>"
    )
    kb = Kb().row(B("🧪 Test log", "alt", "test"), B("🗑 Disable", "alu", "no")).row(B("⬅️ Admin", "ad"))
    await show(ev, text, kb)


@admin.callback_query(F.data == "alg")
async def cb_alg(c: CallbackQuery):
    await c.answer()
    await logger_menu(c)


@admin.callback_query(F.data == "alt")
async def cb_alt(c: CallbackQuery):
    ok = await tlog_wait(f"{e('test')} <b>Test log</b> — {who(c)}")
    await c.answer("✅ Sent" if ok else "❌ Log chat set nahi / bot group mein nahi hai", show_alert=not ok)


@admin.callback_query(F.data == "alu")
async def cb_alu(c: CallbackQuery):
    await asyncio.to_thread(storage.del_setting, "log_chat")
    await c.answer("Logger disabled (env LOG_CHAT_ID ho to wahi chalega)")
    await logger_menu(c)


@admin.message(Command("setlog"))
async def cmd_setlog(m: Message):
    if m.chat.type == "private":
        return await show(m, f"{e('warn')} Ye command us <b>group/channel</b> mein bhejo jahan logs chahiye (bot wahan add ho).")
    await asyncio.to_thread(storage.set_setting, "log_chat", str(m.chat.id))
    await m.answer("✅ Logger set. Ab bot ke logs yahan aayenge.")
    tlog(f"{e('ok')} <b>Logger enabled</b> in this chat — by {who(m)}")


@admin.message(Command("unsetlog"))
async def cmd_unsetlog(m: Message):
    await asyncio.to_thread(storage.del_setting, "log_chat")
    await m.answer("🗑 Logger disabled.")


async def on_error(event: ErrorEvent):
    import traceback

    ex = event.exception
    logging.exception("Unhandled error", exc_info=ex)
    upd = event.update
    u = None
    for part in (upd.message, upd.callback_query):
        if part and part.from_user:
            u = part.from_user
            break
    tb = "".join(traceback.format_exception_only(type(ex), ex)).strip()[:600]
    tlog(f"{e('alarm')} <b>ERROR</b> {who(u) if u else ''}\n<pre>{esc(tb)}</pre>")
    try:
        if upd.callback_query:
            await upd.callback_query.answer("⚠️ Error aaya, dobara try karo", show_alert=True)
        elif upd.message:
            await upd.message.answer("⚠️ Error aaya, dobara try karo. /start")
    except Exception:
        pass
    return True


# ------------------------------------------------------------------ run
async def main():
    bot = Bot(
        BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(Access())
    dp.include_router(admin)
    dp.include_router(router)
    if not OWNERS:
        logging.warning('ADMIN_IDS set nahi hai — koi owner nahi')
    log_init(bot)
    dp.errors.register(on_error)
    for uid in SEED_ALLOWED:
        storage.set_flag(uid, 'allowed', True)
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Bot started at %s", datetime.now())
    tlog(f"{e('fire')} <b>Bot started</b> (admins: {len(list(ADMINS))})")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
