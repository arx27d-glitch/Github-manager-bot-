"""Thin async GitHub REST client (rate-limit aware)."""
import asyncio
import base64
import time
from urllib.parse import quote

import aiohttp

API = "https://api.github.com"
MAX_WAIT = 90  # seconds we are willing to sleep inside one call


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
    return 60 * (attempt + 1)  # secondary limit without header: wait at least a minute


class GitHub:
    def __init__(self, token: str):
        self.token = token

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tg-github-manager-bot",
        }

    async def _req(self, method, path, *, json=None, params=None, tries=3):
        timeout = aiohttp.ClientTimeout(total=180)
        for attempt in range(tries):
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.request(
                    method, API + path, headers=self._headers(), json=json, params=params
                ) as r:
                    if r.status == 204:
                        return None
                    try:
                        data = await r.json(content_type=None)
                    except Exception:
                        data = {"message": await r.text()}
                    if r.status >= 400:
                        if _is_limit(r.status, data, r.headers):
                            wait = _wait_time(r.headers, attempt)
                            if wait > MAX_WAIT or attempt == tries - 1:
                                raise GitHubError(
                                    429, f"GitHub rate limit. ~{int(wait)} sec baad dobara try karo."
                                )
                            await asyncio.sleep(wait)
                            continue
                        msg = data.get("message") if isinstance(data, dict) else str(data)
                        raise GitHubError(r.status, msg or "error")
                    return data

    # ---------- account / repos ----------
    async def me(self):
        return await self._req("GET", "/user")

    async def list_repos(self, page=1, per_page=8):
        return await self._req(
            "GET",
            "/user/repos",
            params={
                "per_page": per_page,
                "page": page,
                "sort": "updated",
                "affiliation": "owner,collaborator,organization_member",
            },
        )

    async def get_repo(self, full):
        return await self._req("GET", f"/repos/{full}")

    async def create_repo(self, name, description="", private=True):
        return await self._req(
            "POST",
            "/user/repos",
            json={"name": name, "description": description, "private": private, "auto_init": True},
        )

    async def update_repo(self, full, **fields):
        return await self._req("PATCH", f"/repos/{full}", json=fields)

    async def delete_repo(self, full):
        await self._req("DELETE", f"/repos/{full}")

    async def branches(self, full):
        return await self._req("GET", f"/repos/{full}/branches", params={"per_page": 30})

    async def commits(self, full, branch, n=8):
        return await self._req("GET", f"/repos/{full}/commits", params={"sha": branch, "per_page": n})

    async def zipball(self, full, branch) -> bytes:
        timeout = aiohttp.ClientTimeout(total=300)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"{API}/repos/{full}/zipball/{quote(branch)}", headers=self._headers()) as r:
                if r.status >= 400:
                    raise GitHubError(r.status, await r.text())
                return await r.read()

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
            "DELETE",
            f"/repos/{full}/contents/{quote(path)}",
            json={"message": message, "sha": sha, "branch": branch},
        )

    async def commit_files(self, full, branch, files: dict, message, replace=False):
        """Commit many files in ONE commit via the Git Data API (few requests).

        Text files go inline in the tree request (no per-file API call), so a
        big ZIP no longer triggers GitHub's secondary rate limit. Only binary /
        empty files need a blob request, sent one by one with pacing.
        replace=False -> add/overwrite, keep everything else
        replace=True  -> repo content becomes exactly `files`
        """
        ref = await self._req("GET", f"/repos/{full}/git/ref/heads/{quote(branch)}")
        head = ref["object"]["sha"]
        commit = await self._req("GET", f"/repos/{full}/git/commits/{head}")
        base_tree = commit["tree"]["sha"]

        entries, sizes = [], []
        for path, data in files.items():
            txt = None
            if data:
                try:
                    txt = data.decode("utf-8")
                    if "\x00" in txt:
                        txt = None
                except UnicodeDecodeError:
                    txt = None
            if txt is not None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "content": txt})
                sizes.append(len(data))
            else:
                b = await self._req(
                    "POST",
                    f"/repos/{full}/git/blobs",
                    json={"content": base64.b64encode(data).decode(), "encoding": "base64"},
                )
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": b["sha"]})
                sizes.append(100)
                await asyncio.sleep(0.8)  # stay under ~80 content-creating requests/min

        # chunk tree requests (size/count) and chain them through base_tree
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
            "POST",
            f"/repos/{full}/git/commits",
            json={"message": message, "tree": tree_sha, "parents": [head]},
        )
        await self._req(
            "PATCH", f"/repos/{full}/git/refs/heads/{quote(branch)}", json={"sha": new["sha"]}
        )
        return new
