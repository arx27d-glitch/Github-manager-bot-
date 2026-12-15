"""Background poller: GitHub activity -> Telegram notifications.

Covers: GitHub inbox (issues, PRs, mentions, review requests, CI, invitations, security alerts),
new followers / unfollows, new stars and new forks on the user's own repositories.
GitHub has no webhook for a personal account, so we poll (conditional on `since`, cheap).
"""
import asyncio
import logging
import os
import time

from ghbot import storage
from ghbot.core import B, Kb, esc, safe_send
from ghbot.github_api import GitHub, GitHubError, html_url
from ghbot.i18n import tr

POLL = int(os.getenv("NOTIFY_INTERVAL", "120"))  # seconds between polls
SLOW_EVERY = 3  # followers/stars/forks are checked every Nth poll
MAX_EVENTS = 10  # per user per poll (rest summarised)
_tick: dict[int, int] = {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


async def run(bot):
    await asyncio.sleep(15)
    while True:
        try:
            await poll_all(bot)
        except Exception:
            logging.exception("notifier loop failed")
        await asyncio.sleep(POLL)


async def poll_all(bot):
    watches = await asyncio.to_thread(storage.list_watch)
    sem = asyncio.Semaphore(5)

    async def one(w):
        async with sem:
            try:
                await check_user(bot, w)
            except Exception:
                logging.exception("notify check failed for %s", w.get("_id"))

    await asyncio.gather(*(one(w) for w in watches))


async def _followers(gh: GitHub):
    out, complete = [], True
    for page in (1, 2, 3):
        d = await gh.followers(page)
        out += [(x["id"], x["login"]) for x in d]
        if len(d) < 100:
            break
    else:
        complete = False  # 300+ followers: only the newest 300 are tracked
    return out, complete


async def _owned_repos(gh: GitHub):
    repos = []
    for page in (1, 2, 3):
        d = await gh.owned_repos(page)
        repos += d
        if len(d) < 100:
            break
    return repos


async def check_user(bot, w: dict):
    uid = w["_id"]
    token = await asyncio.to_thread(storage.get_token, uid)
    if not token:
        await asyncio.to_thread(storage.set_watch, uid, on=False)
        return
    gh = GitHub(token)
    init = bool(w.get("init"))
    n = _tick.get(uid, 0)
    _tick[uid] = n + 1
    want = lambda k, d=True: bool(w.get(k, d))  # noqa: E731
    events: list[tuple] = []
    upd: dict = {}
    try:
        # ---- GitHub inbox
        if want("notif"):
            since = w.get("last_notif") or _now_iso()
            newest = since
            if init:
                for th in await gh.notifications(since=since) or []:
                    ts = th.get("updated_at", "")
                    if ts > since:
                        events.append(("notif", th))
                        newest = max(newest, ts)
            else:
                newest = _now_iso()
            upd["last_notif"] = newest
        # ---- slower checks
        if (not init) or n % SLOW_EVERY == 0:
            if want("followers"):
                cur, complete = await _followers(gh)
                seen = {int(i): lg for i, lg in w.get("followers_seen", [])}
                if init:
                    for fid, login in cur:
                        if fid not in seen:
                            events.append(("follow", login))
                    if complete:
                        curids = {fid for fid, _ in cur}
                        for sid, login in seen.items():
                            if sid not in curids:
                                events.append(("unfollow", login))
                upd["followers_seen"] = [[i, lg] for i, lg in cur]
            if want("stars") or want("forks"):
                repos = await _owned_repos(gh)
                old = {r[0]: (r[1], r[2]) for r in w.get("repos", [])}
                if init:
                    for r in repos:
                        full = r["full_name"]
                        if full not in old:
                            continue
                        os_, of = old[full]
                        if want("stars") and r["stargazers_count"] > os_:
                            d = r["stargazers_count"] - os_
                            page = max(1, (r["stargazers_count"] + 99) // 100)
                            users = [x["user"]["login"] for x in await gh.stargazers_page(full, page)][-d:]
                            events.append(("star", r, d, users))
                        if want("forks") and r["forks_count"] > of:
                            d = r["forks_count"] - of
                            fk = await gh.forks(full, min(d, 10))
                            events.append(("fork", r, d, [f["owner"]["login"] for f in fk]))
                upd["repos"] = [[r["full_name"], r["stargazers_count"], r["forks_count"]] for r in repos]
    except GitHubError as ex:
        if ex.status == 401:
            await asyncio.to_thread(storage.set_watch, uid, on=False)
            lang = await asyncio.to_thread(storage.get_lang, uid)
            await safe_send(bot, uid, tr(lang or "en", "n.badtoken"))
        else:
            logging.warning("notify %s: %s", uid, ex)
        return

    await asyncio.to_thread(storage.set_watch, uid, init=True, **upd)
    if not events:
        return
    recipients = [uid]
    if want("cc", False):
        recipients += await asyncio.to_thread(storage.delegates_of, uid)
    for rid in recipients:
        lang = await asyncio.to_thread(storage.get_lang, rid)
        await _deliver(bot, rid, lang or "en", events)


async def _deliver(bot, rid: int, lang: str, events: list):
    T = lambda key, **kw: tr(lang, key, **kw)  # noqa: E731
    for ev in events[:MAX_EVENTS]:
        kind = ev[0]
        kb = Kb()
        if kind == "notif":
            th = ev[1]
            url = html_url(th["subject"].get("url"), th["repository"]["html_url"])
            text = T(
                "n.notif", repo=esc(th["repository"]["full_name"]), type=esc(T(f"ntype.{th['subject']['type']}")),
                title=esc(th["subject"]["title"]), reason=esc(T(f"reason.{th['reason']}")),
            )
            kb.row(B(T("btn.github"), url=url, ic="link"))
        elif kind in ("follow", "unfollow"):
            login = ev[1]
            text = T(f"n.{kind}", login=esc(login), url=f"https://github.com/{esc(login)}")
            kb.row(B(T("btn.github"), url=f"https://github.com/{login}", ic="link"))
        elif kind == "star":
            _, r, d, users = ev
            text = T("n.star", repo=esc(r["full_name"]), n=d, users=esc(", ".join(users) or "-"), total=r["stargazers_count"])
            kb.row(B(T("btn.github"), url=r["html_url"], ic="link"))
        else:  # fork
            _, r, d, users = ev
            text = T("n.fork", repo=esc(r["full_name"]), n=d, users=esc(", ".join(users) or "-"), total=r["forks_count"])
            kb.row(B(T("btn.github"), url=r["html_url"], ic="link"))
        await safe_send(bot, rid, text, kb)
        await asyncio.sleep(0.05)
    if len(events) > MAX_EVENTS:
        await safe_send(bot, rid, T("n.more", n=len(events) - MAX_EVENTS))
