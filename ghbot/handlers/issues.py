"""Issues and pull requests."""
import os

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ghbot.core import B, Kb, ask, ctx, err_text, esc, fdate, list_item, need_gh, on_input, paged, show, tf, trunc, wl
from ghbot.emoji import e
from ghbot.logger import tlog

router = Router()


# ================================================================== issues
@router.callback_query(F.data.startswith("il:"))
async def cb_issues(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    st = c.data.split(":")[1]
    cx["is_state"] = st
    try:
        items = await g.issues(cx["repo"], st)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    other = "closed" if st == "open" else "open"
    await paged(
        c, "issues", items, t("is.title", repo=esc(cx["repo"]), state=t(f"state.{st}")),
        lambda i: ("🟢 " if i["state"] == "open" else "🔴 ") + f"#{i['number']} " + trunc(i["title"], 40), "ii", "rm",
        extra=[[B(t("btn.new_issue"), "in", "new"), B(t(f"btn.show_{other}"), f"il:{other}")]],
    )


@router.callback_query(F.data.startswith("ii:"))
async def cb_issue_item(c: CallbackQuery):
    await c.answer()
    it = list_item(c, "issues", c.data.split(":")[1])
    if not it:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    ctx(c.from_user.id)["issue"] = it["number"]
    await show_issue(c)


async def show_issue(ev):
    g = await need_gh(ev)
    if not g:
        return
    t = tf(ev)
    cx = ctx(ev.from_user.id)
    try:
        i = await g.issue(cx["repo"], cx["issue"])
        comments = await g.issue_comments(cx["repo"], cx["issue"]) if i["comments"] else []
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), f"il:{cx.get('is_state', 'open')}")))
    labels = ", ".join(x["name"] for x in i.get("labels", [])) or "-"
    text = t(
        "is.card", n=i["number"], title=esc(i["title"]), state=t(f"state.{i['state']}"), author=esc(i["user"]["login"]),
        labels=esc(labels), count=i["comments"], date=fdate(i["created_at"]), body=esc(trunc(i.get("body") or "-", 1200)),
    )
    for cm in comments[-3:]:
        text += f"\n\n💬 <b>{esc(cm['user']['login'])}</b>: {esc(trunc(cm['body'], 300))}"
    kb = (
        Kb()
        .row(B(t("btn.comment"), "ic", "chat"), B(t("btn.close") if i["state"] == "open" else t("btn.reopen"), "ix", "ok"))
        .row(B(t("btn.github"), url=i["html_url"], ic="link"), B(t("btn.back"), f"il:{cx.get('is_state', 'open')}"))
    )
    await show(ev, text, kb)


@router.callback_query(F.data == "iv")
async def cb_iv(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_issue(c)


@router.callback_query(F.data == "ic")
async def cb_ic(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "is_comment", tf(c)("comment.prompt"), back="iv")


@on_input("is_comment")
async def in_is_comment(m: Message, state, bot, a):
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    await g.comment(cx["repo"], cx["issue"], m.text)
    tlog(f"{e('chat')} <b>Issue comment</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code>#{cx['issue']}")
    await show_issue(m)
    return True


@router.callback_query(F.data == "ix")
async def cb_ix(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        i = await g.issue(cx["repo"], cx["issue"])
        await g.update_issue(cx["repo"], cx["issue"], state="closed" if i["state"] == "open" else "open")
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "iv")))
    await c.answer("✅")
    tlog(f"{e('gear')} <b>Issue state toggled</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>#{cx['issue']}")
    await show_issue(c)


@router.callback_query(F.data == "in")
async def cb_in(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "is_title", tf(c)("is.title_prompt"), back="rm")


@on_input("is_title")
async def in_is_title(m: Message, state, bot, a):
    if not m.text:
        return False
    ctx(m.from_user.id)["new_issue"] = m.text.strip()[:250]
    await ask(m, state, "is_body", tf(m)("is.body_prompt"), back="rm")
    return False


@on_input("is_body")
async def in_is_body(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    body = "" if m.text.strip() == "-" else m.text
    i = await g.create_issue(cx["repo"], cx["new_issue"], body)
    cx["issue"] = i["number"]
    cx["is_state"] = "open"
    tlog(f"{e('new')} <b>Issue created</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code>#{i['number']}")
    await show(m, t("is.created", n=i["number"]), Kb().row(B(t("btn.open_item"), "iv"), B(t("btn.back"), "il:open")))
    return True


# ================================================================== pull requests
@router.callback_query(F.data.startswith("pl:"))
async def cb_pulls(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    st = c.data.split(":")[1]
    cx["pr_state"] = st
    try:
        items = await g.pulls(cx["repo"], st)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    other = "closed" if st == "open" else "open"
    await paged(
        c, "pulls", items, t("pr.title", repo=esc(cx["repo"]), state=t(f"state.{st}")),
        lambda p: ("🟣 " if p.get("merged_at") else "🟢 " if p["state"] == "open" else "🔴 ") + f"#{p['number']} " + trunc(p["title"], 40),
        "pi", "rm",
        extra=[[B(t("btn.new_pr"), "pn", "new"), B(t(f"btn.show_{other}"), f"pl:{other}")]],
    )


@router.callback_query(F.data.startswith("pi:"))
async def cb_pull_item(c: CallbackQuery):
    await c.answer()
    it = list_item(c, "pulls", c.data.split(":")[1])
    if not it:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    ctx(c.from_user.id)["pr"] = it["number"]
    await show_pr(c)


async def show_pr(ev):
    g = await need_gh(ev)
    if not g:
        return
    t = tf(ev)
    cx = ctx(ev.from_user.id)
    back = f"pl:{cx.get('pr_state', 'open')}"
    try:
        p = await g.pull(cx["repo"], cx["pr"])
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), back)))
    state = t("state.merged") if p.get("merged") else t(f"state.{p['state']}")
    text = t(
        "pr.card", n=p["number"], title=esc(p["title"]), state=state, author=esc(p["user"]["login"]),
        head=esc(p["head"]["ref"]), base=esc(p["base"]["ref"]), commits=p.get("commits", 0), files=p.get("changed_files", 0),
        add=p.get("additions", 0), dele=p.get("deletions", 0), mstate=esc(p.get("mergeable_state") or "-"),
        body=esc(trunc(p.get("body") or "-", 1000)),
    )
    kb = Kb()
    if p["state"] == "open":
        kb.row(B("🔀 Merge", "pm:merge", "ok"), B("🧩 Squash", "pm:squash"), B("📐 Rebase", "pm:rebase"))
        kb.row(B(t("btn.approve"), "pa", "thumb"), B(t("btn.comment"), "pc", "chat"), B(t("btn.close"), "px", "no"))
    elif not p.get("merged"):
        kb.row(B(t("btn.reopen"), "px", "ok"))
    if os.getenv("AI_API_KEY"):
        kb.row(B(t("btn.ai_review"), "air", "brain"))
    kb.row(B(t("btn.github"), url=p["html_url"], ic="link"), B(t("btn.back"), back))
    await show(ev, text, kb)


@router.callback_query(F.data == "pv")
async def cb_pv(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await show_pr(c)


@router.callback_query(F.data.startswith("pm:"))
async def cb_pm(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    method = c.data.split(":")[1]
    await c.answer(t("working"))
    try:
        await g.merge_pull(cx["repo"], cx["pr"], method)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "pv")))
    tlog(f"{e('ok')} <b>PR merged ({method})</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>#{cx['pr']}")
    await show_pr(c)


@router.callback_query(F.data == "pa")
async def cb_pa(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        await g.review_pull(cx["repo"], cx["pr"], "APPROVE")
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "pv")))
    await c.answer("👍")
    tlog(f"{e('thumb')} <b>PR approved</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>#{cx['pr']}")
    await show_pr(c)


@router.callback_query(F.data == "px")
async def cb_px(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        p = await g.pull(cx["repo"], cx["pr"])
        await g.update_pull(cx["repo"], cx["pr"], state="closed" if p["state"] == "open" else "open")
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "pv")))
    await c.answer("✅")
    tlog(f"{e('gear')} <b>PR state toggled</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>#{cx['pr']}")
    await show_pr(c)


@router.callback_query(F.data == "pc")
async def cb_pc(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "pr_comment", tf(c)("comment.prompt"), back="pv")


@on_input("pr_comment")
async def in_pr_comment(m: Message, state, bot, a):
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    await g.comment(cx["repo"], cx["pr"], m.text)
    await show_pr(m)
    return True


# ---- create pull request: head -> base -> title -> body
async def _ask_base(ev, state):
    t = tf(ev)
    cx = ctx(ev.from_user.id)
    await ask(ev, state, "pr_base", t("pr.base_prompt", default=esc(cx.get("default_branch", "main"))), back="rm")


@router.callback_query(F.data == "pn")
async def cb_pn(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    cx["newpr"] = {}
    await ask(c, state, "pr_head", tf(c)("pr.head_prompt", current=esc(cx["branch"])), back="rm")


@router.callback_query(F.data == "pnb")
async def cb_pnb(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    cx["newpr"] = {"head": cx.get("sel_branch", cx["branch"])}
    await _ask_base(c, state)


@on_input("pr_head")
async def in_pr_head(m: Message, state, bot, a):
    if not m.text:
        return False
    cx = ctx(m.from_user.id)
    cx["newpr"]["head"] = cx["branch"] if m.text.strip() == "-" else m.text.strip()
    await _ask_base(m, state)
    return False


@on_input("pr_base")
async def in_pr_base(m: Message, state, bot, a):
    if not m.text:
        return False
    cx = ctx(m.from_user.id)
    cx["newpr"]["base"] = cx.get("default_branch", "main") if m.text.strip() == "-" else m.text.strip()
    await ask(m, state, "pr_title", tf(m)("pr.title_prompt"), back="rm")
    return False


@on_input("pr_title")
async def in_pr_title(m: Message, state, bot, a):
    if not m.text:
        return False
    ctx(m.from_user.id)["newpr"]["title"] = m.text.strip()[:250]
    await ask(m, state, "pr_body", tf(m)("is.body_prompt"), back="rm")
    return False


@on_input("pr_body")
async def in_pr_body(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    n = cx["newpr"]
    p = await g.create_pull(cx["repo"], n["title"], n["head"], n["base"], "" if m.text.strip() == "-" else m.text)
    cx["pr"] = p["number"]
    cx["pr_state"] = "open"
    tlog(f"{e('new')} <b>PR created</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code>#{p['number']} {esc(n['head'])} → {esc(n['base'])}")
    await show(m, t("pr.created", n=p["number"]), Kb().row(B(t("btn.open_item"), "pv"), B(t("btn.back"), "pl:open")))
    return True
