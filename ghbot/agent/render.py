"""Turn a tool result (dict / list of dicts) into short plain text. Used by the slash commands."""


def _val(v) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (list, tuple)):
        return ", ".join(_val(x) for x in v) or "-"
    return str(v)


def _row(d: dict) -> str:
    items = [(k, v) for k, v in d.items() if v not in (None, "", [])]
    if not items:
        return "-"
    head = _val(items[0][1])
    rest = " · ".join(_val(v) if k in ("state", "status", "type") else f"{k}: {_val(v)}" for k, v in items[1:5])
    return f"{head}" + (f" — {rest}" if rest else "")


def render(result, limit: int = 40) -> str:
    if isinstance(result, list):
        if not result:
            return "(nothing)"
        lines = [("• " + _row(x)) if isinstance(x, dict) else "• " + _val(x) for x in result[:limit]]
        if len(result) > limit:
            lines.append(f"… +{len(result) - limit} more")
        return "\n".join(lines)
    if isinstance(result, dict):
        # dicts that wrap one list (e.g. {"total": 3, "repos": [...]}) -> header + list
        lists = [k for k, v in result.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
        if len(lists) == 1:
            head = " · ".join(f"{k}: {_val(v)}" for k, v in result.items() if k != lists[0] and not isinstance(v, (list, dict)))
            body = render(result[lists[0]], limit)
            return (head + "\n" if head else "") + body
        return "\n".join(f"{k}: {_val(v)}" for k, v in result.items() if v not in (None, ""))
    return _val(result)
