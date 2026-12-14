"""Repositories: list, menu, files, upload, branches, commits, settings, collaborators, releases, README, star/fork."""
import asyncio
import io
import os
import re
import zipfile

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import storage
from core import (B, S, TG_MAX_DOWNLOAD, Kb, acting_owner, ask, ctx, err_text, esc, fdate, list_item, need_gh,
                  on_input, paged, show, tf, trunc, wl)
from emoji import e
from logger import tlog

router = Router()
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MAX_FILES = 3000
MAX_TOTAL = 60 * 1024 * 1024
REPO_KINDS = ("repos", "starred", "search_repos", "org_repos", "user_repos")


def repo_label(r) -> str:
    return ("🔒 " if r.get("private") else "🌐 ") + r["full_name"]


# ------------------------------------------------------------------ repo list / open
@router.callback_query(F.data == "rps")
async def cb_repos(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    t = tf(c)
    g = await need_gh(c)
    if not g:
        return
    try:
        repos = await g.list_repos()
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    await paged(c, "repos", repos, t("repos.title"), repo_label, "ro", "home",
                extra=[[B(t("btn.newrepo"), "nr", "new")]])


@router.callback_query(F.data.startswith("ro:"))
async def cb_open_repo(c: CallbackQuery, state: FSMContext):
    await state.clear()
    r = list_item(c, REPO_KINDS, c.data.split(":")[1])
    await c.answer()
    if not r:
        return await show(c, tf(c)("expired"), Kb().row(B(tf(c)("btn.home"), "home")))
    await open_repo(c, r["full_name"])


async def open_repo(ev, full: str):
    cx = ctx(ev.from_user.id)
    cx.update(repo=full, branch=None, path="")
    await repo_menu(ev)


async def repo_menu(ev):
    uid = ev.from_user.id
    cx = ctx(uid)
    t = tf(ev)
    g = await need_gh(ev)
    if not g:
        return
    try:
        r = await g.get_repo(cx["repo"])
        starred = await g.is_starred(cx["repo"])
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.home"), "home")))
    if not cx.get("branch"):
        cx["branch"] = r["default_branch"]
    cx.update(private=r["private"], default_branch=r["default_branch"], url=r["html_url"], starred=starred,
              archived=r.get("archived", False))
    text = t(
        "repo.card", name=esc(r["full_name"]), desc=esc(r["description"] or t("repo.nodesc")),
        vis=t("vis.private") if r["private"] else t("vis.public"), stars=r["stargazers_count"],
        forks=r["forks_count"], issues=r["open_issues_count"], branch=esc(cx["branch"]),
        language=esc(r.get("language") or "-"), updated=fdate(r["pushed_at"] or r["updated_at"]),
    )
    if cx["archived"]:
        text += "\n" + t("repo.archived")
    kb = (
        Kb()
        .row(B(t("btn.files"), "fb0", "case"), B(t("btn.upload"), "up", "up"))
        .row(B(t("btn.newfile"), "nf", "spark"), B(t("btn.branches"), "br"), B(t("btn.commits"), "cm"))
        .row(B(t("btn.issues"), "il:open", "alarm"), B(t("btn.pulls"), "pl:open", "link"), B(t("btn.actions"), "al", "bolt"))
        .row(B(t("btn.releases"), "rl", "new"), B(t("btn.collabs"), "co", "ninja"), B(t("btn.readme"), "rd"))
        .row(B(t("btn.unstar") if starred else t("btn.star"), "st", "star"), B(t("btn.fork"), "fk"), B(t("btn.zip"), "zip", "down"))
        .row(B(t("btn.settings"), "rset", "gear"), B(t("btn.github"), url=r["html_url"], ic="link"))
        .row(B(t("btn.repos"), "rps"), B(t("btn.home"), "home"))
    )
    await show(ev, text, kb)


@router.callback_query(F.data == "rm")
async def cb_rm(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await repo_menu(c)


# ------------------------------------------------------------------ star / fork / readme / zip
@router.callback_query(F.data == "st")
async def cb_star(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        if cx.get("starred"):
            await g.unstar(cx["repo"])
        else:
            await g.star(cx["repo"])
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "rm")))
    await c.answer("⭐")
    await repo_menu(c)


@router.callback_query(F.data == "fk")
async def cb_fork(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer("🍴")
    try:
        r = await g.fork(cx["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    cx["fork_full"] = r["full_name"]
    tlog(f"{e('new')} <b>Fork</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> → <code>{esc(r['full_name'])}</code>")
    await show(c, t("fork.ok", name=esc(r["full_name"])), Kb().row(B(t("btn.open_fork"), "fko"), B(t("btn.back"), "rm")))


@router.callback_query(F.data == "fko")
async def cb_fork_open(c: CallbackQuery):
    await c.answer()
    full = ctx(c.from_user.id).get("fork_full")
    if full:
        await open_repo(c, full)


@router.callback_query(F.data == "rd")
async def cb_readme(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        txt = await g.readme(cx["repo"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    body = f"<pre>{esc(txt[:3300])}{'…' if len(txt) > 3300 else ''}</pre>"
    await show(c, f"📖 <b>{esc(cx['repo'])}</b>\n{body}", Kb().row(B(t("btn.back"), "rm")))


@router.callback_query(F.data == "zip")
async def cb_zip(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer(t("zip.working"))
    try:
        data = await g.zipball(cx["repo"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex, t), new=True)
    if len(data) > 49 * 1024 * 1024:
        return await show(c, t("zip.toobig"), new=True)
    tlog(f"{e('down')} <b>Repo ZIP downloaded</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>")
    await c.message.answer_document(BufferedInputFile(data, cx["repo"].split("/")[-1] + f"-{cx['branch']}.zip"))


# ------------------------------------------------------------------ file browser
async def browse(ev):
    cx = ctx(ev.from_user.id)
    t = tf(ev)
    g = await need_gh(ev)
    if not g:
        return
    try:
        items = await g.contents(cx["repo"], cx["path"], cx["branch"])
    except Exception as ex:
        return await show(ev, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    if not isinstance(items, list):
        items = [items]
    items = sorted(items, key=lambda x: (x["type"] != "dir", x["name"].lower()))
    extra = [[B(t("btn.upload_here"), "up", "up"), B(t("btn.newfile"), "nf", "spark")]]
    if cx["path"]:
        extra.append([B(t("btn.up"), "fup")])
    title = t("files.title", repo=esc(cx["repo"]), path=esc("/" + cx["path"]), branch=esc(cx["branch"]))
    await paged(ev, "files", items, title, lambda it: ("📁 " if it["type"] == "dir" else "📄 ") + it["name"],
                "fi", "rm", extra=extra)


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


@router.callback_query(F.data == "fl")
async def cb_fl(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await browse(c)


@router.callback_query(F.data.startswith("fi:"))
async def cb_item(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    t = tf(c)
    it = list_item(c, "files", c.data.split(":")[1])
    await c.answer()
    if not it:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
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
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "fl")))
    cx["file_sha"] = sha
    try:
        preview, is_text = data.decode("utf-8"), True
    except UnicodeDecodeError:
        preview, is_text = "", False
    body = (f"<pre>{esc(preview[:1500])}{'…' if len(preview) > 1500 else ''}</pre>" if is_text else t("file.binary"))
    kb = Kb()
    if is_text:
        kb.row(B(t("btn.edit"), "fe", "spark"), B(t("btn.download"), "fx", "down"))
    else:
        kb.row(B(t("btn.download"), "fx", "down"), B(t("btn.replace"), "fe"))
    if is_text and os.getenv("AI_API_KEY"):
        kb.row(B(t("btn.ai_explain"), "aif:explain", "brain"), B(t("btn.ai_bugs"), "aif:bugs", "eye"))
    kb.row(B(t("btn.delete_file"), "fd", "no"), B(t("btn.back"), "fl"))
    await show(c, f"📄 <b>{esc(it['path'])}</b> • {len(data)} B\n{body}", kb)


@router.callback_query(F.data == "fx")
async def cb_fx(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    await c.answer("⬇️")
    try:
        _, data = await g.get_file(cx["repo"], cx["file"], cx["branch"])
        await c.message.answer_document(BufferedInputFile(data, cx["file"].rsplit("/", 1)[-1]))
    except Exception as ex:
        await show(c, err_text(ex, tf(c)), new=True)


@router.callback_query(F.data == "fd")
async def cb_fd(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    kb = Kb().row(B(t("btn.yes_delete"), "fdy", "bomb"), B(t("btn.cancel"), "fl"))
    await show(c, t("file.confirm_delete", file=esc(ctx(c.from_user.id)["file"])), kb)


@router.callback_query(F.data == "fdy")
async def cb_fdy(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer()
    try:
        await g.delete_file(cx["repo"], cx["file"], cx["file_sha"], f"Delete {cx['file']} via Telegram bot", cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "fl")))
    tlog(f"{e('bomb')} <b>File deleted</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['file'])}</code>")
    await show(c, t("file.deleted", file=esc(cx["file"])), Kb().row(B(t("btn.back"), "fl")))


async def _read_payload(m: Message, bot: Bot):
    """Text message or document -> bytes (None if unsupported / too big)."""
    if m.document:
        if (m.document.file_size or 0) > TG_MAX_DOWNLOAD:
            return None
        buf = await bot.download(m.document, destination=io.BytesIO())
        return buf.getvalue()
    if m.text:
        return m.text.encode()
    return None


@router.callback_query(F.data == "fe")
async def cb_fe(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "edit_file", tf(c)("file.edit_prompt", file=esc(ctx(c.from_user.id)["file"])), back="fl")


@on_input("edit_file")
async def in_edit_file(m: Message, state, bot: Bot, a):
    t = tf(m)
    cx = ctx(m.from_user.id)
    g = await need_gh(m)
    if not g:
        return True
    data = await _read_payload(m, bot)
    if data is None:
        await show(m, t("file.too_big"))
        return False
    await g.put_file(cx["repo"], cx["file"], data, f"Update {cx['file']} via Telegram bot", cx["branch"], cx.get("file_sha"))
    tlog(f"{e('spark')} <b>File edited</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['file'])}</code>")
    await show(m, t("file.updated", file=esc(cx["file"])), Kb().row(B(t("btn.back"), "fl")))
    return True


@router.callback_query(F.data == "nf")
async def cb_nf(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    await ask(c, state, "nf_name", tf(c)("nf.name_prompt", folder=esc("/" + cx.get("path", ""))), back="rm")


@on_input("nf_name")
async def in_nf_name(m: Message, state, bot, a):
    t = tf(m)
    cx = ctx(m.from_user.id)
    name = (m.text or "").strip().strip("/")
    if not name or ".." in name.split("/"):
        await show(m, t("invalid.path"))
        return False
    cx["new_file"] = name if "/" in name else f"{cx.get('path', '')}/{name}".strip("/")
    await ask(m, state, "nf_body", t("nf.body_prompt", file=esc(cx["new_file"])), back="rm")
    return False


@on_input("nf_body")
async def in_nf_body(m: Message, state, bot: Bot, a):
    t = tf(m)
    cx = ctx(m.from_user.id)
    g = await need_gh(m)
    if not g:
        return True
    data = await _read_payload(m, bot)
    if data is None:
        await show(m, t("file.too_big"))
        return False
    await g.put_file(cx["repo"], cx["new_file"], data, f"Add {cx['new_file']} via Telegram bot", cx["branch"])
    tlog(f"{e('new')} <b>File created</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['new_file'])}</code>")
    await show(m, t("nf.created", file=esc(cx["new_file"])), Kb().row(B(t("btn.back"), "rm")))
    return True


# ------------------------------------------------------------------ branches / commits
@router.callback_query(F.data == "br")
async def cb_br(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        brs = await g.branches(cx["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    await paged(c, "branches", brs, t("br.title", branch=esc(cx["branch"])),
                lambda b: ("✅ " if b["name"] == cx["branch"] else "🌿 ") + b["name"], "bs", "rm",
                extra=[[B(t("btn.new_branch"), "bn", "new")]])


@router.callback_query(F.data.startswith("bs:"))
async def cb_bs(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    b = list_item(c, "branches", c.data.split(":")[1])
    if not b:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["sel_branch"] = b["name"]
    kb = (
        Kb()
        .row(B(t("btn.use_branch"), "bu", "ok"), B(t("btn.delete_branch"), "bd", "no"))
        .row(B(t("btn.new_pr_from"), "pnb", "link"))
        .row(B(t("btn.back"), "br"))
    )
    await show(c, t("br.card", name=esc(b["name"]), sha=esc(b["commit"]["sha"][:7])), kb)


@router.callback_query(F.data == "bu")
async def cb_bu(c: CallbackQuery):
    cx = ctx(c.from_user.id)
    cx["branch"] = cx.get("sel_branch", cx["branch"])
    cx["path"] = ""
    await c.answer("✅")
    await repo_menu(c)


@router.callback_query(F.data == "bd")
async def cb_bd(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    kb = Kb().row(B(t("btn.yes_delete"), "bdy", "bomb"), B(t("btn.cancel"), "br"))
    await show(c, t("br.confirm_delete", name=esc(ctx(c.from_user.id).get("sel_branch"))), kb)


@router.callback_query(F.data == "bdy")
async def cb_bdy(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer()
    try:
        await g.delete_branch(cx["repo"], cx["sel_branch"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "br")))
    tlog(f"{e('bomb')} <b>Branch deleted</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['sel_branch'])}</code>")
    if cx["branch"] == cx["sel_branch"]:
        cx["branch"] = cx.get("default_branch")
    await show(c, t("br.deleted"), Kb().row(B(t("btn.back"), "br")))


@router.callback_query(F.data == "bn")
async def cb_bn(c: CallbackQuery, state: FSMContext):
    await c.answer()
    cx = ctx(c.from_user.id)
    await ask(c, state, "bn_name", tf(c)("br.new_prompt", base=esc(cx["branch"])), back="br")


@on_input("bn_name")
async def in_bn_name(m: Message, state, bot, a):
    t = tf(m)
    name = (m.text or "").strip()
    if not name or " " in name:
        await show(m, t("invalid.name"))
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    await g.create_branch(cx["repo"], name, cx["branch"])
    cx["sel_branch"] = name
    tlog(f"{e('new')} <b>Branch created</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(name)}</code>")
    await show(m, t("br.created", name=esc(name)), Kb().row(B(t("btn.use_branch"), "bu", "ok"), B(t("btn.back"), "br")))
    return True


@router.callback_query(F.data == "cm")
async def cb_cm(c: CallbackQuery):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    try:
        cs = await g.commits(cx["repo"], cx["branch"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    lines = []
    for x in cs:
        msg = x["commit"]["message"].splitlines()[0][:60]
        author = (x.get("author") or {}).get("login") or x["commit"]["author"]["name"]
        lines.append(f'• <a href="{x["html_url"]}">{x["sha"][:7]}</a> {esc(msg)} — <i>{esc(author)}</i>')
    await show(c, t("cm.title", branch=esc(cx["branch"])) + "\n\n" + "\n".join(lines), Kb().row(B(t("btn.back"), "rm")))


# ------------------------------------------------------------------ repository settings
@router.callback_query(F.data == "rset")
async def cb_rset(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    t = tf(c)
    cx = ctx(c.from_user.id)
    kb = (
        Kb()
        .row(B(t("btn.rename"), "rn"), B(t("btn.description"), "ds"), B(t("btn.topics"), "tp"))
        .row(B(t("btn.make_public") if cx.get("private") else t("btn.make_private"), "vis", "lock"),
             B(t("btn.unarchive") if cx.get("archived") else t("btn.archive"), "arc"))
        .row(B(t("btn.delete_repo"), "rdel", "bomb"))
        .row(B(t("btn.back"), "rm"))
    )
    await show(c, t("set.title", name=esc(cx["repo"])), kb)


@router.callback_query(F.data == "rn")
async def cb_rn(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "rename", tf(c)("set.rename_prompt"), back="rset")


@on_input("rename")
async def in_rename(m: Message, state, bot, a):
    t = tf(m)
    name = (m.text or "").strip()
    if not NAME_RE.match(name):
        await show(m, t("invalid.repo_name"))
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    r = await g.update_repo(cx["repo"], name=name)
    tlog(f"{e('pin')} <b>Repo renamed</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code> → <code>{esc(r['full_name'])}</code>")
    cx["repo"] = r["full_name"]
    await show(m, t("set.renamed", name=esc(r["full_name"])), Kb().row(B(t("btn.back"), "rm")))
    return True


@router.callback_query(F.data == "ds")
async def cb_ds(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "describe", tf(c)("set.desc_prompt"), back="rset")


@on_input("describe")
async def in_describe(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    text = "" if m.text.strip() == "-" else m.text.strip()[:350]
    await g.update_repo(ctx(m.from_user.id)["repo"], description=text)
    await show(m, t("set.desc_done"), Kb().row(B(t("btn.back"), "rm")))
    return True


@router.callback_query(F.data == "tp")
async def cb_tp(c: CallbackQuery, state: FSMContext):
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        names = await g.topics(ctx(c.from_user.id)["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rset")))
    await ask(c, state, "topics", t("set.topics_prompt", current=esc(", ".join(names) or "-")), back="rset")


@on_input("topics")
async def in_topics(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    raw = "" if m.text.strip() == "-" else m.text
    names = [x for x in re.split(r"[,\s]+", raw.lower()) if x][:20]
    await g.set_topics(ctx(m.from_user.id)["repo"], names)
    await show(m, t("set.topics_done"), Kb().row(B(t("btn.back"), "rm")))
    return True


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
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "rset")))
    await c.answer("✅")
    cx["private"] = r["private"]
    tlog(f"{e('globe')} <b>Visibility</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> → {'private' if r['private'] else 'public'}")
    await repo_menu(c)


@router.callback_query(F.data == "arc")
async def cb_arc(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    cx = ctx(c.from_user.id)
    try:
        await g.update_repo(cx["repo"], archived=not cx.get("archived"))
    except Exception as ex:
        await c.answer()
        return await show(c, err_text(ex, tf(c)), Kb().row(B(tf(c)("btn.back"), "rset")))
    await c.answer("✅")
    tlog(f"{e('lock')} <b>Archive toggled</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>")
    await repo_menu(c)


@router.callback_query(F.data == "rdel")
async def cb_rdel(c: CallbackQuery, state: FSMContext):
    await c.answer()
    t = tf(c)
    uid = c.from_user.id
    if acting_owner(uid) != uid:
        return await show(c, t("owner.only"), Kb().row(B(t("btn.back"), "rset")))
    cx = ctx(uid)
    await ask(c, state, "rdel", t("rdel.prompt", name=esc(cx["repo"])), back="rset")


@on_input("rdel")
async def in_rdel(m: Message, state, bot, a):
    t = tf(m)
    cx = ctx(m.from_user.id)
    if (m.text or "").strip() != cx["repo"]:
        await show(m, t("rdel.mismatch"))
        return False
    g = await need_gh(m)
    if not g:
        return True
    await g.delete_repo(cx["repo"])
    tlog(f"{e('skull')} <b>REPO DELETED</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code>")
    await show(m, t("rdel.done", name=esc(cx["repo"])), Kb().row(B(t("btn.repos"), "rps")))
    return True


# ------------------------------------------------------------------ collaborators
@router.callback_query(F.data == "co")
async def cb_co(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        users = await g.collaborators(ctx(c.from_user.id)["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    await paged(c, "collabs", users, t("co.title"), lambda u: "👤 " + u["login"], "coi", "rm",
                extra=[[B(t("btn.add_collab"), "coa", "ok")]])


@router.callback_query(F.data.startswith("coi:"))
async def cb_coi(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    u = list_item(c, "collabs", c.data.split(":")[1])
    if not u:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["co_user"] = u["login"]
    perms = u.get("permissions") or {}
    role = "admin" if perms.get("admin") else "push" if perms.get("push") else "read"
    kb = Kb().row(B(t("btn.remove_collab"), "cor", "no")).row(B(t("btn.back"), "co"))
    await show(c, t("co.card", login=esc(u["login"]), role=role), kb)


@router.callback_query(F.data == "cor")
async def cb_cor(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer()
    try:
        await g.remove_collaborator(cx["repo"], cx["co_user"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "co")))
    tlog(f"{e('no')} <b>Collaborator removed</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['co_user'])}</code>")
    await show(c, t("co.removed"), Kb().row(B(t("btn.back"), "co")))


@router.callback_query(F.data == "coa")
async def cb_coa(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "co_add", tf(c)("co.add_prompt"), back="co")


@on_input("co_add")
async def in_co_add(m: Message, state, bot, a):
    t = tf(m)
    login = (m.text or "").strip().lstrip("@")
    if not login:
        return False
    ctx(m.from_user.id)["co_user"] = login
    kb = (
        Kb()
        .row(B("👁 read", "cop:pull"), B("✏️ write", "cop:push"), B("👑 admin", "cop:admin"))
        .row(B(t("btn.cancel"), "co"))
    )
    await show(m, t("co.perm_prompt", login=esc(login)), kb)
    return True


@router.callback_query(F.data.startswith("cop:"))
async def cb_cop(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    perm = c.data.split(":")[1]
    await c.answer()
    try:
        await g.add_collaborator(cx["repo"], cx["co_user"], perm)
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "co")))
    tlog(f"{e('ok')} <b>Collaborator invited</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code> / <code>{esc(cx['co_user'])}</code> ({perm})")
    await show(c, t("co.invited", login=esc(cx["co_user"])), Kb().row(B(t("btn.back"), "co")))


# ------------------------------------------------------------------ releases
@router.callback_query(F.data == "rl")
async def cb_rl(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    try:
        rels = await g.releases(ctx(c.from_user.id)["repo"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rm")))
    await paged(c, "releases", rels, t("rl.title"), lambda r: "🏷 " + trunc(r.get("name") or r["tag_name"], 40), "rli", "rm",
                extra=[[B(t("btn.new_release"), "rln", "new")]])


@router.callback_query(F.data.startswith("rli:"))
async def cb_rli(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    r = list_item(c, "releases", c.data.split(":")[1])
    if not r:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    ctx(c.from_user.id)["sel_release"] = r["id"]
    flags = " ".join(x for x, on in (("draft", r["draft"]), ("pre-release", r["prerelease"])) if on) or "-"
    text = t("rl.card", tag=esc(r["tag_name"]), name=esc(r.get("name") or "-"), date=fdate(r.get("published_at") or r.get("created_at")),
             flags=esc(flags), body=esc(trunc(r.get("body") or "-", 800)))
    kb = Kb().row(B(t("btn.github"), url=r["html_url"], ic="link"), B(t("btn.delete_release"), "rld", "no")).row(B(t("btn.back"), "rl"))
    await show(c, text, kb)


@router.callback_query(F.data == "rld")
async def cb_rld(c: CallbackQuery):
    await c.answer()
    t = tf(c)
    await show(c, t("rl.confirm_delete"), Kb().row(B(t("btn.yes_delete"), "rldy", "bomb"), B(t("btn.cancel"), "rl")))


@router.callback_query(F.data == "rldy")
async def cb_rldy(c: CallbackQuery):
    g = await need_gh(c)
    if not g:
        return
    t = tf(c)
    cx = ctx(c.from_user.id)
    await c.answer()
    try:
        await g.delete_release(cx["repo"], cx["sel_release"])
    except Exception as ex:
        return await show(c, err_text(ex, t), Kb().row(B(t("btn.back"), "rl")))
    tlog(f"{e('bomb')} <b>Release deleted</b> — {wl(c)}\n<code>{esc(cx['repo'])}</code>")
    await show(c, t("rl.deleted"), Kb().row(B(t("btn.back"), "rl")))


@router.callback_query(F.data == "rln")
async def cb_rln(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await ask(c, state, "rl_tag", tf(c)("rl.tag_prompt"), back="rl")


@on_input("rl_tag")
async def in_rl_tag(m: Message, state, bot, a):
    t = tf(m)
    tag = (m.text or "").strip()
    if not tag or " " in tag:
        await show(m, t("invalid.name"))
        return False
    ctx(m.from_user.id)["rel"] = {"tag": tag}
    await ask(m, state, "rl_name", t("rl.name_prompt"), back="rl")
    return False


@on_input("rl_name")
async def in_rl_name(m: Message, state, bot, a):
    if not m.text:
        return False
    rel = ctx(m.from_user.id)["rel"]
    rel["name"] = rel["tag"] if m.text.strip() == "-" else m.text.strip()
    await ask(m, state, "rl_body", tf(m)("rl.body_prompt"), back="rl")
    return False


@on_input("rl_body")
async def in_rl_body(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    g = await need_gh(m)
    if not g:
        return True
    cx = ctx(m.from_user.id)
    rel = cx["rel"]
    body = "" if m.text.strip() == "-" else m.text
    r = await g.create_release(cx["repo"], rel["tag"], rel["name"], body, cx["branch"])
    tlog(f"{e('new')} <b>Release created</b> — {wl(m)}\n<code>{esc(cx['repo'])}</code> {esc(rel['tag'])}")
    await show(m, t("rl.created", tag=esc(rel["tag"])), Kb().row(B(t("btn.github"), url=r["html_url"], ic="link"), B(t("btn.back"), "rl")))
    return True


# ------------------------------------------------------------------ new repository wizard
@router.callback_query(F.data == "nr")
async def cb_nr(c: CallbackQuery, state: FSMContext):
    await c.answer()
    if not await need_gh(c):
        return
    await ask(c, state, "nr_name", tf(c)("nr.name_prompt"))


@on_input("nr_name")
async def in_nr_name(m: Message, state, bot, a):
    t = tf(m)
    name = (m.text or "").strip()
    if not NAME_RE.match(name):
        await show(m, t("invalid.repo_name"))
        return False
    ctx(m.from_user.id)["new"] = {"name": name}
    await ask(m, state, "nr_desc", t("nr.desc_prompt"))
    return False


@on_input("nr_desc")
async def in_nr_desc(m: Message, state, bot, a):
    t = tf(m)
    if not m.text:
        return False
    ctx(m.from_user.id)["new"]["desc"] = "" if m.text.strip() == "-" else m.text.strip()[:350]
    kb = Kb().row(B(t("btn.private"), "nv:1", "lock"), B(t("btn.public"), "nv:0", "globe"))
    await show(m, t("nr.vis_prompt"), kb)
    return True


@router.callback_query(F.data.startswith("nv:"))
async def cb_nv(c: CallbackQuery, state: FSMContext):
    await c.answer()
    t = tf(c)
    cx = ctx(c.from_user.id)
    if "new" not in cx:
        return await show(c, t("expired"), Kb().row(B(t("btn.home"), "home")))
    cx["new"]["private"] = c.data.endswith("1")
    cx["collect"] = {"mode": "new", "files": {}, "dir": ""}
    await state.set_state(S.collect)
    kb = Kb().row(B(t("btn.empty_repo"), "cdone:m", "ok"), B(t("btn.cancel"), "ccancel", "no"))
    await show(c, t("nr.upload_prompt"), kb, new=True)


# ------------------------------------------------------------------ upload (files / ZIP) into existing repo
@router.callback_query(F.data == "up")
async def cb_up(c: CallbackQuery, state: FSMContext):
    await c.answer()
    t = tf(c)
    cx = ctx(c.from_user.id)
    cx["collect"] = {"mode": "existing", "files": {}, "dir": cx.get("path", "")}
    await state.set_state(S.collect)
    await show(c, t("up.prompt", repo=esc(cx["repo"]), folder=esc("/" + cx["collect"]["dir"]), branch=esc(cx["branch"])),
               Kb().row(B(t("btn.cancel"), "ccancel", "no")), new=True)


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
            raise ValueError(f"ZIP has {len(entries)} files (max {MAX_FILES}).")
        if entries and all(len(p) > 1 for _, p in entries) and len({p[0] for _, p in entries}) == 1:
            entries = [(i, p[1:]) for i, p in entries]  # strip single top-level folder
        for info, parts in entries:
            total += info.file_size
            if total > MAX_TOTAL:
                raise ValueError("ZIP is too large (max 60MB uncompressed).")
            files["/".join(parts)] = z.read(info)
    return files


@router.message(S.collect, F.document)
async def got_doc(m: Message, bot: Bot):
    t = tf(m)
    cx = ctx(m.from_user.id)
    col = cx.get("collect")
    if not col:
        return await show(m, t("expired"), Kb().row(B(t("btn.home"), "home")))
    doc = m.document
    if (doc.file_size or 0) > TG_MAX_DOWNLOAD:
        return await show(m, t("file.too_big"))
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
            added[cap if cap else f"{prefix}/{doc.file_name or 'file'}".strip("/")] = data
    except Exception as ex:
        return await show(m, err_text(ex, t))
    col["files"].update(added)
    kb = Kb()
    if col["mode"] == "existing":
        kb.row(B(t("btn.done_merge"), "cdone:m", "ok"), B(t("btn.done_replace"), "cdone:r", "bomb"))
    else:
        kb.row(B(t("btn.done_create"), "cdone:r", "ok"))
    kb.row(B(t("btn.cancel"), "ccancel", "no"))
    await show(m, t("up.added", n=len(added), total=len(col["files"])), kb)


@router.message(S.collect)
async def collect_other(m: Message):
    await show(m, tf(m)("up.only_files"))


@router.callback_query(F.data == "ccancel")
async def cb_ccancel(c: CallbackQuery, state: FSMContext):
    await state.clear()
    ctx(c.from_user.id).pop("collect", None)
    await c.answer("✖️")
    from h_account import home

    await home(c)


@router.callback_query(F.data.startswith("cdone:"))
async def cb_cdone(c: CallbackQuery, state: FSMContext):
    uid = c.from_user.id
    cx = ctx(uid)
    t = tf(c)
    col = cx.get("collect")
    g = await need_gh(c)
    if not g:
        return
    if not col:
        return await c.answer(t("expired"), show_alert=True)
    replace = c.data.endswith(":r")
    await c.answer(t("working"))
    await state.clear()
    try:
        if col["mode"] == "new":
            n = cx["new"]
            repo = await g.create_repo(n["name"], n.get("desc", ""), n["private"])
            cx.update(repo=repo["full_name"], branch=repo["default_branch"], path="")
            if col["files"]:
                await g.commit_files(repo["full_name"], repo["default_branch"], col["files"],
                                     f"Initial upload ({len(col['files'])} files) via Telegram bot", replace=True)
            done = t("nr.done", name=esc(repo["full_name"]), n=len(col["files"]))
        else:
            if not col["files"]:
                return await show(c, t("up.nothing"), new=True)
            await g.commit_files(cx["repo"], cx["branch"], col["files"],
                                 f"{'Replace' if replace else 'Upload'} {len(col['files'])} files via Telegram bot", replace=replace)
            done = t("up.done", n=len(col["files"]), repo=esc(cx["repo"]))
    except Exception as ex:
        return await show(c, err_text(ex, t) + "\n\n" + t("up.pending"), new=True)
    tlog(f"{e('up')} <b>{'Repo created' if col['mode'] == 'new' else ('Replace' if replace else 'Upload')}</b> — {wl(c)}\n"
         f"<code>{esc(cx['repo'])}</code> • {len(col['files'])} files")
    cx.pop("collect", None)
    cx.pop("new", None)
    await show(c, done, Kb().row(B(t("btn.open_repo"), "rm"), B(t("btn.home"), "home")), new=True)
