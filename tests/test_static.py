"""Static checks that run without aiogram / MongoDB installed: broken imports and missing translations."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "ghbot"
FILES = sorted(PKG.rglob("*.py")) + [ROOT / "bot.py"]


def module_file(dotted: str) -> Path | None:
    p = ROOT.joinpath(*dotted.split("."))
    if p.with_suffix(".py").exists():
        return p.with_suffix(".py")
    if (p / "__init__.py").exists():
        return p / "__init__.py"
    return None


def top_level_names(path: Path) -> set[str]:
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.For, ast.If, ast.Try, ast.With)):
            names.update(n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    return names


def test_all_internal_imports_resolve():
    problems = []
    for f in FILES:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "ghbot":
                target = module_file(node.module)
                if not target:
                    problems.append(f"{f.name}: module {node.module} does not exist")
                    continue
                have = top_level_names(target)
                for a in node.names:
                    if a.name != "*" and a.name not in have and not module_file(f"{node.module}.{a.name}"):
                        problems.append(f"{f.name}: cannot import {a.name} from {node.module}")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in {"h_account", "h_repos", "core", "storage", "emoji", "i18n", "logger"}:
                        problems.append(f"{f.name}: old flat import {a.name}")
    assert not problems, "\n".join(problems)


def _string_tuple(node) -> list[str]:
    return [e.value for e in getattr(node, "elts", []) if isinstance(e, ast.Constant) and isinstance(e.value, str)]


def test_every_translation_key_used_in_code_exists():
    known = set()
    for lang in ("en", "hi", "ru", "ar"):
        for node in ast.parse((PKG / "locales" / f"{lang}.py").read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "STRINGS":
                known |= {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
    for f in FILES:  # keys registered at import time via `_KEYS = (...)` in handlers
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_KEYS":
                known |= set(_string_tuple(node.value))

    missing = []
    for f in FILES:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else None
                key = node.args[0].value
                if name == "t" and isinstance(key, str) and "." in key and key not in known:
                    missing.append(f"{f.name}: t({key!r})")
    assert not missing, "\n".join(missing)


def test_agent_translations_exist_in_all_four_languages():
    src = (PKG / "handlers" / "agent.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    keys = strings = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            tgt = getattr(node.targets[0], "id", "")
            if tgt == "_KEYS":
                keys = _string_tuple(node.value)
            elif tgt == "_STR":
                strings = {k.value: len(_string_tuple(v)) for k, v in zip(node.value.keys, node.value.values)}
    assert strings and set(strings) == {"en", "hi", "ru", "ar"}
    assert all(n == len(keys) for n in strings.values()), strings


def test_new_callback_prefixes_are_not_used_by_other_handlers():
    clash = []
    for f in (PKG / "handlers").glob("*.py"):
        if f.name in ("agent.py", "commands.py"):
            continue
        text = f.read_text(encoding="utf-8")
        for prefix in ('"agc:', '"cmc:'):
            if prefix in text:
                clash.append(f"{f.name} uses {prefix}")
    assert not clash
