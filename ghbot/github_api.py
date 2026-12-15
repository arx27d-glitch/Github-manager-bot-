"""Async GitHub REST client (rate-limit aware) covering the main GitHub features."""
import asyncio
import base64
import re
import time
from urllib.parse import quote

import aiohttp

API = "https://api.github.com"
MAX_WAIT = 90  # seconds we are willing to sleep inside one call
STAR_ACCEPT = "application/vnd.github.star+json"


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def _is_limit(status, data, hdr) -> bool:
    if status not in (403, 429):
        return False
    msg = (data.get("message", "") if isinstance(data, dict) else str(data)).lower()
    return (
        "rate limit" in msg
        or "secondary" in msg
        or "abuse" in msg
        or "retry-after" in hdr
        or hdr.get("x-ratelimit-remaining") == "0"
    )


def _wait_time(hdr, attempt) -> float:
    if hdr.get("retry-after", "").isdigit():
        return int(hdr["retry-after"]) + 1
    if hdr.get("x-ratelimit-remaining") == "0" and hdr.get("x-ratelimit-reset", "").isdigit():
        return max(1, int(hdr["x-ratelimit-reset"]) - time.time() + 1)
    return 60 * (attempt + 1)


def html_url(api_url: str | None, repo_html: str | None = None) -> str | None:
    """Convert an API URL (notification subject) to the matching github.com page."""
    if not api_url:
        return repo_html
    u = api_url.replace("https://api.github.com/repos/", "https://github.com/")
    if "/releases/" in u:
        return u.split("/releases/")[0] + "/releases"
    u = re.sub(r"/pulls/(\d+)", r"/pull/\1", u)
    u = u.replace("/commits/", "/commit/")
    return u


def _text_or_none(data: bytes) -> str | None:
    """Decoded text for a UTF-8 text file, None for binary/empty data (those go through the blob API)."""
    if not data:
        return None
    try:
        txt = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in txt else txt


class GitHub:
    def __init__(self, token: str):
        self.token = token

    def _headers(self, extra=None):
        h = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tg-github-manager-bot",
        }
        if extra:
            h.update(extra)
        return h

    async def _req(self, method, path, *, json=None, params=None, headers=None, full=False, tries=3):
        """Returns data, or (data, response_headers) when full=True."""
        timeout = aiohttp.ClientTimeout(total=180)
        for attempt in range(tries):
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.request(
                    method, API + path, headers=self._headers(headers), json=json, params=params
                ) as r:
                    hdr = r.headers
                    if r.status in (204, 205, 304):
                        return (None, hdr) if full else None
                    try:
                        data = await r.json(content_type=None)
                    except Exception:
                        data = {"message": await r.text()}
                    if r.status >= 400:
                        if _is_limit(r.status, data, hdr):
                            wait = _wait_time(hdr, attempt)
                            if wait > MAX_WAIT or attempt == tries - 1:
                                raise GitHubError(429, f"GitHub rate limit. Try again in ~{int(wait)} sec.")
                            await asyncio.sleep(wait)
                            continue
                        msg = data.get("message") if isinstance(data, dict) else str(data)
                        raise GitHubError(r.status, msg or "error")
                    return (data, hdr) if full else data

    async def exists(self, path) -> bool:
        """204 -> True, 404 -> False (used for 'is starred / is following' checks)."""
        try:
            await self._req("GET", path)
            return True
        except GitHubError as ex:
            if ex.status == 404:
                return False
            raise

    # ---------- account / profile ----------
    async def me(self):
        return await self._req("GET", "/user")

    async def me_scopes(self):
        data, hdr = await self._req("GET", "/user", full=True)
        return data, hdr.get("X-OAuth-Scopes", ""), hdr.get("X-RateLimit-Remaining", "?"), hdr.get("X-RateLimit-Limit", "?")

    async def rate_limit(self):
        return await self._req("GET", "/rate_limit")

    async def update_me(self, **fields):
        return await self._req("PATCH", "/user", json=fields)

    async def user(self, login):
        return await self._req("GET", f"/users/{quote(login)}")

    async def user_repos(self, login, per_page=100):
        return await self._req("GET", f"/users/{quote(login)}/repos", params={"per_page": per_page, "sort": "updated"})

    async def followers(self, page=1, per_page=100):
        return await self._req("GET", "/user/followers", params={"per_page": per_page, "page": page})

    async def following(self, page=1, per_page=100):
        return await self._req("GET", "/user/following", params={"per_page": per_page, "page": page})

    async def is_following(self, login):
        return await self.exists(f"/user/following/{quote(login)}")

    async def follow(self, login):
        await self._req("PUT", f"/user/following/{quote(login)}")

    async def unfollow(self, login):
        await self._req("DELETE", f"/user/following/{quote(login)}")

    async def orgs(self):
        return await self._req("GET", "/user/orgs", params={"per_page": 100})

    async def org_repos(self, org):
        return await self._req("GET", f"/orgs/{quote(org)}/repos", params={"per_page": 100, "sort": "updated"})

    # ---------- search ----------
    async def search_repos(self, q):
        d = await self._req("GET", "/search/repositories", params={"q": q, "per_page": 30})
        return d.get("items", [])

    async def search_users(self, q):
        d = await self._req("GET", "/search/users", params={"q": q, "per_page": 30})
        return d.get("items", [])

    # ---------- stars ----------
    async def starred(self):
        return await self._req("GET", "/user/starred", params={"per_page": 100, "sort": "created"})

    async def is_starred(self, full):
        return await self.exists(f"/user/starred/{full}")

    async def star(self, full):
        await self._req("PUT", f"/user/starred/{full}")

    async def unstar(self, full):
        await self._req("DELETE", f"/user/starred/{full}")

    async def stargazers_page(self, full, page):
        return await self._req(
            "GET", f"/repos/{full}/stargazers", params={"per_page": 100, "page": page}, headers={"Accept": STAR_ACCEPT}
        )

    # ---------- repos ----------
    async def list_repos(self, per_page=100):
        return await self._req(
            "GET",
            "/user/repos",
            params={"per_page": per_page, "sort": "updated", "affiliation": "owner,collaborator,organization_member"},
        )

    async def owned_repos(self, page=1):
        return await self._req(
            "GET", "/user/repos", params={"per_page": 100, "page": page, "affiliation": "owner", "sort": "pushed"}
        )

    async def get_repo(self, full):
        return await self._req("GET", f"/repos/{full}")

    async def create_repo(self, name, description="", private=True):
        return await self._req(
            "POST", "/user/repos",
            json={"name": name, "description": description, "private": private, "auto_init": True},
        )

    async def update_repo(self, full, **fields):
        return await self._req("PATCH", f"/repos/{full}", json=fields)

    async def delete_repo(self, full):
        await self._req("DELETE", f"/repos/{full}")

    async def fork(self, full):
        return await self._req("POST", f"/repos/{full}/forks", json={})

    async def forks(self, full, n=10):
        return await self._req("GET", f"/repos/{full}/forks", params={"sort": "newest", "per_page": n})

    async def topics(self, full):
        d = await self._req("GET", f"/repos/{full}/topics")
        return d.get("names", [])

    async def set_topics(self, full, names):
        await self._req("PUT", f"/repos/{full}/topics", json={"names": names})

    async def readme(self, full, ref=None):
        d = await self._req("GET", f"/repos/{full}/readme", params={"ref": ref} if ref else None)
        return base64.b64decode(d.get("content", "")).decode("utf-8", "replace")

    async def zipball(self, full, branch) -> bytes:
        timeout = aiohttp.ClientTimeout(total=300)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"{API}/repos/{full}/zipball/{quote(branch)}", headers=self._headers()) as r:
                if r.status >= 400:
                    raise GitHubError(r.status, await r.text())
                return await r.read()

    # ---------- collaborators ----------
    async def collaborators(self, full):
        return await self._req("GET", f"/repos/{full}/collaborators", params={"per_page": 100})

    async def add_collaborator(self, full, login, permission="push"):
        return await self._req("PUT", f"/repos/{full}/collaborators/{quote(login)}", json={"permission": permission})

    async def remove_collaborator(self, full, login):
        await self._req("DELETE", f"/repos/{full}/collaborators/{quote(login)}")

    # ---------- branches / commits ----------
    async def branches(self, full):
        return await self._req("GET", f"/repos/{full}/branches", params={"per_page": 100})

    async def create_branch(self, full, name, from_branch):
        b = await self._req("GET", f"/repos/{full}/branches/{quote(from_branch)}")
        return await self._req(
            "POST", f"/repos/{full}/git/refs", json={"ref": f"refs/heads/{name}", "sha": b["commit"]["sha"]}
        )

    async def delete_branch(self, full, name):
        await self._req("DELETE", f"/repos/{full}/git/refs/heads/{quote(name)}")

    async def commits(self, full, branch, n=10):
        return await self._req("GET", f"/repos/{full}/commits", params={"sha": branch, "per_page": n})

    # ---------- releases ----------
    async def releases(self, full):
        return await self._req("GET", f"/repos/{full}/releases", params={"per_page": 50})

    async def create_release(self, full, tag, name, body, target, prerelease=False):
        return await self._req(
            "POST", f"/repos/{full}/releases",
            json={"tag_name": tag, "name": name, "body": body, "target_commitish": target, "prerelease": prerelease},
        )

    async def delete_release(self, full, rid):
        await self._req("DELETE", f"/repos/{full}/releases/{rid}")

    # ---------- issues ----------
    async def issues(self, full, state="open"):
        d = await self._req("GET", f"/repos/{full}/issues", params={"state": state, "per_page": 100})
        return [i for i in d if "pull_request" not in i]

    async def issue(self, full, n):
        return await self._req("GET", f"/repos/{full}/issues/{n}")

    async def create_issue(self, full, title, body="", **extra):
        """extra: labels=[...], assignees=[...] (empty values are dropped)."""
        payload = {"title": title, "body": body, **{k: v for k, v in extra.items() if v}}
        return await self._req("POST", f"/repos/{full}/issues", json=payload)

    async def update_issue(self, full, n, **fields):
        return await self._req("PATCH", f"/repos/{full}/issues/{n}", json=fields)

    async def issue_comments(self, full, n):
        return await self._req("GET", f"/repos/{full}/issues/{n}/comments", params={"per_page": 100})

    async def comment(self, full, n, body):
        return await self._req("POST", f"/repos/{full}/issues/{n}/comments", json={"body": body})

    # ---------- pull requests ----------
    async def pulls(self, full, state="open"):
        return await self._req("GET", f"/repos/{full}/pulls", params={"state": state, "per_page": 100})

    async def pull(self, full, n):
        return await self._req("GET", f"/repos/{full}/pulls/{n}")

    async def create_pull(self, full, title, head, base, body=""):
        return await self._req(
            "POST", f"/repos/{full}/pulls", json={"title": title, "head": head, "base": base, "body": body}
        )

    async def pull_files(self, full, n, per_page=100):
        return await self._req("GET", f"/repos/{full}/pulls/{n}/files", params={"per_page": per_page})

    async def merge_pull(self, full, n, method="merge"):
        return await self._req("PUT", f"/repos/{full}/pulls/{n}/merge", json={"merge_method": method})

    async def update_pull(self, full, n, **fields):
        return await self._req("PATCH", f"/repos/{full}/pulls/{n}", json=fields)

    async def review_pull(self, full, n, event="APPROVE", body=""):
        return await self._req("POST", f"/repos/{full}/pulls/{n}/reviews", json={"event": event, "body": body})

    # ---------- actions ----------
    async def workflows(self, full):
        d = await self._req("GET", f"/repos/{full}/actions/workflows", params={"per_page": 100})
        return d.get("workflows", [])

    async def runs(self, full, per_page=30):
        d = await self._req("GET", f"/repos/{full}/actions/runs", params={"per_page": per_page})
        return d.get("workflow_runs", [])

    async def run(self, full, rid):
        return await self._req("GET", f"/repos/{full}/actions/runs/{rid}")

    async def rerun(self, full, rid, failed_only=False):
        suffix = "rerun-failed-jobs" if failed_only else "rerun"
        await self._req("POST", f"/repos/{full}/actions/runs/{rid}/{suffix}")

    async def cancel_run(self, full, rid):
        await self._req("POST", f"/repos/{full}/actions/runs/{rid}/cancel")

    async def delete_run(self, full, rid):
        await self._req("DELETE", f"/repos/{full}/actions/runs/{rid}")

    async def dispatch(self, full, wid, ref):
        await self._req("POST", f"/repos/{full}/actions/workflows/{wid}/dispatches", json={"ref": ref})

    async def set_workflow(self, full, wid, enable: bool):
        await self._req("PUT", f"/repos/{full}/actions/workflows/{wid}/{'enable' if enable else 'disable'}")

    # ---------- gists ----------
    async def gists(self):
        return await self._req("GET", "/gists", params={"per_page": 100})

    async def gist(self, gid):
        return await self._req("GET", f"/gists/{gid}")

    async def create_gist(self, filename, content, description="", public=False):
        return await self._req(
            "POST", "/gists",
            json={"description": description, "public": public, "files": {filename: {"content": content}}},
        )

    async def delete_gist(self, gid):
        await self._req("DELETE", f"/gists/{gid}")

    # ---------- inbox notifications ----------
    async def notifications(self, since=None, per_page=50):
        params = {"all": "false", "per_page": per_page}
        if since:
            params["since"] = since
        return await self._req("GET", "/notifications", params=params)

    async def mark_thread_read(self, tid):
        await self._req("PATCH", f"/notifications/threads/{tid}")

    async def mark_all_read(self):
        await self._req("PUT", "/notifications", json={})

    # ---------- copilot (organization level) ----------
    async def copilot_billing(self, org):
        return await self._req("GET", f"/orgs/{quote(org)}/copilot/billing")

    async def copilot_seats(self, org):
        d = await self._req("GET", f"/orgs/{quote(org)}/copilot/billing/seats", params={"per_page": 100})
        return d.get("seats", [])

    async def copilot_add(self, org, usernames):
        return await self._req(
            "POST", f"/orgs/{quote(org)}/copilot/billing/selected_users", json={"selected_usernames": usernames}
        )

    async def copilot_remove(self, org, usernames):
        return await self._req(
            "DELETE", f"/orgs/{quote(org)}/copilot/billing/selected_users", json={"selected_usernames": usernames}
        )

    # ---------- files ----------
    async def contents(self, full, path, ref):
        p = f"/repos/{full}/contents/{quote(path)}" if path else f"/repos/{full}/contents"
        return await self._req("GET", p, params={"ref": ref})

    async def get_file(self, full, path, ref):
        d = await self.contents(full, path, ref)
        if isinstance(d, list):
            raise GitHubError(400, "path is a directory")
        if d.get("content"):
            data = base64.b64decode(d["content"])
        else:
            blob = await self._req("GET", f"/repos/{full}/git/blobs/{d['sha']}")
            data = base64.b64decode(blob["content"])
        return d["sha"], data

    async def put_file(self, full, path, content: bytes, message, branch, sha=None):
        body = {"message": message, "content": base64.b64encode(content).decode(), "branch": branch}
        if sha:
            body["sha"] = sha
        return await self._req("PUT", f"/repos/{full}/contents/{quote(path)}", json=body)

    async def delete_file(self, full, path, sha, message, branch):
        return await self._req(
            "DELETE", f"/repos/{full}/contents/{quote(path)}",
            json={"message": message, "sha": sha, "branch": branch},
        )

    async def commit_files(self, full, branch, files: dict, message, replace=False):
        """Commit many files in ONE commit via the Git Data API (few requests).

        Text files go inline in the tree request (no per-file API call), so a big
        ZIP does not trigger GitHub's secondary rate limit. Only binary/empty files
        need a blob request, sent one by one with pacing.
        replace=False -> add/overwrite, keep everything else
        replace=True  -> repo content becomes exactly `files`
        """
        ref = await self._req("GET", f"/repos/{full}/git/ref/heads/{quote(branch)}")
        head = ref["object"]["sha"]
        commit = await self._req("GET", f"/repos/{full}/git/commits/{head}")
        base_tree = commit["tree"]["sha"]

        entries, sizes = [], []
        for path, data in files.items():
            txt = _text_or_none(data)
            if txt is not None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "content": txt})
                sizes.append(len(data))
            else:
                b = await self._req(
                    "POST", f"/repos/{full}/git/blobs",
                    json={"content": base64.b64encode(data).decode(), "encoding": "base64"},
                )
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": b["sha"]})
                sizes.append(100)
                await asyncio.sleep(0.8)  # stay under ~80 content-creating requests/min

        chunks, cur, cur_size = [], [], 0
        for en, sz in zip(entries, sizes):
            if cur and (cur_size + sz > 3_000_000 or len(cur) >= 300):
                chunks.append(cur)
                cur, cur_size = [], 0
            cur.append(en)
            cur_size += sz
        if cur:
            chunks.append(cur)

        tree_sha = None if replace else base_tree
        for ch in chunks:
            body = {"tree": ch}
            if tree_sha:
                body["base_tree"] = tree_sha
            tree_sha = (await self._req("POST", f"/repos/{full}/git/trees", json=body))["sha"]
            await asyncio.sleep(0.3)

        new = await self._req(
            "POST", f"/repos/{full}/git/commits", json={"message": message, "tree": tree_sha, "parents": [head]}
        )
        await self._req("PATCH", f"/repos/{full}/git/refs/heads/{quote(branch)}", json={"sha": new["sha"]})
        return new

    async def tree(self, full, ref):
        """Whole file tree of a branch in one request: {"tree": [{path, type, size}], "truncated": bool}."""
        return await self._req("GET", f"/repos/{full}/git/trees/{quote(ref, safe='')}", params={"recursive": "1"})

    async def commit_changes(self, full, branch, writes: dict, deletes: list, message):
        """ONE atomic commit that writes/overwrites `writes` {path: bytes} and removes `deletes` [path].

        Used for moving/renaming files and for organising a repository: either every change
        lands or none does, and history shows a single commit.
        """
        ref = await self._req("GET", f"/repos/{full}/git/ref/heads/{quote(branch)}")
        head = ref["object"]["sha"]
        commit = await self._req("GET", f"/repos/{full}/git/commits/{head}")

        entries = []
        for path, data in writes.items():
            txt = _text_or_none(data)
            if txt is not None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "content": txt})
            else:
                b = await self._req(
                    "POST", f"/repos/{full}/git/blobs",
                    json={"content": base64.b64encode(data).decode(), "encoding": "base64"},
                )
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": b["sha"]})
                await asyncio.sleep(0.8)
        for path in deletes:
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})  # null sha = delete

        tree = await self._req(
            "POST", f"/repos/{full}/git/trees", json={"base_tree": commit["tree"]["sha"], "tree": entries}
        )
        new = await self._req(
            "POST", f"/repos/{full}/git/commits", json={"message": message, "tree": tree["sha"], "parents": [head]}
        )
        await self._req("PATCH", f"/repos/{full}/git/refs/heads/{quote(branch)}", json={"sha": new["sha"]})
        return new
