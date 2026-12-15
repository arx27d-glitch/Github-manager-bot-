"""Shared toolkit: config, UI helpers, language, GitHub access, text-input framework."""
import asyncio
import html
import logging
import os
import re
import time

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ghbot import storage
from ghbot.emoji import AUTO, button_style, e, icon, split_label, strip_premium
from ghbot.github_api import GitHub, GitHubError
from ghbot.i18n import tr
from ghbot.logger import tlog, who

# ------------------------------------------------------------------ config
def _ids(name):
    """Accepts any separator: 111,222 / 111 222 / newline / ;"""
    return {int(x) for x in re.findall(r"\d+", os.getenv(name, ""))}


OWNERS = _ids("ADMIN_IDS")  # env admins: can never be removed from the panel
SEED_ALLOWED = _ids("ALLOWED_USERS")  # pre-approved users (only matter when access is closed)
TG_MAX_DOWNLOAD = 20 * 1024 * 1024  # Bot API getFile limit


class AdminSet:
    """OWNERS (env) + bot admins added from the panel (MongoDB, cached 30s)."""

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


ADMINS = AdminSet(OWNERS)

CTX: dict[int, dict] = {}  # per-user working context (in memory)
FLAGS = {"emoji": True, "icons": os.getenv("BUTTON_ICONS", "1") == "1"}
LANG: dict[int, str] = {}
PER = 8  # items per list page

router = Router()


def ctx(uid: int) -> dict:
    return CTX.setdefault(uid, {})


def esc(x) -> str:
    return html.escape(str(x if x is not None else ""))


def trunc(s, n=60) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def fdate(iso) -> str:
    return str(iso or "-").replace("T", " ").replace("Z", "")[:16]


# ------------------------------------------------------------------ FSM states
class S(StatesGroup):
    input = State()    # generic "waiting for a text/file message" state, see ask()/on_input()
    collect = State()  # collecting files/zips for upload


# ------------------------------------------------------------------ language
def get_lang(uid: int) -> str:
    lang = LANG.get(uid)
    if not lang:
        lang = storage.get_lang(uid)
        if lang:
            LANG[uid] = lang
    return lang or "en"


def tf(ev):
    """Translator bound to the event's user: t('key', **vars)."""
    lang = get_lang(ev.from_user.id)
    return lambda key, **kw: tr(lang, key, **kw)


LANG_PROMPT = "🌐 Choose your language\nВыберите язык\nभाषा चुनें\nاختر لغتك"


# ------------------------------------------------------------------ keyboards / messages
async def probe_premium(bot: Bot) -> None:
    """Send a test custom emoji to an owner. Telegram may drop it silently when the bot
    owner has no Premium, so check what actually arrived and fall back to normal emoji."""
    for uid in OWNERS:
        try:
            m = await bot.send_message(uid, e("ok"), disable_notification=True)
        except TelegramBadRequest:
            ok = False
        except Exception:
            continue  # this owner has not started the bot yet
        else:
            ok = any(x.type == "custom_emoji" for x in (m.entities or []))
            try:
                await m.delete()
            except Exception:
                pass
        FLAGS["emoji"] = ok
        FLAGS["icons"] = ok and os.getenv("BUTTON_ICONS", "1") == "1"
        logging.info("Premium emoji available: %s", ok)
        return


class Kb:
    def __init__(self):
        self.rows: list[list[dict]] = []

    def row(self, *btns):
        self.rows.append([b for b in btns if b])
        return self

    def build(self, icons=True) -> InlineKeyboardMarkup:
        out = []
        for r in self.rows:
            line = []
            for b in r:
                text, ic = b["text"], b.get("icon")
                head, rest = split_label(text)
                style = button_style(text, b.get("cb"), b.get("ic"))
                if icons:  # premium icon REPLACES the normal emoji, never both
                    ic = ic or (icon(AUTO.get(head)) if rest else None)
                    if ic and head and rest:
                        text = rest
                kw = {"text": text[:60]}
                if style:
                    kw["style"] = style
                if b.get("url"):
                    kw["url"] = b["url"]
                else:
                    kw["callback_data"] = b["cb"]
                if icons and ic:
                    kw["icon_custom_emoji_id"] = ic
                line.append(InlineKeyboardButton(**kw))
            if line:
                out.append(line)
        return InlineKeyboardMarkup(inline_keyboard=out)


def B(text, cb=None, ic=None, url=None):
    return {"text": text, "cb": cb, "icon": icon(ic) if ic else None, "ic": ic, "url": url}


def lang_kb() -> Kb:
    return Kb().row(B("English", "lang:en"), B("हिन्दी", "lang:hi")).row(B("Русский", "lang:ru"), B("العربية", "lang:ar"))


async def show(ev, text, kb: Kb | None = None, new=False):
    """Edit (callback) or send (message); degrades gracefully if premium emoji /
    button icons are not allowed for this bot."""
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


async def safe_send(bot: Bot, chat_id: int, text: str, kb: Kb | None = None) -> bool:
    for _ in range(3):
        t = text if FLAGS["emoji"] else strip_premium(text)
        try:
            await bot.send_message(chat_id, t, reply_markup=kb.build(FLAGS["icons"]) if kb else None)
            return True
        except TelegramBadRequest as ex:
            s = str(ex).lower()
            if "icon" in s and FLAGS["icons"]:
                FLAGS["icons"] = False
                continue
            if ("emoji" in s or "entit" in s) and FLAGS["emoji"]:
                FLAGS["emoji"] = False
                continue
            return False
        except Exception:
            return False
    return False


def err_text(ex: Exception, t) -> str:
    if isinstance(ex, GitHubError):
        hint = {401: "err.401", 403: "err.403", 404: "err.404", 422: "err.422", 429: "err.429"}.get(ex.status)
        return t("err.github", msg=esc(ex.message)) + (("\n" + t(hint)) if hint else "")
    return t("err.generic", msg=esc(ex))


# ------------------------------------------------------------------ GitHub access (own account or co-admin delegation)
def acting_owner(uid: int) -> int:
    """The Telegram id whose GitHub account this user is currently operating."""
    a = ctx(uid).get("as")
    if a and a != uid:
        if storage.is_delegate(a, uid):
            return a
        ctx(uid).pop("as", None)
    return uid


def gh_for(uid: int) -> GitHub | None:
    tok = storage.get_token(acting_owner(uid))
    return GitHub(tok) if tok else None


async def need_gh(ev) -> GitHub | None:
    g = await asyncio.to_thread(gh_for, ev.from_user.id)
    if not g:
        t = tf(ev)
        await show(ev, t("need.token"), Kb().row(B(t("btn.connect"), "login", "lock")), new=True)
    return g


def wl(ev) -> str:
    """Actor tag for logs (adds the account being operated when acting as co-admin)."""
    uid = ev.from_user.id
    owner = acting_owner(uid)
    s = who(ev)
    if owner != uid:
        s += f" (as <code>{esc(storage.get_login(owner))}</code>)"
    return s


# ------------------------------------------------------------------ paged lists
async def paged(ev, kind, items, title, label, item_cb, back, extra=None, page=0):
    """Store a list in the user's context and render page `page`.
    items are kept in memory; item buttons send f'{item_cb}:{index}'."""
    ctx(ev.from_user.id)["lst"] = {
        "kind": kind, "items": items, "title": title, "label": label,
        "item_cb": item_cb, "back": back, "extra": extra or [],
    }
    await render_list(ev, page)


async def render_list(ev, page=0):
    L = ctx(ev.from_user.id).get("lst")
    t = tf(ev)
    if not L:
        return await show(ev, t("expired"), Kb().row(B(t("btn.home"), "home")))
    items = L["items"]
    chunk = items[page * PER : (page + 1) * PER]
    kb = Kb()
    for i, it in enumerate(chunk, start=page * PER):
        kb.row(B(L["label"](it), f"{L['item_cb']}:{i}"))
    nav = []
    if page > 0:
        nav.append(B("⬅️", f"pg:{page - 1}"))
    if (page + 1) * PER < len(items):
        nav.append(B("➡️", f"pg:{page + 1}"))
    if nav:
        kb.row(*nav)
    for r in L["extra"]:
        kb.row(*r)
    kb.row(B(t("btn.back"), L["back"]))
    text = L["title"]
    text += "\n\n" + (t("list.page", p=page + 1, n=len(items)) if items else t("list.empty"))
    await show(ev, text, kb)


def list_item(ev, kind, idx):
    """Fetch an item from the stored list, enforcing list kind (kind may be a tuple)."""
    L = ctx(ev.from_user.id).get("lst")
    kinds = kind if isinstance(kind, (tuple, list, set)) else (kind,)
    if not L or L["kind"] not in kinds:
        return None
    try:
        return L["items"][int(idx)]
    except (IndexError, ValueError):
        return None


@router.callback_query(F.data.startswith("pg:"))
async def cb_page(c: CallbackQuery):
    await c.answer()
    await render_list(c, int(c.data.split(":")[1]))


# ------------------------------------------------------------------ generic text-input framework
INPUT = {}


def on_input(name):
    def deco(fn):
        INPUT[name] = fn
        return fn

    return deco


async def ask(ev, state: FSMContext, name: str, prompt: str, back="home", **data):
    """Ask the user for a message; the matching @on_input(name) handler receives it.
    Handler signature: async (m, state, bot, a) -> True when finished (state cleared)."""
    t = tf(ev)
    ctx(ev.from_user.id)["ask"] = {"name": name, **data}
    await state.set_state(S.input)
    await show(ev, prompt, Kb().row(B(t("btn.cancel"), back, "no")), new=True)


@router.message(StateFilter(S.input))
async def got_input(m: Message, state: FSMContext, bot: Bot):
    a = ctx(m.from_user.id).get("ask")
    if not a or a.get("name") not in INPUT:
        await state.clear()
        return
    if m.text and m.text.startswith("/"):
        await state.clear()
        return await show(m, tf(m)("cancelled"), Kb().row(B(tf(m)("btn.home"), "home")))
    try:
        done = await INPUT[a["name"]](m, state, bot, a)
    except Exception as ex:
        logging.exception("input handler %s failed", a["name"])
        await show(m, err_text(ex, tf(m)))
        done = True
    if done:
        await state.clear()


# ------------------------------------------------------------------ middlewares
class ClearInput(BaseMiddleware):
    """Any button press cancels a pending text prompt."""

    async def __call__(self, handler, event, data):
        st = data.get("state")
        if st is not None and await st.get_state() == S.input.state:
            await st.clear()
        return await handler(event, data)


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
        is_admin = uid in ADMINS
        if not is_admin:  # simple anti-flood
            now = time.monotonic()
            q = [x for x in self.hits.get(uid, []) if now - x < 10] + [now]
            self.hits[uid] = q
            if len(q) > 25:
                return
        name = " ".join(x for x in (user.first_name, user.last_name) if x)
        prof, is_new = await asyncio.to_thread(storage.touch_profile, uid, user.username, name)
        if is_new:
            tlog(f"{e('new')} <b>New user</b> — {who(user)}")
        lang = LANG.get(uid)
        if not lang:
            lang = await asyncio.to_thread(storage.get_lang, uid)
            if lang:
                LANG[uid] = lang
        if not is_admin:
            if prof["banned"]:
                await bot.send_message(uid, tr(lang or "en", "access.banned"))
                return
            is_open = await asyncio.to_thread(storage.get_setting, "open", "1")
            if is_open != "1" and not prof["allowed"]:
                await bot.send_message(uid, tr(lang or "en", "access.closed"))
                return
        if not lang:  # first start: language picker comes before anything else
            cq = getattr(event, "callback_query", None)
            if cq and (cq.data or "").startswith("lang:"):
                return await handler(event, data)
            if cq:
                await cq.answer()
            await bot.send_message(uid, LANG_PROMPT, reply_markup=lang_kb().build(False))
            return
        return await handler(event, data)


class IsAdmin(Filter):
    async def __call__(self, event) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and u.id in ADMINS)
