"""In-memory GitHub stand-in and helpers to script the language model."""
import json
from unittest.mock import AsyncMock


class FakeError(Exception):
    """Looks like ghbot.github_api.GitHubError."""

    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


class FakeGH:
    def __init__(self):
        self.files = {"README.md": b"# app\n", "src/old.py": b"print('x')\n", "notes.txt": b"hello"}
        self.calls = []
        self.repo = {"full_name": "me/app", "private": True, "description": "demo", "language": "Python",
                     "stargazers_count": 1, "forks_count": 0, "archived": False, "pushed_at": "2026-01-02T00:00:00Z",
                     "default_branch": "main", "html_url": "https://github.com/me/app", "topics": []}

    def __getattr__(self, name):  # anything not defined below is a recording AsyncMock
        m = AsyncMock(return_value={})
        setattr(self, name, m)
        return m

    async def me(self):
        return {"login": "me", "name": "Me", "public_repos": 3}

    async def list_repos(self):
        return [self.repo, {**self.repo, "full_name": "me/other", "description": "tools"}]

    async def get_repo(self, full):
        return self.repo

    async def create_repo(self, name, description="", private=True):
        self.calls.append(("create_repo", name, description, private))
        return {**self.repo, "full_name": f"me/{name}", "private": private, "html_url": f"https://github.com/me/{name}"}

    async def delete_repo(self, full):
        self.calls.append(("delete_repo", full))

    async def tree(self, full, ref):
        return {"tree": [{"path": p, "type": "blob", "size": len(d)} for p, d in self.files.items()], "truncated": False}

    async def contents(self, full, path, ref):
        if path in self.files:
            return {"sha": "sha-" + path, "name": path}
        raise FakeError(404, "Not Found")

    async def get_file(self, full, path, ref):
        if path not in self.files:
            raise FakeError(404, "Not Found")
        return "sha-" + path, self.files[path]

    async def put_file(self, full, path, content, message, branch, sha=None):
        self.calls.append(("put_file", path, content, sha))
        return {"commit": {"html_url": "https://github.com/me/app/commit/abc"}}

    async def commit_changes(self, full, branch, writes, deletes, message):
        self.calls.append(("commit_changes", branch, dict(writes), list(deletes), message))
        return {"html_url": "https://github.com/me/app/commit/def"}


def call(name, args, id="c1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def assistant(*calls, content=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = list(calls)
    return msg


def scripted(*replies):
    """A fake `complete()` that returns the given assistant messages one by one and records what it saw."""
    it = iter(replies)
    seen = []

    async def complete(messages, tools):
        seen.append([dict(m) for m in messages])
        return next(it)

    complete.seen = seen
    return complete
