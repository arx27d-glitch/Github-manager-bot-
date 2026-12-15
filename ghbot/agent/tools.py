"""Every GitHub action the AI agent may call.

Each tool has a safety level:
  READ    only reads data, always runs
  WRITE   changes something, runs directly (needs a tap when the run read untrusted content)
  DANGER  deletes / merges / shares access: the user must confirm with a button first

`untrusted=True` marks tools that return text written by other people (issues, files, PRs...).
After such a tool ran, the runner asks for confirmation before any WRITE tool, so text hidden in
a README or issue cannot make the AI change your account on its own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from ghbot.agent.safety import has_secret, is_secret_path

READ, WRITE, DANGER = "read", "write", "danger"

MAX_TEXT = 12000       # characters of file/README text returned to the model
MAX_FILE_WRITE = 200_000
MAX_BATCH = 50         # files per write_files / move_files / delete_files call
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")


class ToolError(Exception):
    """A problem the AI should hear about (bad argument, not allowed...)."""


@dataclass
class ToolCtx:
    gh: Any                          # ghbot.github_api.GitHub (or a fake in tests)
    login: str                       # GitHub login of the account being operated
    can_delete: bool = True          # co-admins may not delete repositories
    default_repo: str | None = None  # repo currently open in the bot menu
    cache: dict = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    props: dict
    required: tuple
    level: str
    fn: Callable[[ToolCtx, dict], Awaitable[Any]]
    untrusted: bool = False
    confirm_if: Callable[[dict], bool] | None = None
    guard: Callable[[ToolCtx], str | None] | None = None

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.props, "required": list(self.required)}}}

    def always_confirm(self, args: dict) -> bool:
        return self.level == DANGER or bool(self.confirm_if and self.confirm_if(args))


TOOLS: dict[str, Tool] = {}


def tool(name, description, props=None, required=(), level=READ, untrusted=False, confirm_if=None, guard=None):
    def deco(fn):
        TOOLS[name] = Tool(name, description, props or {}, tuple(required), level, fn, untrusted, confirm_if, guard)
        return fn

    return deco


def schemas() -> list[dict]:
    return [t.schema() for t in TOOLS.values()]


def describe(name: str, args: dict) -> str:
    """One-line human readable form of a call, for confirmation prompts and the action log."""
    parts = []
    for k, v in args.items():
        if isinstance(v, (list, dict)):
            v = f"{len(v)} item(s)"
        s = str(v).replace("\n", " ")
        parts.append(f"{k}={s[:80] + '…' if len(s) > 80 else s}")
    return f"{name}({', '.join(parts)})"


# ------------------------------------------------------------------ schema helpers
def S(d, **kw):
    return {"type": "string", "description": d, **kw}


def I(d):
    return {"type": "integer", "description": d}


def Bo(d):
    return {"type": "boolean", "description": d}


def A(d, item):
    return {"type": "array", "description": d, "items": item}


REPO = S("Repository as 'owner/name', or just 'name' for one of the user's own repos. Omit to use the repo open in the bot.")
BRANCH = S("Branch name. Omit for the repo's default branch.")
NUM = I("Issue or pull request number")
LIMIT = I("Max items to return (default 20, max 50)")


# ------------------------------------------------------------------ argument helpers
def _repo(c: ToolCtx, a: dict, key: str = "repo") -> str:
    raw = str(a.get(key) or c.default_repo or "").strip()
    if not raw:
        raise ToolError("repo is required (use 'owner/name')")
    raw = re.sub(r"^https?://(www\.)?github\.com/", "", raw).removesuffix(".git").strip("/")
    raw = "/".join(raw.split("/")[:2])
    if "/" not in raw:
        raw = f"{c.login}/{raw}"
    if not REPO_RE.match(raw):
        raise ToolError(f"invalid repository name: {raw}")
    return raw


def _name(v, what="name") -> str:
    v = str(v or "").strip()
    if not NAME_RE.match(v):
        raise ToolError(f"invalid {what}: use only letters, numbers, . _ - (no spaces)")
    return v


def _login(v) -> str:
    v = str(v or "").strip().lstrip("@")
    if not LOGIN_RE.match(v):
        raise ToolError(f"invalid GitHub username: {v!r}")
    return v


def _path(v, allow_empty=False) -> str:
    p = str(v or "").strip().strip("/")
    if not p:
        if allow_empty:
            return ""
        raise ToolError("path is required")
    if ".." in p.split("/") or "//" in p or "\\" in p or "\x00" in p or len(p) > 400:
        raise ToolError(f"invalid path: {p}")
    return p


def _lim(a: dict, default=20, mx=50) -> int:
    try:
        return max(1, min(int(a.get("limit") or default), mx))
    except (TypeError, ValueError):
        return default


def _cut(s, n=200) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _int(v, what="number") -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ToolError(f"{what} must be a number")


async def _branch(c: ToolCtx, repo: str, a: dict) -> str:
    b = str(a.get("branch") or "").strip()
    if b:
        return b
    if repo not in c.cache:
        c.cache[repo] = (await c.gh.get_repo(repo))["default_branch"]
    return c.cache[repo]


def _repo_row(r: dict) -> dict:
    return {"name": r["full_name"], "private": r["private"], "description": _cut(r.get("description"), 100),
            "language": r.get("language"), "stars": r.get("stargazers_count"), "forks": r.get("forks_count"),
            "archived": r.get("archived"), "updated": (r.get("pushed_at") or "")[:10]}


def _decode(data: bytes) -> str | None:
    try:
        txt = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in txt else txt


def _check_content(path: str, content: str) -> None:
    if len(content) > MAX_FILE_WRITE:
        raise ToolError(f"{path}: file is too large for this tool (max {MAX_FILE_WRITE} chars)")
    if is_secret_path(path):
        raise ToolError(f"{path}: refusing to write a file that normally holds secrets")
    if has_secret(content):
        raise ToolError(f"{path}: content looks like it contains a token/password, refusing to commit it")


def _items(a: dict, key: str) -> list:
    v = a.get(key)
    if not isinstance(v, list) or not v:
        raise ToolError(f"{key} must be a non-empty list")
    if len(v) > MAX_BATCH:
        raise ToolError(f"too many entries in {key} (max {MAX_BATCH} per call, split it up)")
    return v


# ================================================================== account
@tool("whoami", "Show the connected GitHub account (login, name, bio, counts).")
async def whoami(c, a):
    u = await c.gh.me()
    return {"login": u["login"], "name": u.get("name"), "bio": u.get("bio"), "public_repos": u.get("public_repos"),
            "private_repos": u.get("total_private_repos"), "followers": u.get("followers"),
            "following": u.get("following"), "url": u.get("html_url")}


@tool("get_user", "Public profile of any GitHub user.", {"login": S("GitHub username")}, ["login"], untrusted=True)
async def get_user(c, a):
    u = await c.gh.user(_login(a.get("login")))
    return {k: u.get(k) for k in ("login", "name", "bio", "company", "location", "blog", "public_repos",
                                  "followers", "following", "created_at", "html_url")}


@tool("search_users", "Search GitHub users.", {"query": S("Search text")}, ["query"], untrusted=True)
async def search_users(c, a):
    items = await c.gh.search_users(str(a["query"])[:200])
    return [{"login": u["login"], "url": u["html_url"]} for u in items[:15]]


@tool("update_profile", "Edit the user's own GitHub profile. Only pass the fields to change.",
      {"name": S("Display name"), "bio": S("Bio"), "company": S("Company"), "location": S("Location"),
       "blog": S("Website URL")}, level=WRITE)
async def update_profile(c, a):
    fields = {k: str(a[k]) for k in ("name", "bio", "company", "location", "blog") if k in a}
    if not fields:
        raise ToolError("nothing to change")
    await c.gh.update_me(**fields)
    return {"ok": True, "updated": list(fields)}


@tool("follow_user", "Follow a GitHub user.", {"login": S("GitHub username")}, ["login"], WRITE)
async def follow_user(c, a):
    await c.gh.follow(_login(a.get("login")))
    return {"ok": True}


@tool("unfollow_user", "Unfollow a GitHub user.", {"login": S("GitHub username")}, ["login"], WRITE)
async def unfollow_user(c, a):
    await c.gh.unfollow(_login(a.get("login")))
    return {"ok": True}


@tool("list_orgs", "Organizations the user belongs to.")
async def list_orgs(c, a):
    return [{"login": o["login"], "description": _cut(o.get("description"), 100)} for o in await c.gh.orgs()]


# ================================================================== repositories
@tool("list_repos", "List the user's repositories (own, collaborator and organization repos), newest activity first.",
      {"query": S("Only repos whose name or description contains this text"), "limit": LIMIT})
async def list_repos(c, a):
    q = str(a.get("query") or "").lower()
    rows = [r for r in await c.gh.list_repos()
            if not q or q in r["full_name"].lower() or q in (r.get("description") or "").lower()]
    return {"total": len(rows), "repos": [_repo_row(r) for r in rows[: _lim(a)]]}


@tool("search_repos", "Search public GitHub repositories (GitHub search syntax allowed).",
      {"query": S("Search text, e.g. 'telegram bot language:python'")}, ["query"], untrusted=True)
async def search_repos(c, a):
    return [_repo_row(r) for r in (await c.gh.search_repos(str(a["query"])[:256]))[:15]]


@tool("get_repo", "Details of one repository (visibility, default branch, topics, size, open issues...).", {"repo": REPO})
async def get_repo(c, a):
    r = await c.gh.get_repo(_repo(c, a))
    return {**_repo_row(r), "default_branch": r["default_branch"], "topics": r.get("topics", []),
            "open_issues": r.get("open_issues_count"), "size_kb": r.get("size"), "homepage": r.get("homepage"),
            "license": (r.get("license") or {}).get("spdx_id"), "fork": r.get("fork"), "url": r["html_url"],
            "created": (r.get("created_at") or "")[:10]}


@tool("create_repo", "Create a new repository for the user (initialised with a README).",
      {"name": S("Repository name (letters, numbers, . _ -)"), "description": S("Short description"),
       "private": Bo("true = private (default), false = public")}, ["name"], WRITE)
async def create_repo(c, a):
    r = await c.gh.create_repo(_name(a.get("name"), "repository name"), str(a.get("description") or ""),
                               bool(a.get("private", True)))
    return {"ok": True, "repo": r["full_name"], "private": r["private"], "url": r["html_url"],
            "default_branch": r.get("default_branch")}


def _going_public(a: dict) -> bool:
    return a.get("private") is False


@tool("update_repo", "Change repository settings: rename, description, homepage, visibility, archive, default branch. "
                     "Only pass what should change.",
      {"repo": REPO, "new_name": S("New repository name"), "description": S("New description"),
       "homepage": S("Website URL"), "private": Bo("true = make private, false = make PUBLIC"),
       "archived": Bo("true = archive (read-only), false = unarchive"), "default_branch": S("New default branch")},
      level=WRITE, confirm_if=_going_public)
async def update_repo(c, a):
    repo = _repo(c, a)
    fields = {}
    if a.get("new_name"):
        fields["name"] = _name(a["new_name"], "repository name")
    for k in ("description", "homepage", "default_branch"):
        if k in a:
            fields[k] = str(a[k])
    for k in ("private", "archived"):
        if k in a:
            fields[k] = bool(a[k])
    if not fields:
        raise ToolError("nothing to change")
    r = await c.gh.update_repo(repo, **fields)
    c.cache.pop(repo, None)
    return {"ok": True, "repo": r["full_name"], "private": r["private"], "archived": r["archived"]}


@tool("delete_repo", "PERMANENTLY delete a repository. The user is asked to confirm.", {"repo": REPO}, level=DANGER,
      guard=lambda c: None if c.can_delete else "Co-admins are not allowed to delete repositories.")
async def delete_repo(c, a):
    repo = _repo(c, a)
    await c.gh.delete_repo(repo)
    return {"ok": True, "deleted": repo}


@tool("fork_repo", "Fork a repository into the user's account.", {"repo": REPO}, level=WRITE)
async def fork_repo(c, a):
    r = await c.gh.fork(_repo(c, a))
    return {"ok": True, "fork": r["full_name"], "url": r["html_url"]}


@tool("star_repo", "Star a repository.", {"repo": REPO}, level=WRITE)
async def star_repo(c, a):
    await c.gh.star(_repo(c, a))
    return {"ok": True}


@tool("unstar_repo", "Remove the star from a repository.", {"repo": REPO}, level=WRITE)
async def unstar_repo(c, a):
    await c.gh.unstar(_repo(c, a))
    return {"ok": True}


@tool("set_topics", "Replace the topics (tags) of a repository.",
      {"repo": REPO, "topics": A("Topic names, lowercase, e.g. ['python','telegram-bot']", {"type": "string"})},
      ["topics"], WRITE)
async def set_topics(c, a):
    names = []
    for t in _items(a, "topics"):
        t = str(t).strip().lower().replace(" ", "-")
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,49}$", t):
            raise ToolError(f"invalid topic: {t!r}")
        names.append(t)
    await c.gh.set_topics(_repo(c, a), names[:20])
    return {"ok": True, "topics": names[:20]}


@tool("get_readme", "Read a repository's README.", {"repo": REPO, "ref": BRANCH}, untrusted=True)
async def get_readme(c, a):
    txt = await c.gh.readme(_repo(c, a), a.get("ref") or None)
    return {"text": txt[:MAX_TEXT], "truncated": len(txt) > MAX_TEXT}


# ================================================================== files
@tool("repo_tree", "List ALL file paths of a branch in one call (best way to understand a repository's structure).",
      {"repo": REPO, "branch": BRANCH, "limit": I("Max paths (default 200, max 500)")}, untrusted=True)
async def repo_tree(c, a):
    repo = _repo(c, a)
    d = await c.gh.tree(repo, await _branch(c, repo, a))
    files = [{"path": t["path"], "size": t.get("size")} for t in d.get("tree", []) if t["type"] == "blob"]
    n = _lim(a, 200, 500)
    return {"total_files": len(files), "files": files[:n], "truncated": d.get("truncated", False) or len(files) > n}


@tool("list_files", "List the files and folders in one directory of a repository.",
      {"repo": REPO, "path": S("Directory path, empty for the root"), "branch": BRANCH}, untrusted=True)
async def list_files(c, a):
    repo = _repo(c, a)
    d = await c.gh.contents(repo, _path(a.get("path"), True), await _branch(c, repo, a))
    if not isinstance(d, list):
        raise ToolError("that path is a file, use read_file")
    return [{"name": x["name"], "type": x["type"], "size": x.get("size")} for x in d]


@tool("read_file", "Read a text file from a repository.", {"repo": REPO, "path": S("File path"), "branch": BRANCH},
      ["path"], untrusted=True)
async def read_file(c, a):
    repo, path = _repo(c, a), _path(a.get("path"))
    if is_secret_path(path):
        raise ToolError("this file normally holds secrets, it is not readable by the AI")
    _, data = await c.gh.get_file(repo, path, await _branch(c, repo, a))
    txt = _decode(data)
    if txt is None:
        return {"binary": True, "size": len(data)}
    return {"path": path, "text": txt[:MAX_TEXT], "truncated": len(txt) > MAX_TEXT, "size": len(data)}


@tool("write_file", "Create or overwrite ONE file with new content and commit it.",
      {"repo": REPO, "path": S("File path, e.g. src/app.py"), "content": S("Full new file content"),
       "message": S("Commit message"), "branch": BRANCH}, ["path", "content"], WRITE)
async def write_file(c, a):
    repo, path, content = _repo(c, a), _path(a.get("path")), str(a.get("content", ""))
    _check_content(path, content)
    branch = await _branch(c, repo, a)
    sha = None
    try:
        d = await c.gh.contents(repo, path, branch)
        sha = d.get("sha") if isinstance(d, dict) else None
    except Exception as ex:
        if getattr(ex, "status", None) != 404:
            raise
    r = await c.gh.put_file(repo, path, content.encode(), a.get("message") or f"Update {path}", branch, sha)
    return {"ok": True, "created": sha is None, "commit": (r.get("commit") or {}).get("html_url")}


@tool("write_files", "Create/overwrite SEVERAL files in ONE commit (e.g. project scaffolding, README + .gitignore).",
      {"repo": REPO, "files": A("Files to write", {"type": "object", "properties": {
          "path": S("File path"), "content": S("Full file content")}, "required": ["path", "content"]}),
       "message": S("Commit message"), "branch": BRANCH}, ["files"], WRITE)
async def write_files(c, a):
    repo = _repo(c, a)
    writes = {}
    for f in _items(a, "files"):
        path, content = _path(f.get("path")), str(f.get("content", ""))
        _check_content(path, content)
        writes[path] = content.encode()
    r = await c.gh.commit_changes(repo, await _branch(c, repo, a), writes, [], a.get("message") or "Add files")
    return {"ok": True, "files": len(writes), "commit": r.get("html_url")}


@tool("move_files", "Move/rename files in ONE commit. Use it to arrange or reorganise a repository.",
      {"repo": REPO, "moves": A("Moves", {"type": "object", "properties": {
          "from": S("Current path"), "to": S("New path")}, "required": ["from", "to"]}),
       "message": S("Commit message"), "branch": BRANCH}, ["moves"], WRITE)
async def move_files(c, a):
    repo = _repo(c, a)
    branch = await _branch(c, repo, a)
    writes, deletes = {}, []
    for m in _items(a, "moves"):
        src, dst = _path(m.get("from")), _path(m.get("to"))
        if src == dst:
            continue
        if is_secret_path(src) or is_secret_path(dst):
            raise ToolError(f"refusing to move secret-looking file: {src}")
        if dst in writes:
            raise ToolError(f"two files would be moved to {dst}")
        _, data = await c.gh.get_file(repo, src, branch)
        writes[dst] = data
        deletes.append(src)
    if not writes:
        raise ToolError("nothing to move")
    r = await c.gh.commit_changes(repo, branch, writes, deletes, a.get("message") or "Reorganise files")
    return {"ok": True, "moved": len(writes), "commit": r.get("html_url")}


@tool("delete_files", "Delete one or more files in ONE commit. The user is asked to confirm.",
      {"repo": REPO, "paths": A("File paths to delete", {"type": "string"}), "message": S("Commit message"),
       "branch": BRANCH}, ["paths"], DANGER)
async def delete_files(c, a):
    repo = _repo(c, a)
    paths = [_path(p) for p in _items(a, "paths")]
    r = await c.gh.commit_changes(repo, await _branch(c, repo, a), {}, paths, a.get("message") or "Delete files")
    return {"ok": True, "deleted": paths, "commit": r.get("html_url")}


# ================================================================== branches / commits / collaborators / releases
@tool("list_branches", "List branches of a repository.", {"repo": REPO})
async def list_branches(c, a):
    return [{"name": b["name"], "protected": b.get("protected")} for b in await c.gh.branches(_repo(c, a))]


@tool("create_branch", "Create a branch from another branch.",
      {"repo": REPO, "name": S("New branch name"), "from_branch": S("Source branch, default = default branch")},
      ["name"], WRITE)
async def create_branch(c, a):
    repo = _repo(c, a)
    src = str(a.get("from_branch") or "") or await _branch(c, repo, {})
    await c.gh.create_branch(repo, str(a["name"]).strip(), src)
    return {"ok": True, "branch": a["name"], "from": src}


@tool("delete_branch", "Delete a branch. The user is asked to confirm.", {"repo": REPO, "name": S("Branch name")},
      ["name"], DANGER)
async def delete_branch(c, a):
    await c.gh.delete_branch(_repo(c, a), str(a["name"]).strip())
    return {"ok": True}


@tool("list_commits", "Recent commits of a branch.", {"repo": REPO, "branch": BRANCH, "limit": LIMIT}, untrusted=True)
async def list_commits(c, a):
    repo = _repo(c, a)
    rows = await c.gh.commits(repo, await _branch(c, repo, a), _lim(a, 10))
    return [{"sha": x["sha"][:7], "message": _cut((x["commit"]["message"] or "").split("\n")[0], 120),
             "author": x["commit"]["author"]["name"], "date": (x["commit"]["author"]["date"] or "")[:10]} for x in rows]


@tool("list_collaborators", "List collaborators of a repository.", {"repo": REPO})
async def list_collaborators(c, a):
    return [{"login": u["login"], "admin": (u.get("permissions") or {}).get("admin")}
            for u in await c.gh.collaborators(_repo(c, a))]


@tool("add_collaborator", "Invite a user as collaborator (gives access to the repo). The user is asked to confirm.",
      {"repo": REPO, "login": S("GitHub username"),
       "permission": S("Access level", enum=["pull", "triage", "push", "maintain", "admin"])}, ["login"], DANGER)
async def add_collaborator(c, a):
    await c.gh.add_collaborator(_repo(c, a), _login(a.get("login")), a.get("permission") or "push")
    return {"ok": True, "note": "invitation sent"}


@tool("remove_collaborator", "Remove a collaborator. The user is asked to confirm.",
      {"repo": REPO, "login": S("GitHub username")}, ["login"], DANGER)
async def remove_collaborator(c, a):
    await c.gh.remove_collaborator(_repo(c, a), _login(a.get("login")))
    return {"ok": True}


@tool("list_releases", "List releases of a repository.", {"repo": REPO}, untrusted=True)
async def list_releases(c, a):
    return [{"id": r["id"], "tag": r["tag_name"], "name": r.get("name"), "prerelease": r["prerelease"],
             "date": (r.get("published_at") or "")[:10]} for r in (await c.gh.releases(_repo(c, a)))[:20]]


@tool("create_release", "Create a release (and its tag).",
      {"repo": REPO, "tag": S("Tag, e.g. v1.0.0"), "name": S("Release title"), "body": S("Release notes"),
       "target": S("Branch or commit to tag, default = default branch"), "prerelease": Bo("Mark as pre-release")},
      ["tag"], WRITE)
async def create_release(c, a):
    repo = _repo(c, a)
    tag = str(a["tag"]).strip()
    r = await c.gh.create_release(repo, tag, a.get("name") or tag, str(a.get("body") or ""),
                                  a.get("target") or await _branch(c, repo, {}), bool(a.get("prerelease")))
    return {"ok": True, "url": r["html_url"]}


@tool("delete_release", "Delete a release by id. The user is asked to confirm.",
      {"repo": REPO, "release_id": I("Release id from list_releases")}, ["release_id"], DANGER)
async def delete_release(c, a):
    await c.gh.delete_release(_repo(c, a), _int(a.get("release_id"), "release_id"))
    return {"ok": True}


# ================================================================== issues
@tool("list_issues", "List issues (pull requests excluded).",
      {"repo": REPO, "state": S("open, closed or all", enum=["open", "closed", "all"]), "limit": LIMIT}, untrusted=True)
async def list_issues(c, a):
    rows = await c.gh.issues(_repo(c, a), a.get("state") or "open")
    return {"total": len(rows), "issues": [
        {"number": i["number"], "title": _cut(i["title"], 120), "state": i["state"], "by": i["user"]["login"],
         "labels": [x["name"] for x in i.get("labels", [])], "comments": i.get("comments"),
         "created": (i.get("created_at") or "")[:10]} for i in rows[: _lim(a)]]}


@tool("get_issue", "Read one issue with its latest comments.", {"repo": REPO, "number": NUM}, ["number"], untrusted=True)
async def get_issue(c, a):
    repo, n = _repo(c, a), _int(a.get("number"))
    i = await c.gh.issue(repo, n)
    cm = await c.gh.issue_comments(repo, n)
    return {"number": n, "title": i["title"], "state": i["state"], "by": i["user"]["login"],
            "labels": [x["name"] for x in i.get("labels", [])], "body": _cut(i.get("body"), 4000),
            "comments": [{"by": x["user"]["login"], "text": _cut(x.get("body"), 800)} for x in cm[-10:]]}


@tool("create_issue", "Open a new issue.",
      {"repo": REPO, "title": S("Title"), "body": S("Description"), "labels": A("Label names", {"type": "string"}),
       "assignees": A("GitHub usernames", {"type": "string"})}, ["title"], WRITE)
async def create_issue(c, a):
    i = await c.gh.create_issue(_repo(c, a), str(a["title"])[:250], str(a.get("body") or ""),
                                labels=a.get("labels"), assignees=a.get("assignees"))
    return {"ok": True, "number": i["number"], "url": i["html_url"]}


@tool("update_issue", "Edit, close or reopen an issue. Only pass what should change.",
      {"repo": REPO, "number": NUM, "title": S("New title"), "body": S("New description"),
       "state": S("open or closed", enum=["open", "closed"]), "labels": A("Replace labels", {"type": "string"}),
       "assignees": A("Replace assignees", {"type": "string"})}, ["number"], WRITE)
async def update_issue(c, a):
    fields = {k: a[k] for k in ("title", "body", "state", "labels", "assignees") if k in a}
    if not fields:
        raise ToolError("nothing to change")
    i = await c.gh.update_issue(_repo(c, a), _int(a.get("number")), **fields)
    return {"ok": True, "state": i["state"], "url": i["html_url"]}


@tool("comment", "Comment on an issue or pull request.", {"repo": REPO, "number": NUM, "body": S("Comment text")},
      ["number", "body"], WRITE)
async def comment(c, a):
    r = await c.gh.comment(_repo(c, a), _int(a.get("number")), str(a["body"]))
    return {"ok": True, "url": r.get("html_url")}


# ================================================================== pull requests
@tool("list_pulls", "List pull requests.",
      {"repo": REPO, "state": S("open, closed or all", enum=["open", "closed", "all"]), "limit": LIMIT}, untrusted=True)
async def list_pulls(c, a):
    rows = await c.gh.pulls(_repo(c, a), a.get("state") or "open")
    return {"total": len(rows), "pulls": [
        {"number": p["number"], "title": _cut(p["title"], 120), "by": p["user"]["login"], "state": p["state"],
         "draft": p.get("draft"), "head": p["head"]["ref"], "base": p["base"]["ref"]} for p in rows[: _lim(a)]]}


@tool("get_pull", "Read one pull request with its changed files.", {"repo": REPO, "number": NUM}, ["number"],
      untrusted=True)
async def get_pull(c, a):
    repo, n = _repo(c, a), _int(a.get("number"))
    p = await c.gh.pull(repo, n)
    files = await c.gh.pull_files(repo, n, 50)
    return {"number": n, "title": p["title"], "state": p["state"], "merged": p.get("merged"), "by": p["user"]["login"],
            "head": p["head"]["ref"], "base": p["base"]["ref"], "mergeable": p.get("mergeable"),
            "body": _cut(p.get("body"), 3000),
            "files": [{"file": f["filename"], "status": f["status"], "+": f["additions"], "-": f["deletions"]}
                      for f in files[:50]]}


@tool("create_pull", "Open a pull request.",
      {"repo": REPO, "title": S("Title"), "head": S("Branch with the changes"), "base": S("Target branch, default = default branch"),
       "body": S("Description")}, ["title", "head"], WRITE)
async def create_pull(c, a):
    repo = _repo(c, a)
    p = await c.gh.create_pull(repo, str(a["title"])[:250], str(a["head"]), a.get("base") or await _branch(c, repo, {}),
                               str(a.get("body") or ""))
    return {"ok": True, "number": p["number"], "url": p["html_url"]}


@tool("update_pull", "Edit or close/reopen a pull request.",
      {"repo": REPO, "number": NUM, "title": S("New title"), "body": S("New description"),
       "state": S("open or closed", enum=["open", "closed"])}, ["number"], WRITE)
async def update_pull(c, a):
    fields = {k: a[k] for k in ("title", "body", "state") if k in a}
    if not fields:
        raise ToolError("nothing to change")
    p = await c.gh.update_pull(_repo(c, a), _int(a.get("number")), **fields)
    return {"ok": True, "state": p["state"]}


@tool("merge_pull", "Merge a pull request. The user is asked to confirm.",
      {"repo": REPO, "number": NUM, "method": S("merge, squash or rebase", enum=["merge", "squash", "rebase"])},
      ["number"], DANGER)
async def merge_pull(c, a):
    r = await c.gh.merge_pull(_repo(c, a), _int(a.get("number")), a.get("method") or "merge")
    return {"ok": True, "merged": r.get("merged"), "message": r.get("message")}


@tool("review_pull", "Review a pull request: approve, comment or request changes.",
      {"repo": REPO, "number": NUM, "event": S("Review type", enum=["APPROVE", "COMMENT", "REQUEST_CHANGES"]),
       "body": S("Review text (required for COMMENT / REQUEST_CHANGES)")}, ["number", "event"], WRITE)
async def review_pull(c, a):
    event = str(a.get("event") or "").upper()
    if event not in ("APPROVE", "COMMENT", "REQUEST_CHANGES"):
        raise ToolError("event must be APPROVE, COMMENT or REQUEST_CHANGES")
    await c.gh.review_pull(_repo(c, a), _int(a.get("number")), event, str(a.get("body") or ""))
    return {"ok": True}


# ================================================================== GitHub Actions
WORKFLOW = S("Workflow id or file name, e.g. ci.yml")


@tool("list_workflows", "List GitHub Actions workflows.", {"repo": REPO})
async def list_workflows(c, a):
    return [{"id": w["id"], "name": w["name"], "file": w["path"].rsplit("/", 1)[-1], "state": w["state"]}
            for w in await c.gh.workflows(_repo(c, a))]


@tool("list_runs", "Recent GitHub Actions runs.", {"repo": REPO, "limit": LIMIT})
async def list_runs(c, a):
    return [{"id": r["id"], "name": r["name"], "status": r["status"], "conclusion": r.get("conclusion"),
             "branch": r.get("head_branch"), "event": r["event"], "created": (r.get("created_at") or "")[:16]}
            for r in await c.gh.runs(_repo(c, a), _lim(a, 10))]


@tool("run_workflow", "Start a workflow manually (needs workflow_dispatch trigger).",
      {"repo": REPO, "workflow": WORKFLOW, "ref": BRANCH}, ["workflow"], WRITE)
async def run_workflow(c, a):
    repo = _repo(c, a)
    await c.gh.dispatch(repo, quote(str(a["workflow"]), safe=""), a.get("ref") or await _branch(c, repo, {}))
    return {"ok": True}


@tool("set_workflow_enabled", "Enable or disable a workflow.",
      {"repo": REPO, "workflow": WORKFLOW, "enabled": Bo("true = enable, false = disable")}, ["workflow", "enabled"], WRITE)
async def set_workflow_enabled(c, a):
    await c.gh.set_workflow(_repo(c, a), quote(str(a["workflow"]), safe=""), bool(a.get("enabled")))
    return {"ok": True}


@tool("rerun_run", "Re-run a workflow run.",
      {"repo": REPO, "run_id": I("Run id"), "failed_only": Bo("Only re-run failed jobs")}, ["run_id"], WRITE)
async def rerun_run(c, a):
    await c.gh.rerun(_repo(c, a), _int(a.get("run_id"), "run_id"), bool(a.get("failed_only")))
    return {"ok": True}


@tool("cancel_run", "Cancel a running workflow run.", {"repo": REPO, "run_id": I("Run id")}, ["run_id"], WRITE)
async def cancel_run(c, a):
    await c.gh.cancel_run(_repo(c, a), _int(a.get("run_id"), "run_id"))
    return {"ok": True}


@tool("delete_run", "Delete a workflow run from the history. The user is asked to confirm.",
      {"repo": REPO, "run_id": I("Run id")}, ["run_id"], DANGER)
async def delete_run(c, a):
    await c.gh.delete_run(_repo(c, a), _int(a.get("run_id"), "run_id"))
    return {"ok": True}


# ================================================================== gists / inbox
@tool("list_gists", "List the user's gists.")
async def list_gists(c, a):
    return [{"id": g["id"], "description": _cut(g.get("description"), 80), "public": g["public"],
             "files": list(g["files"])[:5], "url": g["html_url"]} for g in (await c.gh.gists())[:30]]


@tool("create_gist", "Create a gist with one file.",
      {"filename": S("File name"), "content": S("File content"), "description": S("Description"),
       "public": Bo("true = public, default false (secret)")}, ["filename", "content"], WRITE)
async def create_gist(c, a):
    _check_content(str(a["filename"]), str(a["content"]))
    g = await c.gh.create_gist(str(a["filename"]), str(a["content"]), str(a.get("description") or ""),
                               bool(a.get("public", False)))
    return {"ok": True, "url": g["html_url"]}


@tool("delete_gist", "Delete a gist. The user is asked to confirm.", {"gist_id": S("Gist id")}, ["gist_id"], DANGER)
async def delete_gist(c, a):
    gid = str(a["gist_id"]).strip()
    if not re.match(r"^[A-Za-z0-9]+$", gid):
        raise ToolError("invalid gist id")
    await c.gh.delete_gist(gid)
    return {"ok": True}


@tool("list_notifications", "Unread GitHub inbox notifications.", {"limit": LIMIT}, untrusted=True)
async def list_notifications(c, a):
    return [{"id": n["id"], "repo": n["repository"]["full_name"], "type": n["subject"]["type"],
             "title": _cut(n["subject"]["title"], 120), "reason": n["reason"]}
            for n in (await c.gh.notifications())[: _lim(a)]]


@tool("mark_notifications_read", "Mark one notification (thread id) or the whole inbox as read.",
      {"thread_id": S("Notification id; omit to mark everything as read")}, level=WRITE)
async def mark_notifications_read(c, a):
    if a.get("thread_id"):
        await c.gh.mark_thread_read(str(a["thread_id"]))
    else:
        await c.gh.mark_all_read()
    return {"ok": True}
