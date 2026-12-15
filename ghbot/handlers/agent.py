"""AI agent: the user writes what they want in plain language, the AI runs the GitHub actions.

Entry points
  - Home -> AI Agent (chat mode, handled in handlers/ai.py -> run_agent)
  - /ai <text>        (handlers/commands.py)
  - any plain text message sent while no menu prompt is waiting (catch-all below)

Dangerous actions pause the run and show Yes / No buttons; the choice resumes the same run.
"""
import asyncio
import logging

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.types import CallbackQuery, Message

from ghbot import storage
from ghbot.agent import runner
from ghbot.agent import tools as T
from ghbot.agent.safety import redact
from ghbot.core import B, Kb, acting_owner, ctx, esc, need_gh, show, tf, wl
from ghbot.emoji import e
from ghbot.handlers.ai_common import MAX_INPUT, busy, quota_exhausted, to_html, use_quota
from ghbot.i18n import TR
from ghbot.logger import tlog

router = Router()

_KEYS = ("agent.confirm_danger", "agent.confirm_untrusted", "agent.confirm_always", "btn.agent_yes", "btn.agent_no",
         "agent.yes", "agent.no", "agent.actions", "agent.cmd_hint", "cmd.usage", "help.ai")
_STR = {
    "en": ("⚠️ <b>Please confirm</b>\n<code>{call}</code>\nThis is hard to undo.",
           "🛡 <b>Please confirm this change</b>\n<code>{call}</code>\nThe AI just read text written by other people. Make sure this is what YOU want.",
           "<b>Please confirm</b>\n<code>{call}</code>",
           "✅ Yes, do it", "✖️ No", "✅ Confirmed", "✖️ Cancelled", "Actions",
           "You can still use commands: /help", "Usage: <code>{usage}</code>",
           "🤖 <b>AI Agent &amp; commands</b>\nWrite any request in plain text and the AI does it on GitHub (the bot owner must set AI_API_KEY).\n"
           "Deleting, merging, inviting people and making a repo public always ask you first.\n\n"
           "<b>Quick commands</b> (work without AI)\n"
           "/repos [text] · /new name [public] [description] · /tree repo · /readme repo\n"
           "/issues repo · /issue repo title · /prs repo · /branches repo · /commits repo [branch]\n"
           "/runs repo · /star repo · /unstar repo · /fork repo · /delete repo\n"
           "/me · /search text · /inbox · /ai request"),
    "hi": ("⚠️ <b>कृपया पुष्टि करें</b>\n<code>{call}</code>\nइसे वापस करना मुश्किल है।",
           "🛡 <b>इस बदलाव की पुष्टि करें</b>\n<code>{call}</code>\nAI ने अभी दूसरों का लिखा टेक्स्ट पढ़ा है। देख लें कि यह वही है जो आप चाहते हैं।",
           "<b>कृपया पुष्टि करें</b>\n<code>{call}</code>",
           "✅ हाँ, करो", "✖️ नहीं", "✅ पुष्टि हो गई", "✖️ रद्द किया", "कार्रवाइयाँ",
           "कमांड अब भी चल सकते हैं: /help", "उपयोग: <code>{usage}</code>",
           "🤖 <b>AI एजेंट और कमांड</b>\nकोई भी काम सीधे लिखें, AI उसे GitHub पर कर देगा (बॉट ओनर को AI_API_KEY सेट करना होगा)।\n"
           "डिलीट, मर्ज, लोगों को इनवाइट और रेपो पब्लिक करने से पहले हमेशा आपसे पूछा जाता है।\n\n"
           "<b>तेज़ कमांड</b> (बिना AI के भी चलते हैं)\n"
           "/repos [text] · /new name [public] [description] · /tree repo · /readme repo\n"
           "/issues repo · /issue repo title · /prs repo · /branches repo · /commits repo [branch]\n"
           "/runs repo · /star repo · /unstar repo · /fork repo · /delete repo\n"
           "/me · /search text · /inbox · /ai काम"),
    "ru": ("⚠️ <b>Подтвердите действие</b>\n<code>{call}</code>\nЭто трудно отменить.",
           "🛡 <b>Подтвердите изменение</b>\n<code>{call}</code>\nAI только что прочитал текст, написанный другими людьми. Убедитесь, что это нужно именно вам.",
           "<b>Подтвердите</b>\n<code>{call}</code>",
           "✅ Да, выполнить", "✖️ Нет", "✅ Подтверждено", "✖️ Отменено", "Действия",
           "Команды тоже работают: /help", "Использование: <code>{usage}</code>",
           "🤖 <b>AI-агент и команды</b>\nНапишите задачу обычным текстом, и AI выполнит её на GitHub (владелец бота должен задать AI_API_KEY).\n"
           "Удаление, слияние, приглашения и открытие репозитория всегда требуют подтверждения.\n\n"
           "<b>Быстрые команды</b> (работают без AI)\n"
           "/repos [text] · /new name [public] [description] · /tree repo · /readme repo\n"
           "/issues repo · /issue repo title · /prs repo · /branches repo · /commits repo [branch]\n"
           "/runs repo · /star repo · /unstar repo · /fork repo · /delete repo\n"
           "/me · /search text · /inbox · /ai запрос"),
    "ar": ("⚠️ <b>يرجى التأكيد</b>\n<code>{call}</code>\nيصعب التراجع عن هذا.",
           "🛡 <b>يرجى تأكيد هذا التغيير</b>\n<code>{call}</code>\nقرأ الذكاء الاصطناعي للتو نصاً كتبه آخرون. تأكد أن هذا ما تريده أنت.",
           "<b>يرجى التأكيد</b>\n<code>{call}</code>",
           "✅ نعم، نفّذ", "✖️ لا", "✅ تم التأكيد", "✖️ أُلغي", "الإجراءات",
           "يمكنك استخدام الأوامر: /help", "الاستخدام: <code>{usage}</code>",
           "🤖 <b>وكيل الذكاء الاصطناعي والأوامر</b>\nاكتب طلبك بكلماتك وسينفذه الذكاء الاصطناعي على GitHub (على مالك البوت ضبط AI_API_KEY).\n"
           "الحذف والدمج والدعوات وجعل المستودع عاماً تطلب موافقتك دائماً.\n\n"
           "<b>أوامر سريعة</b> (تعمل بدون ذكاء اصطناعي)\n"
           "/repos [text] · /new name [public] [description] · /tree repo · /readme repo\n"
           "/issues repo · /issue repo title · /prs repo · /branches repo · /commits repo [branch]\n"
           "/runs repo · /star repo · /unstar repo · /fork repo · /delete repo\n"
           "/me · /search text · /inbox · /ai طلب"),
}
for _lang, _vals in _STR.items():
    TR[_lang].update(zip(_KEYS, _vals))


async def make_tctx(ev) -> T.ToolCtx | None:
    """Tools context for the account the user is operating (own account or a co-admin session)."""
    g = await need_gh(ev)
    if not g:
        return None
    uid = ev.from_user.id
    owner = acting_owner(uid)
    login = await asyncio.to_thread(storage.get_login, owner) or ""
    return T.ToolCtx(gh=g, login=login, can_delete=(owner == uid), default_repo=ctx(uid).get("repo"))


def _footer(trace: list, t) -> str:
    if not trace:
        return ""
    lines = "\n".join(f"{'✓' if ok else '✗'} {esc(d)}" for d, ok in trace[-8:])
    return f"\n\n<b>🛠 {t('agent.actions')}</b>\n<pre>{lines}</pre>"


def _log_actions(ev, trace: list) -> None:
    """Log only changes (write/danger tools) to the logger group, never read-only calls."""
    changes = [(d, ok) for d, ok in trace if T.TOOLS.get(d.split("(", 1)[0]) and T.TOOLS[d.split("(", 1)[0]].level != T.READ]
    if changes:
        body = "\n".join(f"{'✓' if ok else '✗'} {esc(d)}" for d, ok in changes[:10])
        tlog(f"{e('bolt')} <b>AI agent</b> — {wl(ev)}\n<pre>{body}</pre>")


async def _deliver(ev, state: runner.RunState, out: runner.Outcome, user_msg: dict) -> None:
    uid, t = ev.from_user.id, tf(ev)
    back = Kb().row(B(t("btn.ai_new"), "ai"), B(t("btn.home"), "home"))
    if out.confirm:
        ctx(uid)["agent_run"] = {"state": state, "user": user_msg}
        text = t(f"agent.confirm_{out.confirm.reason}", call=esc(T.describe(out.confirm.name, out.confirm.args)))
        kb = Kb().row(B(t("btn.agent_yes"), "agc:y", "ok"), B(t("btn.agent_no"), "agc:n", "no"))
        await show(ev, text, kb, new=True)
        return
    hist = ctx(uid).setdefault("agent_hist", [])
    hist += [user_msg, {"role": "assistant", "content": (out.text or "")[:4000]}]
    del hist[:-10]  # keep the last 5 exchanges
    _log_actions(ev, state.trace)
    parts = to_html(out.text or "-")
    parts[-1] += _footer(state.trace, t)
    for i, p in enumerate(parts):
        await show(ev, p, back if i == len(parts) - 1 else None, new=True)


async def run_agent(ev, text: str) -> None:
    """Run one user request through the AI agent and send the result (or a confirmation prompt)."""
    uid, t = ev.from_user.id, tf(ev)
    home = Kb().row(B(t("btn.home"), "home"))
    if not runner.enabled():
        return await show(ev, t("ai.off") + "\n" + t("agent.cmd_hint"), home, new=True)
    if uid in busy:
        return await show(ev, t("ai.busy"), new=True)
    if quota_exhausted(uid):
        return await show(ev, t("ai.limit"), home, new=True)
    tctx = await make_tctx(ev)
    if not tctx:
        return
    ctx(uid).pop("agent_run", None)  # a new request replaces an unanswered confirmation
    user = {"role": "user", "content": redact(text)[:MAX_INPUT]}
    messages = [runner.build_system(tctx.login, tctx.default_repo), *ctx(uid).setdefault("agent_hist", []), user]
    busy.add(uid)
    try:
        use_quota(uid)
        await show(ev, t("ai.wait"), new=True)
        state, out = await runner.run(messages, tctx, runner.chat_completion)
    except Exception:
        logging.exception("AI agent request failed")
        return await show(ev, t("ai.fail"), home, new=True)
    finally:
        busy.discard(uid)
    await _deliver(ev, state, out, user)


@router.callback_query(F.data.in_({"agc:y", "agc:n"}))
async def cb_confirm(c: CallbackQuery):
    await c.answer()
    uid, t = c.from_user.id, tf(c)
    run = ctx(uid).pop("agent_run", None)
    if not run or not run["state"].queue:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    approve = c.data.endswith(":y")
    state: runner.RunState = run["state"]
    call = state.queue[0]
    await show(c, f"{t('agent.yes' if approve else 'agent.no')}\n<code>{esc(T.describe(call['name'], call['args']))}</code>")
    if uid in busy:
        return await show(c, t("ai.busy"), new=True)
    tctx = await make_tctx(c)
    if not tctx:
        return
    busy.add(uid)
    try:
        await show(c, t("ai.wait"), new=True)
        out = await runner.resume(state, tctx, runner.chat_completion, approve)
    except Exception:
        logging.exception("AI agent resume failed")
        return await show(c, t("ai.fail"), Kb().row(B(t("btn.home"), "home")), new=True)
    finally:
        busy.discard(uid)
    await _deliver(c, state, out, run["user"])


# Catch-all: plain text with no menu prompt waiting goes to the agent. Registered LAST in main.py.
@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def on_plain_text(m: Message):
    await run_agent(m, m.text)
