"""Profile, followers/following, users, starred repos, search, organizations, gists, GitHub inbox."""

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ghbot.core import B, Kb, ask, ctx, err_text, esc, fdate, list_item, need_gh, on_input, paged, render_list, show, tf, trunc, wl
from ghbot.emoji import e
from ghbot.github_api import html_url
from ghbot.handlers.repos import repo_label
from ghbot.logger import tlog

router = Router()
USER_KINDS = ("users", "search_users")


# ================================================================== profile
@router.callback_query(F.data == "pf")
async def cb_profile(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        me = await g.me()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    text = t(
        "pf.card", login=esc(me["login"]), name=esc(me.get("name") or "-"), bio=esc(me.get("bio") or "-"),
        company=esc(me.get("company") or "-"), loc=esc(me.get("location") or "-"), blog=esc(me.get("blog") or "-"),
        followers=me["followers"], following=me["following"], repos=me["public_repos"], gists=me["public_gists"],
        since=fdate(me["created_at"])[:10],
    )
    kb = (
        Kb()
        .row(B(t("btn.edit_profile"), "pfe", "spark"), B(t("btn.github"), url=me["html_url"], ic="link"))
        .row(B(t("btn.followers"), "fw:followers"), B(t("btn.following"), "fw:following"))
        .row(B(t("btn.starred"), "ss", "star"), B(t("btn.orgs"), "og", "globe"), B(t("btn.gists"), "gl"))
        .row(B(t("btn.home"), "home"))
    )
    await show(c, text, kb)


@router.callback_query(F.data == "pfe")
async def cb_pfe(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    kb = (
        Kb()
        .row(B(t("pf.f_name"), "pfe:name"), B(t("pf.f_bio"), "pfe:bio"))
        .row(B(t("pf.f_company"), "pfe:company"), B(t("pf.f_location"), "pfe:location"), B(t("pf.f_blog"), "pfe:blog"))
        .row(B(t("btn.back"), "pf"))
    )
    await show(c, t("pf.edit_title"), kb)


@router.callback_query(F.data.startswith("pfe:"))
async def cb_pfe_field(c: CallbackQuery, state: FSMContext):
    await c.answer()
    field = c.data.split(":")[1]
    await ask(c, state, "pf_edit", tf(c)("pf.edit_prompt", field=field), back="pfe", field=field)


@on_input("pf_edit")
async def in_pf_edit(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    value = "" if m.text.strip() == "-" else m.text.strip()
    await g.update_me(**{a["field"]: value})
    tlog(f"{e('user')} <b>Profile updated</b> ({a['field']}) — {wl(m)}")
    await show(m, t("pf.updated"), Kb().row(B(t("btn.profile"), "pf")))
    return True


# ================================================================== followers / following / users
@router.callback_query(F.data.startswith("fw:"))
async def cb_fw(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    which = c.data.split(":")[1]
    try:
        users = await (g.followers() if which == "followers" else g.following())
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    other = "following" if which == "followers" else "followers"
    await paged(c, "users", users, t(f"fw.title_{which}"), lambda u: "👤 " + u["login"], "uc", "home",
                extra=[[B(t(f"btn.{other}"), f"fw:{other}")]])


@router.callback_query(F.data.startswith("uc:"))
async def cb_user_item(c: CallbackQuery):
    await c.answer()
    u = list_item(c, USER_KINDS, c.data.split(":")[1])
    if not u:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    cx = ctx(c.from_user.id)
    cx["ulst"] = dict(cx["lst"])  # remember the list we came from
    cx["ulogin"] = u["login"]
    await show_user(c)


async def show_user(ev):
    g = await need_gh(ev)
    if not g:
        return
    t = tf(ev)
    cx = ctx(ev.from_user.id)
    try:
        u = await g.user(cx["ulogin"])
        following = await g.is_following(cx["ulogin"])
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), "ubk")))
    text = t(
        "us.card", login=esc(u["login"]), name=esc(u.get("name") or "-"), bio=esc(u.get("bio") or "-"),
        company=esc(u.get("company") or "-"), loc=esc(u.get("location") or "-"), followers=u["followers"],
        following=u["following"], repos=u["public_repos"], since=fdate(u["created_at"])[:10],
    )
    kb = (
        Kb()
        .row(B(t("btn.unfollow") if following else t("btn.follow"), "uf", "heart"), B(t("btn.user_repos"), "ur", "case"))
        .row(B(t("btn.github"), url=u["html_url"], ic="link"), B(t("btn.back"), "ubk"))
    )
    await show(ev, text, kb)


@router.callback_query(F.data == "ubk")
async def cb_ubk(c: CallbackQuery):
    await c.answer()
    cx = ctx(c.from_user.id)
    if cx.get("ulst"):
        cx["lst"] = cx["ulst"]
        return await render_list(c, 0)
    from ghbot.handlers.account import home

    await home(c)


@router.callback_query(F.data == "uf")
async def cb_uf(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    login = cx["ulogin"]
    try:
        if await g.is_following(login):
            await g.unfollow(login)
        else:
            await g.follow(login)
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "ubk")))
    await c.answer("✅")
    tlog(f"{e('heart')} <b>Follow toggled</b> — {wl(c)} → <code>{esc(login)}</code>")
    await show_user(c)


@router.callback_query(F.data == "ur")
async def cb_ur(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    login = ctx(c.from_user.id)["ulogin"]
    try:
        repos = await g.user_repos(login)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "ubk")))
    await paged(c, "user_repos", repos, t("us.repos_title", login=esc(login)), repo_label, "ro", "uvw")


@router.callback_query(F.data == "uvw")
async def cb_uvw(c: CallbackQuery):
    await c.answer()
    await show_user(c)


# ================================================================== starred / search
@router.callback_query(F.data == "ss")
async def cb_starred(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        repos = await g.starred()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    await paged(c, "starred", repos, t("ss.title"), repo_label, "ro", "home")


@router.callback_query(F.data == "sr")
async def cb_search(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    t = tf(c)
    kb = Kb().row(B(t("btn.search_repos"), "srr", "case"), B(t("btn.search_users"), "sru", "user")).row(B(t("btn.home"), "home"))
    await show(c, t("sr.title"), kb)


@router.callback_query(F.data.in_({"srr", "sru"}))
async def cb_search_ask(c: CallbackQuery, state: FSMContext):
    await c.answer()
    name = "search_repos" if c.data == "srr" else "search_users"
    await ask(c, state, name, tf(c)("sr.prompt"), back="sr")


@on_input("search_repos")
async def in_search_repos(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    items = await g.search_repos(m.text.strip())
    await paged(m, "search_repos", items, t("sr.results", q=esc(m.text.strip())), repo_label, "ro", "sr")
    return True


@on_input("search_users")
async def in_search_users(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    items = await g.search_users(m.text.strip())
    await paged(m, "search_users", items, t("sr.results", q=esc(m.text.strip())), lambda u: "👤 " + u["login"], "uc", "sr")
    return True


# ================================================================== organizations
@router.callback_query(F.data == "og")
async def cb_orgs(c: CallbackQuery, state: FSMContext):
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
    await paged(c, "orgs", orgs, t("og.title"), lambda o: "🏢 " + o["login"], "oi", "home")


@router.callback_query(F.data.startswith("oi:"))
async def cb_org_item(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    o = list_item(c, "orgs", c.data.split(":")[1])
    if not o:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    cx = ctx(c.from_user.id)
    cx["org"] = cx["cp_org"] = o["login"]
    kb = (
        Kb()
        .row(B(t("btn.org_repos"), "orr", "case"), B(t("btn.copilot"), "cpv", "brain"))
        .row(B(t("btn.github"), url=f"https://github.com/{o['login']}", ic="link"), B(t("btn.back"), "og"))
    )
    await show(c, t("og.card", login=esc(o["login"]), desc=esc(o.get("description") or "-")), kb)


@router.callback_query(F.data == "orr")
async def cb_org_repos(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    org = ctx(c.from_user.id)["org"]
    try:
        repos = await g.org_repos(org)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "og")))
    await paged(c, "org_repos", repos, t("og.repos_title", org=esc(org)), repo_label, "ro", "og")


# ================================================================== gists
@router.callback_query(F.data == "gl")
async def cb_gists(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        gists = await g.gists()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    await paged(
        c, "gists", gists, t("gl.title"),
        lambda x: ("🌐 " if x["public"] else "🔒 ") + trunc(x.get("description") or next(iter(x["files"]), "gist"), 45),
        "gi", "home", extra=[[B(t("btn.new_gist"), "gn", "new")]],
    )


@router.callback_query(F.data.startswith("gi:"))
async def cb_gist_item(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    it = list_item(c, "gists", c.data.split(":")[1])
    if not it:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    cx = ctx(c.from_user.id)
    cx["gist"] = it["id"]
    try:
        full = await g.gist(it["id"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "gl")))
    files = list(full["files"].values())
    first = (files[0].get("content") or "") if files else ""
    text = t(
        "gl.card", desc=esc(full.get("description") or "-"), vis=t("vis.public") if full["public"] else t("vis.private"),
        files=esc(", ".join(f["filename"] for f in files)), date=fdate(full["updated_at"]),
        preview=esc(trunc(first, 700)),
    )
    kb = Kb().row(B(t("btn.github"), url=full["html_url"], ic="link"), B(t("btn.delete_gist"), "gd", "no")).row(B(t("btn.back"), "gl"))
    await show(c, text, kb)


@router.callback_query(F.data == "gd")
async def cb_gd(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    await show(c, t("gl.confirm_delete"), Kb().row(B(t("btn.yes_delete"), "gdy", "bomb"), B(t("btn.cancel"), "gl")))


@router.callback_query(F.data == "gdy")
async def cb_gdy(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    await c.answer()
    try:
        await g.delete_gist(ctx(c.from_user.id)["gist"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "gl")))
    tlog(f"{e('bomb')} <b>Gist deleted</b> — {wl(c)}")
    await show(c, t("gl.deleted"), Kb().row(B(t("btn.back"), "gl")))


@router.callback_query(F.data == "gn")
async def cb_gn(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "gist_name", tf(c)("gl.name_prompt"), back="gl")


@on_input("gist_name")
async def in_gist_name(m: Message, state, bot, a):
    name = (m.text or "").strip()
    if not name or "/" in name:
        await show(m, tf(m)("invalid.name"))
        return False
    ctx(m.from_user.id)["newgist"] = {"name": name}
    await ask(m, state, "gist_body", tf(m)("gl.body_prompt"), back="gl")
    return False


@on_input("gist_body")
async def in_gist_body(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    ctx(m.from_user.id)["newgist"]["body"] = m.text
    kb = Kb().row(B(t("btn.public"), "gv:1", "globe"), B(t("btn.secret"), "gv:0", "lock"))
    await show(m, t("gl.vis_prompt"), kb)
    return True


@router.callback_query(F.data.startswith("gv:"))
async def cb_gv(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    n = ctx(c.from_user.id).get("newgist")
    await c.answer()
    if not n:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    try:
        r = await g.create_gist(n["name"], n["body"], public=c.data.endswith("1"))
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "gl")))
    tlog(f"{e('new')} <b>Gist created</b> — {wl(c)}")
    await show(c, t("gl.created"), Kb().row(B(t("btn.github"), url=r["html_url"], ic="link"), B(t("btn.back"), "gl")))


# ================================================================== GitHub inbox (unread notifications)
@router.callback_query(F.data == "ib")
async def cb_inbox(c: CallbackQuery, state: FSMContext | None = None):
    if state:
        await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        items = await g.notifications()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    await paged(
        c, "inbox", items, t("ib.title"),
        lambda n: f"🔔 {trunc(n['repository']['name'], 18)} · {trunc(n['subject']['title'], 32)}", "nbi", "home",
        extra=[[B(t("btn.mark_all"), "nba", "ok")]],
    )


@router.callback_query(F.data.startswith("nbi:"))
async def cb_inbox_item(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    n = list_item(c, "inbox", c.data.split(":")[1])
    if not n:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["nb"] = n["id"]
    url = html_url(n["subject"].get("url"), n["repository"]["html_url"])
    text = t(
        "ib.card", repo=esc(n["repository"]["full_name"]), type=esc(t(f"ntype.{n['subject']['type']}")),
        title=esc(n["subject"]["title"]), reason=esc(t(f"reason.{n['reason']}")), date=fdate(n["updated_at"]),
    )
    kb = Kb().row(B(t("btn.github"), url=url, ic="link"), B(t("btn.mark_read"), "nbr", "ok")).row(B(t("btn.back"), "ib"))
    await show(c, text, kb)


@router.callback_query(F.data == "nbr")
async def cb_nbr(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    try:
        await g.mark_thread_read(ctx(c.from_user.id)["nb"])
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "ib")))
    await c.answer("✅")
    await cb_inbox(c)


@router.callback_query(F.data == "nba")
async def cb_nba(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    try:
        await g.mark_all_read()
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "ib")))
    await c.answer("✅")
    await cb_inbox(c)
