import pytest

from ghbot.agent.cmdspec import SPECS, Usage
from ghbot.agent import tools as T
from ghbot.agent.render import render


def parse(cmd, rest):
    return SPECS[cmd][2](rest)


def test_every_command_points_to_a_real_tool():
    for cmd, (tool, usage, _) in SPECS.items():
        assert tool in T.TOOLS, cmd
        assert usage.startswith("/" + cmd)


def test_new_command_variants():
    assert parse("new", "notes") == {"name": "notes", "private": True}
    assert parse("new", "notes public") == {"name": "notes", "private": False}
    assert parse("new", "notes public my first repo") == {"name": "notes", "private": False, "description": "my first repo"}
    assert parse("new", "notes just a description") == {"name": "notes", "private": True, "description": "just a description"}


def test_repo_commands():
    assert parse("issues", "me/app") == {"repo": "me/app", "state": "open"}
    assert parse("issues", "me/app closed")["state"] == "closed"
    assert parse("issue", "me/app Fix the login bug") == {"repo": "me/app", "title": "Fix the login bug"}
    assert parse("commits", "me/app dev") == {"repo": "me/app", "branch": "dev"}
    assert parse("files", "me/app src/utils") == {"repo": "me/app", "path": "src/utils"}
    assert parse("repos", "") == {} and parse("repos", "bot") == {"query": "bot"}


@pytest.mark.parametrize("cmd", ["new", "delete", "star", "tree", "issues", "issue", "search", "commits"])
def test_missing_arguments_give_a_usage_line(cmd):
    with pytest.raises(Usage) as ex:
        parse(cmd, "")
    assert str(ex.value).startswith("/" + cmd)


def test_issue_without_title_is_rejected():
    with pytest.raises(Usage):
        parse("issue", "me/app")


def test_delete_command_maps_to_a_danger_tool():
    assert T.TOOLS[SPECS["delete"][0]].level == T.DANGER


def test_render_lists_and_dicts():
    out = render({"total": 2, "repos": [{"name": "me/a", "private": True, "stars": 3}, {"name": "me/b", "private": False}]})
    assert "total: 2" in out and "• me/a" in out and "private: yes" in out
    assert render([]) == "(nothing)"
    assert render({"ok": True, "url": "https://x"}) == "ok: yes\nurl: https://x"
    assert render(["a", "b"]) == "• a\n• b"
