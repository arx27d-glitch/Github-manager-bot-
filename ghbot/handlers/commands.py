"""Slash commands. They run the same tools as the AI agent but need no AI key.

/repos /new /delete /star /unstar /fork /tree /files /readme /issues /issue /prs /branches /commits
/runs /me /search /inbox   quick GitHub actions
/ai <text>                 ask the AI agent
/help /commands            command list
"""
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ghbot.agent import runner
from ghbot.agent import tools as T
from ghbot.agent.cmdspec import SPECS, Usage
from ghbot.agent.render import render
from ghbot.core import B, Kb, ctx, esc, show, tf, wl
from ghbot.emoji import e
from ghbot.handlers.account import send_help_video
from ghbot.handlers.agent import make_tctx, run_agent
from ghbot.handlers.ai_common import to_html
from ghbot.logger import tlog

router = Router()


async def _run(ev, tctx: T.ToolCtx, name: str, args: dict) -> None:
    t = tf(ev)
    ok, result = await runner.call_tool(tctx, name, args)
    if T.TOOLS[name].level != T.READ:
        tlog(f"{e('bolt')} <b>Command</b> — {wl(ev)}\n<code>{esc(T.describe(name, args))}</code> {'✓' if ok else '✗'}")
    text = render(result) if ok else "⚠️ " + str(result.get("error", result))
    parts = to_html(text)
    for i, p in enumerate(parts):
        await show(ev, p, Kb().row(B(t("btn.home"), "home")) if i == len(parts) - 1 else None, new=True)


@router.message(Command(*SPECS))
async def cmd_quick(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    t = tf(m)
    name, usage, parse = SPECS[command.command.lower()]
    try:
        args = parse((command.args or "").strip())
    except Usage as ex:
        return await show(m, t("cmd.usage", usage=esc(ex)))
    tctx = await make_tctx(m)
    if not tctx:
        return
    tool = T.TOOLS[name]
    blocked = tool.guard(tctx) if tool.guard else None
    if blocked:
        return await show(m, "⚠️ " + esc(blocked))
    if tool.always_confirm(args):
        ctx(m.from_user.id)["cmd_run"] = {"name": name, "args": args}
        kb = Kb().row(B(t("btn.agent_yes"), "cmc:y", "ok"), B(t("btn.agent_no"), "cmc:n", "no"))
        return await show(m, t("agent.confirm_danger", call=esc(T.describe(name, args))), kb)
    await _run(m, tctx, name, args)


@router.callback_query(F.data.in_({"cmc:y", "cmc:n"}))
async def cb_cmd_confirm(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    run = ctx(c.from_user.id).pop("cmd_run", None)
    if not run:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    approve = c.data.endswith(":y")
    desc = esc(T.describe(run["name"], run["args"]))
    await show(c, f"{t('agent.yes' if approve else 'agent.no')}\n<code>{desc}</code>")
    if not approve:
        return
    tctx = await make_tctx(c)
    if tctx:
        await _run(c, tctx, run["name"], run["args"])


@router.message(Command("ai", "ask"))
async def cmd_ai(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    text = (command.args or "").strip()
    if not text:
        t = tf(m)
        return await show(m, t("ai.intro"), Kb().row(B(t("btn.ai"), "ai"), B(t("btn.home"), "home")))
    await run_agent(m, text)


@router.message(Command("help", "commands"))
async def cmd_help(m: Message, state: FSMContext):
    await state.clear()
    t = tf(m)
    await send_help_video(m)
    await show(m, t("help.text") + "\n\n" + t("help.ai"), Kb().row(B(t("btn.home"), "home")))
