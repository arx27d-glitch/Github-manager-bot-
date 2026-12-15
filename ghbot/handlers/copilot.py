"""GitHub Copilot (organization level: billing summary and seat management)."""
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ghbot.core import B, Kb, ask, ctx, err_text, esc, fdate, list_item, need_gh, on_input, paged, show, tf, trunc, wl
from ghbot.emoji import e
from ghbot.github_api import GitHubError
from ghbot.logger import tlog

router = Router()
SETTINGS_URL = "https://github.com/settings/copilot"


@router.callback_query(F.data == "cp")
async def cb_copilot(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        orgs = await g.orgs()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    await paged(c, "cp_orgs", orgs, t("cp.title"), lambda o: "🏢 " + o["login"], "cpo", "home",
                extra=[[B(t("btn.copilot_settings"), url=SETTINGS_URL, ic="link")]])


@router.callback_query(F.data.startswith("cpo:"))
async def cb_cpo(c: CallbackQuery):
    await c.answer()
    o = list_item(c, "cp_orgs", c.data.split(":")[1])
    if not o:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    ctx(c.from_user.id)["cp_org"] = o["login"]
    await show_org_copilot(c)


@router.callback_query(F.data == "cpv")
async def cb_cpv(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_org_copilot(c)


async def show_org_copilot(ev):
    g = await need_gh(ev)
    if not g:
        return
    t = tf(ev)
    org = ctx(ev.from_user.id).get("cp_org")
    if not org:
        return await show(ev, t("expired"), Kb().row(B(t("btn.home"), "home")))
    try:
        b = await g.copilot_billing(org)
    except GitHubError as ex:
        if ex.status in (403, 404):
            return await show(ev, t("cp.noaccess", org=esc(org)),
                              Kb().row(B(t("btn.copilot_settings"), url=SETTINGS_URL, ic="link")).row(B(t("btn.back"), "cp")))
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), "cp")))
    sb = b.get("seat_breakdown") or {}
    text = t(
        "cp.card", org=esc(org), plan=esc(b.get("plan_type") or "-"), total=sb.get("total", 0), active=sb.get("active_this_cycle", 0),
        inactive=sb.get("inactive_this_cycle", 0), pending=sb.get("pending_invitation", 0), added=sb.get("added_this_cycle", 0),
        cancel=sb.get("pending_cancellation", 0), mgmt=esc(b.get("seat_management_setting") or "-"),
        chat=esc(b.get("ide_chat") or "-"), cli=esc(b.get("cli") or "-"), code=esc(b.get("public_code_suggestions") or "-"),
    )
    kb = (
        Kb()
        .row(B(t("btn.seats"), "cps", "user"), B(t("btn.add_seat"), "cpa", "ok"))
        .row(B(t("btn.copilot_settings"), url=f"https://github.com/organizations/{org}/settings/copilot", ic="link"))
        .row(B(t("btn.back"), "cp"))
    )
    await show(ev, text, kb)


@router.callback_query(F.data == "cps")
async def cb_seats(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    org = ctx(c.from_user.id)["cp_org"]
    try:
        seats = await g.copilot_seats(org)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "cpv")))
    await paged(c, "cp_seats", seats, t("cp.seats_title", org=esc(org)), lambda s: "👤 " + s["assignee"]["login"], "cpi", "cpv",
                extra=[[B(t("btn.add_seat"), "cpa", "ok")]])


@router.callback_query(F.data.startswith("cpi:"))
async def cb_seat_item(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    s = list_item(c, "cp_seats", c.data.split(":")[1])
    if not s:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["seat_user"] = s["assignee"]["login"]
    text = t("cp.seat_card", login=esc(s["assignee"]["login"]), last=fdate(s.get("last_activity_at")),
             editor=esc(trunc(s.get("last_activity_editor") or "-", 40)), since=fdate(s.get("created_at"))[:10])
    kb = Kb().row(B(t("btn.remove_seat"), "cpd", "no")).row(B(t("btn.back"), "cps"))
    await show(c, text, kb)


@router.callback_query(F.data == "cpd")
async def cb_cpd(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    await show(c, t("cp.confirm_remove", login=esc(ctx(c.from_user.id)["seat_user"])),
               Kb().row(B(t("btn.yes_delete"), "cpdy", "bomb"), B(t("btn.cancel"), "cps")))


@router.callback_query(F.data == "cpdy")
async def cb_cpdy(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer()
    try:
        await g.copilot_remove(cx["cp_org"], [cx["seat_user"]])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "cps")))
    tlog(f"{e('no')} <b>Copilot seat removed</b> — {wl(c)}\n<code>{esc(cx['cp_org'])}</code> / <code>{esc(cx['seat_user'])}</code>")
    await show(c, t("cp.removed"), Kb().row(B(t("btn.back"), "cps")))


@router.callback_query(F.data == "cpa")
async def cb_cpa(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "cp_add", tf(c)("cp.add_prompt"), back="cpv")


@on_input("cp_add")
async def in_cp_add(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    names = [x.lstrip("@") for x in m.text.replace(",", " ").split() if x.strip()]
    if not names:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    r = await g.copilot_add(cx["cp_org"], names)
    tlog(f"{e('ok')} <b>Copilot seats added</b> — {wl(m)}\n<code>{esc(cx['cp_org'])}</code> / {esc(', '.join(names))}")
    await show(m, t("cp.added", n=r.get("seats_created", len(names))), Kb().row(B(t("btn.back"), "cpv")))
    return True
