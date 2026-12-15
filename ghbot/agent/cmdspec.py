"""Slash command table: command -> (tool, usage line, argument parser). Pure Python, no Telegram imports."""


class Usage(Exception):
    """Raised by the parsers; the message is the usage line."""


def _need(rest: str, usage: str) -> str:
    if not rest:
        raise Usage(usage)
    return rest


def _repo_and(rest: str, usage: str) -> tuple[str, list[str]]:
    parts = _need(rest, usage).split()
    return parts[0], parts[1:]


def _p_new(rest: str) -> dict:
    usage = "/new name [public] [description]"
    parts = _need(rest, usage).split(maxsplit=2)
    args = {"name": parts[0], "private": True}
    tail = parts[1:]
    if tail and tail[0].lower() in ("public", "private"):
        args["private"] = tail[0].lower() == "private"
        tail = tail[1:]
    if tail:
        args["description"] = " ".join(tail)
    return args


def _p_state(usage: str):
    def parse(rest: str) -> dict:
        repo, more = _repo_and(rest, usage)
        return {"repo": repo, "state": "closed" if more and more[0].lower() in ("closed", "all") else "open"}
    return parse


def _p_issue(rest: str) -> dict:
    usage = "/issue repo title"
    repo, more = _repo_and(rest, usage)
    if not more:
        raise Usage(usage)
    return {"repo": repo, "title": " ".join(more)}


def _p_repo_opt(key: str, usage: str):
    def parse(rest: str) -> dict:
        repo, more = _repo_and(rest, usage)
        return {"repo": repo, **({key: " ".join(more)} if more else {})}
    return parse


def _p_repo(usage: str):
    return lambda rest: {"repo": _repo_and(rest, usage)[0]}


# command -> (tool, usage line, argument parser)
SPECS: dict[str, tuple[str, str, object]] = {
    "repos": ("list_repos", "/repos [text]", lambda r: {"query": r} if r else {}),
    "search": ("search_repos", "/search text", lambda r: {"query": _need(r, "/search text")}),
    "me": ("whoami", "/me", lambda r: {}),
    "inbox": ("list_notifications", "/inbox", lambda r: {}),
    "new": ("create_repo", "/new name [public] [description]", _p_new),
    "delete": ("delete_repo", "/delete owner/repo", _p_repo("/delete owner/repo")),
    "star": ("star_repo", "/star owner/repo", _p_repo("/star owner/repo")),
    "unstar": ("unstar_repo", "/unstar owner/repo", _p_repo("/unstar owner/repo")),
    "fork": ("fork_repo", "/fork owner/repo", _p_repo("/fork owner/repo")),
    "tree": ("repo_tree", "/tree owner/repo", _p_repo("/tree owner/repo")),
    "files": ("list_files", "/files repo [path]", _p_repo_opt("path", "/files repo [path]")),
    "readme": ("get_readme", "/readme owner/repo", _p_repo("/readme owner/repo")),
    "issues": ("list_issues", "/issues repo [closed]", _p_state("/issues repo [closed]")),
    "issue": ("create_issue", "/issue repo title", _p_issue),
    "prs": ("list_pulls", "/prs repo [closed]", _p_state("/prs repo [closed]")),
    "branches": ("list_branches", "/branches owner/repo", _p_repo("/branches owner/repo")),
    "commits": ("list_commits", "/commits repo [branch]", _p_repo_opt("branch", "/commits repo [branch]")),
    "runs": ("list_runs", "/runs owner/repo", _p_repo("/runs owner/repo")),
}
