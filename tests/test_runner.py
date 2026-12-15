import asyncio
import json

import pytest

from ghbot.agent import runner
from ghbot.agent import tools as T
from tests.fakes import FakeError, FakeGH, assistant, call, scripted


@pytest.fixture(autouse=True)
def default_mode(monkeypatch):
    monkeypatch.delenv("AI_CONFIRM", raising=False)


def go(complete, gh=None, can_delete=True, text="do it"):
    gh = gh or FakeGH()
    tctx = T.ToolCtx(gh=gh, login="me", can_delete=can_delete)
    msgs = [runner.build_system("me", None), {"role": "user", "content": text}]
    state, out = asyncio.run(runner.run(msgs, tctx, complete))
    return gh, tctx, state, out


def finish(state, tctx, complete, approve):
    return asyncio.run(runner.resume(state, tctx, complete, approve))


def tool_msgs(state):
    return [m for m in state.messages if m["role"] == "tool"]


# ---------------------------------------------------------------- basic loop
def test_plain_answer_without_tools():
    _, _, state, out = go(scripted(assistant(content="Hello!")))
    assert out.text == "Hello!" and out.confirm is None and state.trace == []


def test_read_tool_result_is_fed_back_to_the_model():
    complete = scripted(assistant(call("list_repos", {})), assistant(content="You have 2 repos."))
    _, _, state, out = go(complete)
    assert out.text == "You have 2 repos."
    assert "me/other" in tool_msgs(state)[0]["content"]
    assert state.trace == [("list_repos()", True)]
    # the second model call saw the assistant tool_call message followed by its tool result
    roles = [m["role"] for m in complete.seen[1]]
    assert roles[-2:] == ["assistant", "tool"]


def test_write_tool_runs_without_confirmation_when_nothing_untrusted_was_read():
    complete = scripted(assistant(call("create_repo", {"name": "notes"})), assistant(content="done"))
    gh, _, _, out = go(complete)
    assert out.text == "done" and gh.calls[-1][:2] == ("create_repo", "notes")


# ---------------------------------------------------------------- confirmations
def test_dangerous_tool_pauses_then_runs_on_yes():
    complete = scripted(assistant(call("delete_repo", {"repo": "app"})), assistant(content="deleted"))
    gh, tctx, state, out = go(complete)
    assert out.confirm and out.confirm.name == "delete_repo" and out.confirm.reason == "danger"
    assert not [c for c in gh.calls if c[0] == "delete_repo"]          # nothing happened yet
    out2 = finish(state, tctx, complete, approve=True)
    assert out2.text == "deleted" and ("delete_repo", "me/app") in gh.calls


def test_dangerous_tool_is_skipped_on_no_and_the_model_is_told():
    complete = scripted(assistant(call("delete_repo", {"repo": "app"})), assistant(content="ok, kept it"))
    gh, tctx, state, out = go(complete)
    out2 = finish(state, tctx, complete, approve=False)
    assert out2.text == "ok, kept it" and not [c for c in gh.calls if c[0] == "delete_repo"]
    assert "cancelled" in tool_msgs(state)[0]["content"]
    assert state.trace[-1][0].endswith("(cancelled)")


def test_every_tool_call_gets_an_answer_even_when_one_pauses():
    complete = scripted(
        assistant(call("list_repos", {}, "a"), call("delete_repo", {"repo": "app"}, "b"), call("star_repo", {"repo": "app"}, "c")),
        assistant(content="all done"))
    gh, tctx, state, out = go(complete)
    assert out.confirm and [m["tool_call_id"] for m in tool_msgs(state)] == ["a"]   # paused before b and c
    out2 = finish(state, tctx, complete, approve=True)
    assert out2.text == "all done"
    assert [m["tool_call_id"] for m in tool_msgs(state)] == ["a", "b", "c"]
    gh.star.assert_awaited_once_with("me/app")


def test_making_a_repo_public_needs_confirmation():
    complete = scripted(assistant(call("update_repo", {"repo": "app", "private": False})), assistant(content="public"))
    gh, tctx, state, out = go(complete)
    assert out.confirm and out.confirm.name == "update_repo"
    gh.update_repo.assert_not_awaited()


# ---------------------------------------------------------------- prompt-injection guard
def test_write_after_reading_untrusted_text_needs_confirmation():
    complete = scripted(
        assistant(call("read_file", {"repo": "app", "path": "README.md"}, "r")),
        assistant(call("write_file", {"repo": "app", "path": "x.txt", "content": "hi"}, "w")),
        assistant(content="written"))
    gh, tctx, state, out = go(complete)
    assert state.tainted and out.confirm and out.confirm.reason == "untrusted"
    assert not [c for c in gh.calls if c[0] == "put_file"]
    assert finish(state, tctx, complete, True).text == "written"
    assert any(c[0] == "put_file" for c in gh.calls)


def test_confirm_modes(monkeypatch):
    tainted_flow = lambda: scripted(  # noqa: E731
        assistant(call("read_file", {"repo": "app", "path": "README.md"}, "r")),
        assistant(call("write_file", {"repo": "app", "path": "x.txt", "content": "hi"}, "w")), assistant(content="ok"))
    monkeypatch.setenv("AI_CONFIRM", "danger")                       # only dangerous tools ask
    assert go(tainted_flow())[3].text == "ok"
    monkeypatch.setenv("AI_CONFIRM", "always")                       # every write asks
    out = go(scripted(assistant(call("create_repo", {"name": "n"})), assistant(content="ok")))[3]
    assert out.confirm and out.confirm.reason == "always"
    monkeypatch.setenv("AI_CONFIRM", "nonsense")                     # unknown value falls back to auto
    assert runner.confirm_mode() == "auto"


# ---------------------------------------------------------------- permissions and errors
def test_co_admin_cannot_delete_repositories_and_is_not_even_asked():
    complete = scripted(assistant(call("delete_repo", {"repo": "app"})), assistant(content="not allowed"))
    gh, _, state, out = go(complete, can_delete=False)
    assert out.confirm is None and out.text == "not allowed"
    assert "not allowed to delete" in tool_msgs(state)[0]["content"]
    assert not [c for c in gh.calls if c[0] == "delete_repo"]


def test_bad_arguments_unknown_tools_and_github_errors_do_not_crash_the_loop():
    gh = FakeGH()
    gh.get_repo = lambda full: (_ for _ in ()).throw(FakeError(404, "Not Found"))   # noqa: E731
    bad_json = {"id": "j", "type": "function", "function": {"name": "list_repos", "arguments": "{oops"}}
    complete = scripted(
        assistant(bad_json, call("no_such_tool", {}, "u"), call("create_repo", {"name": "bad name"}, "v")),
        assistant(call("get_repo", {"repo": "gone"}, "g")), assistant(content="sorted"))

    async def get_repo(full):
        raise FakeError(404, "Not Found")
    gh.get_repo = get_repo
    _, _, state, out = go(complete, gh=gh)
    assert out.text == "sorted"
    errs = [json.loads(m["content"])["error"] for m in tool_msgs(state)]
    assert "invalid JSON" in errs[0] and "unknown tool" in errs[1] and "invalid repository name" in errs[2]
    assert errs[3].startswith("GitHub 404")


def test_secrets_in_tool_results_are_redacted_before_reaching_the_model():
    gh = FakeGH()
    gh.files["config.py"] = b"KEY = 'ghp_" + b"z" * 30 + b"'"
    complete = scripted(assistant(call("read_file", {"repo": "app", "path": "config.py"})), assistant(content="ok"))
    _, _, state, _ = go(complete, gh=gh)
    assert "ghp_" not in tool_msgs(state)[0]["content"] and "[REDACTED]" in tool_msgs(state)[0]["content"]


def test_huge_results_are_truncated():
    gh = FakeGH()
    gh.files["big.txt"] = b"y" * 50_000
    complete = scripted(assistant(call("read_file", {"repo": "app", "path": "big.txt"})), assistant(content="ok"))
    _, _, state, _ = go(complete, gh=gh)
    assert len(tool_msgs(state)[0]["content"]) < runner.MAX_RESULT + 50


def test_step_limit_stops_runaway_loops(monkeypatch):
    monkeypatch.setattr(runner, "MAX_STEPS", 3)
    complete = scripted(*[assistant(call("whoami", {}, f"c{i}")) for i in range(10)])
    _, _, state, out = go(complete)
    assert "Step limit" in out.text and state.steps == 3


def test_system_prompt_names_the_account_and_open_repo():
    s = runner.build_system("octocat", "octocat/hello")["content"]
    assert "octocat" in s and "octocat/hello" in s and "UNTRUSTED" in s
