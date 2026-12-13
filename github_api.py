"""Thin async GitHub REST client."""
import asyncio
import base64
from urllib.parse import quote

import aiohttp

API = "https://api.github.com"


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class GitHub:
    def __init__(self, token: str):
        self.token = token

    def _headers(self, accept="application/vnd.github+json"):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tg-github-manager-bot",
        }

    async def _req(self, method, path, *, json=None, params=None):
        timeout = aiohttp.ClientTimeout(total=180)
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
            json={
                "name": name,
                "description": description,
                "private": private,
                "auto_init": True,  # creates default branch so we can commit on top
            },
        )

    async def update_repo(self, full, **fields):
        return await self._req("PATCH", f"/repos/{full}", json=fields)

    async def delete_repo(self, full):
        await self._req("DELETE", f"/repos/{full}")

    async def branches(self, full):
        return await self._req("GET", f"/repos/{full}/branches", params={"per_page": 30})

    async def commits(self, full, branch, n=8):
        return await self._req(
            "GET", f"/repos/{full}/commits", params={"sha": branch, "per_page": n}
        )

    async def zipball(self, full, branch) -> bytes:
        timeout = aiohttp.ClientTimeout(total=300)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(
                f"{API}/repos/{full}/zipball/{quote(branch)}", headers=self._headers()
            ) as r:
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
        body = {
            "message": message,
            "content": base64.b64encode(content).decode(),
            "branch": branch,
        }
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
        """Commit many files in ONE commit via the Git Data API.

        replace=False -> add/overwrite files, keep everything else
        replace=True  -> repo content becomes exactly `files`
        """
        ref = await self._req("GET", f"/repos/{full}/git/ref/heads/{quote(branch)}")
        head = ref["object"]["sha"]
        commit = await self._req("GET", f"/repos/{full}/git/commits/{head}")
        base_tree = commit["tree"]["sha"]

        sem = asyncio.Semaphore(8)

        async def blob(path, data):
            async with sem:
                b = await self._req(
                    "POST",
                    f"/repos/{full}/git/blobs",
                    json={"content": base64.b64encode(data).decode(), "encoding": "base64"},
                )
                return {"path": path, "mode": "100644", "type": "blob", "sha": b["sha"]}

        entries = await asyncio.gather(*(blob(p, d) for p, d in files.items()))
        tree_body = {"tree": list(entries)}
        if not replace:
            tree_body["base_tree"] = base_tree
        tree = await self._req("POST", f"/repos/{full}/git/trees", json=tree_body)
        new = await self._req(
            "POST",
            f"/repos/{full}/git/commits",
            json={"message": message, "tree": tree["sha"], "parents": [head]},
        )
        await self._req(
            "PATCH",
            f"/repos/{full}/git/refs/heads/{quote(branch)}",
            json={"sha": new["sha"]},
        )
        return new
