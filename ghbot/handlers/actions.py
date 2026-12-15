"""GitHub Actions: workflow runs and workflows."""
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from ghbot.core import B, Kb, ctx, err_text, esc, fdate, list_item, need_gh, paged, show, tf, trunc, wl
from ghbot.emoji import e
from ghbot.logger import tlog

router = Router()


def run_icon(r) -> str:
    if r.get("status") != "completed":
        return "🟡" if r.get("status") == "in_progress" else "⏳"
    return {"success": "✅", "failure": "❌", "cancelled": "⏹", "skipped": "⏭"}.get(r.get("conclusion"), "⚪")


@router.callback_query(F.data == "al")
async def cb_runs(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        runs = await g.runs(cx["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    await paged(
        c, "runs", runs, t("ac.title", repo=esc(cx["repo"])),
        lambda r: f"{run_icon(r)} {trunc(r.get('name') or r.get('display_title'), 28)} #{r['run_number']} · {r['head_branch']}",
        "ar", "rm", extra=[[B(t("btn.workflows"), "aw", "bolt")]],
    )


@router.callback_query(F.data.startswith("ar:"))
async def cb_run_item(c: CallbackQuery):
    await c.answer()
    it = list_item(c, "runs", c.data.split(":")[1])
    if not it:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    ctx(c.from_user.id)["run"] = it["id"]
    await show_run(c)


async def show_run(ev):
    g = await need_gh(ev)
    if not g:
        return
    t = tf(ev)
    cx = ctx(ev.from_user.id)
    try:
        r = await g.run(cx["repo"], cx["run"])
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), "al")))
    text = t(
        "ac.run", icon=run_icon(r), name=esc(r.get("name") or r.get("display_title")), n=r["run_number"],
        status=esc(r["status"]), concl=esc(r.get("conclusion") or "-"), branch=esc(r["head_branch"]),
        event=esc(r["event"]), actor=esc((r.get("actor") or {}).get("login", "-")), date=fdate(r["created_at"]),
        msg=esc(trunc((r.get("head_commit") or {}).get("message", "-").splitlines()[0], 80)),
    )
    kb = Kb()
    if r["status"] == "completed":
        kb.row(B(t("btn.rerun"), "arr", "ok"), B(t("btn.rerun_failed"), "arf"))
    else:
        kb.row(B(t("btn.cancel_run"), "arc", "no"))
    kb.row(B(t("btn.delete_run"), "ard", "bomb"), B(t("btn.github"), url=r["html_url"], ic="link"))
    kb.row(B(t("btn.refresh"), "arv"), B(t("btn.back"), "al"))
    await show(ev, text, kb)


@router.callback_query(F.data == "arv")
async def cb_arv(c: CallbackQuery):
    await c.answer()
    await show_run(c)


async def _run_action(c: CallbackQuery, fn_name: str, log: str, **kw):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        await getattr(g, fn_name)(cx["repo"], cx["run"], **kw)
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "arv")))
    await c.answer("✅")
    tlog(f"{e('bolt')} <b>{log}</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> run {cx['run']}")
    return True


@router.callback_query(F.data == "arr")
async def cb_arr(c: CallbackQuery):
    if await _run_action(c, "rerun", "Workflow re-run"):
        await show_run(c)


@router.callback_query(F.data == "arf")
async def cb_arf(c: CallbackQuery):
    if await _run_action(c, "rerun", "Workflow re-run (failed jobs)", failed_only=True):
        await show_run(c)


@router.callback_query(F.data == "arc")
async def cb_arc(c: CallbackQuery):
    if await _run_action(c, "cancel_run", "Workflow cancelled"):
        await show_run(c)


@router.callback_query(F.data == "ard")
async def cb_ard(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    await show(c, t("ac.confirm_delete"), Kb().row(B(t("btn.yes_delete"), "ardy", "bomb"), B(t("btn.cancel"), "arv")))


@router.callback_query(F.data == "ardy")
async def cb_ardy(c: CallbackQuery):
    if await _run_action(c, "delete_run", "Workflow run deleted"):
        t = tf(c)
        await show(c, t("ac.deleted"), Kb().row(B(t("btn.back"), "al")))


# ------------------------------------------------------------------ workflows
@router.callback_query(F.data == "aw")
async def cb_workflows(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        wfs = await g.workflows(cx["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "al")))
    await paged(c, "workflows", wfs, t("ac.wf_title", repo=esc(cx["repo"])),
                lambda w: ("🟢 " if w["state"] == "active" else "⚪ ") + trunc(w["name"], 45), "wi", "al")


@router.callback_query(F.data.startswith("wi:"))
async def cb_wf_item(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    w = list_item(c, "workflows", c.data.split(":")[1])
    if not w:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["wf"] = w
    kb = (
        Kb()
        .row(B(t("btn.run_workflow"), "wr", "bolt"),
             B(t("btn.disable") if w["state"] == "active" else t("btn.enable"), "wt"))
        .row(B(t("btn.back"), "aw"))
    )
    await show(c, t("ac.wf_card", name=esc(w["name"]), path=esc(w["path"]), state=esc(w["state"]), branch=esc(ctx(c.from_user.id)["branch"])), kb)


@router.callback_query(F.data == "wr")
async def cb_wr(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        await g.dispatch(cx["repo"], cx["wf"]["id"], cx["branch"])
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, t) + "\n\n" + t("ac.dispatch_hint"), Kb().row(B(t("btn.back"), "aw")))
    await c.answer("✅")
    tlog(f"{e('bolt')} <b>Workflow dispatched</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> {esc(cx['wf']['name'])} @ {esc(cx['branch'])}")
    await show(c, t("ac.dispatched"), Kb().row(B(t("btn.runs"), "al"), B(t("btn.back"), "aw")))


@router.callback_query(F.data == "wt")
async def cb_wt(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    w = cx["wf"]
    try:
        await g.set_workflow(cx["repo"], w["id"], w["state"] != "active")
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "aw")))
    await c.answer("✅")
    await cb_workflows(c)
