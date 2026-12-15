import asyncio
import json

import pytest

from ghbot.agent import tools as T
from tests.fakes import FakeError, FakeGH


def ctx(**kw):
    return T.ToolCtx(gh=kw.pop("gh", FakeGH()), login="me", **kw)


def run(tool, c, **args):
    return asyncio.run(T.TOOLS[tool].fn(c, args))


# ---------------------------------------------------------------- registry
def test_every_tool_has_a_valid_schema():
    assert len(T.TOOLS) >= 45
    for name, t in T.TOOLS.items():
        assert name == t.name and t.level in (T.READ, T.WRITE, T.DANGER)
        assert set(t.required) <= set(t.props), f"{name}: required arg not in props"
        json.dumps(t.schema())  # must be serialisable
        assert t.description.strip()


def test_destructive_tools_are_marked_danger():
    for name in ("delete_repo", "delete_files", "delete_branch", "merge_pull", "remove_collaborator",
                 "add_collaborator", "delete_release", "delete_run", "delete_gist"):
        assert T.TOOLS[name].level == T.DANGER, name


def test_tools_that_return_foreign_text_are_untrusted():
    for name in ("read_file", "get_readme", "get_issue", "list_issues", "get_pull", "list_commits", "repo_tree",
                 "search_repos", "list_notifications"):
        assert T.TOOLS[name].untrusted, name


def test_making_public_needs_confirmation_but_making_private_does_not():
    t = T.TOOLS["update_repo"]
    assert t.always_confirm({"repo": "x", "private": False})
    assert not t.always_confirm({"repo": "x", "private": True})
    assert not t.always_confirm({"repo": "x", "description": "d"})


# ---------------------------------------------------------------- argument handling
@pytest.mark.parametrize("raw,expected", [
    ("app", "me/app"), ("you/app", "you/app"), ("https://github.com/you/app", "you/app"),
    ("https://github.com/you/app.git", "you/app"), ("https://github.com/you/app/tree/main/src", "you/app"),
])
def test_repo_resolution(raw, expected):
    assert T._repo(ctx(), {"repo": raw}) == expected


def test_repo_defaults_to_open_repo_and_rejects_garbage():
    assert T._repo(ctx(default_repo="me/open"), {}) == "me/open"
    with pytest.raises(T.ToolError):
        T._repo(ctx(), {})
    with pytest.raises(T.ToolError):
        T._repo(ctx(), {"repo": "bad name/with space"})


@pytest.mark.parametrize("bad", ["../etc/passwd", "a//b", "a\\b", "x/../y"])
def test_path_traversal_is_rejected(bad):
    with pytest.raises(T.ToolError):
        T._path(bad)


def test_create_repo_validates_name_and_defaults_to_private():
    gh = FakeGH()
    with pytest.raises(T.ToolError):
        run("create_repo", ctx(gh=gh), name="my repo!")
    r = run("create_repo", ctx(gh=gh), name="notes", description="d")
    assert r["ok"] and r["repo"] == "me/notes"
    assert gh.calls[-1] == ("create_repo", "notes", "d", True)


# ---------------------------------------------------------------- files
def test_secret_files_cannot_be_read_but_examples_can():
    c = ctx()
    with pytest.raises(T.ToolError):
        run("read_file", c, repo="app", path=".env")
    with pytest.raises(T.ToolError):
        run("read_file", c, repo="app", path="deploy/server.pem")
    c.gh.files[".env.example"] = b"TOKEN=changeme"
    assert run("read_file", c, repo="app", path=".env.example")["text"] == "TOKEN=changeme"


def test_read_file_truncates_and_detects_binary():
    c = ctx()
    c.gh.files["big.txt"] = b"a" * (T.MAX_TEXT + 10)
    c.gh.files["img.bin"] = b"\x00\x01\x02"
    r = run("read_file", c, repo="app", path="big.txt")
    assert r["truncated"] and len(r["text"]) == T.MAX_TEXT
    assert run("read_file", c, repo="app", path="img.bin")["binary"]


def test_write_file_creates_or_updates_with_sha():
    c = ctx()
    new = run("write_file", c, repo="app", path="docs/new.md", content="hi")
    assert new["created"] and c.gh.calls[-1][3] is None
    old = run("write_file", c, repo="app", path="README.md", content="# new")
    assert not old["created"] and c.gh.calls[-1][3] == "sha-README.md"


def test_write_refuses_secrets_in_path_or_content():
    c = ctx()
    with pytest.raises(T.ToolError):
        run("write_file", c, repo="app", path=".env", content="A=1")
    with pytest.raises(T.ToolError):
        run("write_file", c, repo="app", path="cfg.py", content="TOKEN = 'ghp_" + "a" * 30 + "'")
    with pytest.raises(T.ToolError):
        run("write_files", c, repo="app", files=[{"path": "ok.txt", "content": "fine"},
                                                 {"path": "bad.txt", "content": "sk-" + "b" * 30}])
    assert not [x for x in c.gh.calls if x[0] in ("put_file", "commit_changes")]


def test_move_files_is_one_atomic_commit():
    c = ctx()
    r = run("move_files", c, repo="app", moves=[{"from": "notes.txt", "to": "docs/notes.txt"},
                                                {"from": "src/old.py", "to": "app/old.py"}], message="arrange")
    assert r["moved"] == 2
    _, branch, writes, deletes, msg = c.gh.calls[-1]
    assert branch == "main" and msg == "arrange"
    assert writes == {"docs/notes.txt": b"hello", "app/old.py": b"print('x')\n"}
    assert sorted(deletes) == ["notes.txt", "src/old.py"]


def test_move_files_rejects_collisions_and_missing_sources():
    c = ctx()
    with pytest.raises(T.ToolError):
        run("move_files", c, repo="app", moves=[{"from": "notes.txt", "to": "x"}, {"from": "README.md", "to": "x"}])
    with pytest.raises(FakeError):
        run("move_files", c, repo="app", moves=[{"from": "missing.txt", "to": "y"}])


def test_batches_are_capped():
    c = ctx()
    files = [{"path": f"f{i}.txt", "content": "x"} for i in range(T.MAX_BATCH + 1)]
    with pytest.raises(T.ToolError):
        run("write_files", c, repo="app", files=files)


def test_repo_tree_lists_all_files():
    r = run("repo_tree", ctx(), repo="app")
    assert r["total_files"] == 3 and {f["path"] for f in r["files"]} >= {"README.md", "src/old.py"}


def test_default_branch_is_cached():
    c = ctx()
    run("repo_tree", c, repo="app")
    run("repo_tree", c, repo="app")
    assert c.cache == {"me/app": "main"}


def test_delete_repo_guard_blocks_co_admins():
    t = T.TOOLS["delete_repo"]
    assert t.guard(ctx(can_delete=True)) is None
    assert "not allowed" in t.guard(ctx(can_delete=False))


def test_describe_is_short_and_safe():
    d = T.describe("write_file", {"repo": "a/b", "content": "x" * 500, "files": [1, 2, 3]})
    assert len(d) < 200 and "3 item(s)" in d
