"""MongoDB storage: encrypted GitHub tokens, user profiles, admins, settings.

Env:
  MONGODB_URI   mongodb+srv://user:pass@cluster.mongodb.net/   (required)
  MONGODB_DB    database name (default: ghbot)
  ENCRYPTION_KEY  Fernet key (required) - never change it, saved tokens depend on it
"""
import os
import time

from cryptography.fernet import Fernet, InvalidToken
from pymongo import ASCENDING, MongoClient

MONGO_URI = os.getenv("MONGODB_URI") or os.getenv("MONGO_URI")
if not MONGO_URI:
    raise RuntimeError("MONGODB_URI set karo (MongoDB Atlas connection string).")

_k = os.getenv("ENCRYPTION_KEY")
if not _k:
    raise RuntimeError(
        "ENCRYPTION_KEY set karo. Generate: python -c \"from cryptography.fernet import Fernet; "
        "print(Fernet.generate_key().decode())\""
    )
_fernet = Fernet(_k.strip().encode())

_kw = {"serverSelectionTimeoutMS": 15000}
try:
    import certifi

    _kw["tlsCAFile"] = certifi.where()
except ImportError:  # pragma: no cover
    pass

_client = MongoClient(MONGO_URI, **_kw)
_db = _client[os.getenv("MONGODB_DB", "ghbot")]
users = _db["users"]        # {_id: tg_id, token(enc), login}
profiles = _db["profiles"]  # {_id, username, username_l, name, joined, last_seen, banned, allowed}
settings = _db["settings"]  # {_id: key, value}
admins = _db["admins"]      # {_id: tg_id, added_by, added_at}
profiles.create_index([("username_l", ASCENDING)])
profiles.create_index([("last_seen", ASCENDING)])


def now() -> int:
    return int(time.time())


# ---------------------------------------------------------------- tokens (cached 60s)
_ucache: dict[int, tuple[float, dict | None]] = {}


def _udoc(tg_id: int) -> dict | None:
    hit = _ucache.get(tg_id)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    doc = users.find_one({"_id": tg_id})
    _ucache[tg_id] = (time.time(), doc)
    return doc


def save_token(tg_id: int, token: str, login: str) -> None:
    users.update_one(
        {"_id": tg_id},
        {"$set": {"token": _fernet.encrypt(token.encode()).decode(), "login": login, "saved_at": now()}},
        upsert=True,
    )
    _ucache.pop(tg_id, None)


def get_token(tg_id: int) -> str | None:
    d = _udoc(tg_id)
    if not d:
        return None
    try:
        return _fernet.decrypt(d["token"].encode()).decode()
    except InvalidToken:  # ENCRYPTION_KEY changed -> treat as logged out
        return None


def get_login(tg_id: int) -> str | None:
    d = _udoc(tg_id)
    return d.get("login") if d else None


def has_token(tg_id: int) -> bool:
    return _udoc(tg_id) is not None


def delete_token(tg_id: int) -> None:
    users.delete_one({"_id": tg_id})
    _ucache.pop(tg_id, None)


# ---------------------------------------------------------------- settings (cached 20s)
_scache: dict[str, tuple[float, str]] = {}


def get_setting(key: str, default: str = "") -> str:
    hit = _scache.get(key)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    d = settings.find_one({"_id": key})
    val = d["value"] if d else default
    _scache[key] = (time.time(), val)
    return val


def set_setting(key: str, value: str) -> None:
    settings.update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)
    _scache[key] = (time.time(), value)


def del_setting(key: str) -> None:
    settings.delete_one({"_id": key})
    _scache.pop(key, None)


# ---------------------------------------------------------------- admins
def list_admin_ids() -> list[int]:
    return [d["_id"] for d in admins.find({}, {"_id": 1})]


def add_admin(tg_id: int, by: int) -> None:
    admins.update_one({"_id": tg_id}, {"$setOnInsert": {"added_by": by, "added_at": now()}}, upsert=True)


def remove_admin(tg_id: int) -> None:
    admins.delete_one({"_id": tg_id})


# ---------------------------------------------------------------- profiles
_pcache: dict[int, tuple[float, dict]] = {}


def _prof(d: dict) -> dict:
    return {
        "tg_id": d["_id"],
        "username": d.get("username"),
        "name": d.get("name"),
        "joined": d.get("joined"),
        "last_seen": d.get("last_seen"),
        "banned": bool(d.get("banned")),
        "allowed": bool(d.get("allowed")),
    }


def get_profile(tg_id: int) -> dict | None:
    d = profiles.find_one({"_id": tg_id})
    if not d:
        return None
    p = _prof(d)
    p["has_token"] = users.find_one({"_id": tg_id}, {"_id": 1}) is not None
    p["login"] = get_login(tg_id)
    return p


def touch_profile(tg_id: int, username: str | None, name: str) -> tuple[dict, bool]:
    """Register/update a user. Returns (profile, is_new). Cached 20s per user."""
    hit = _pcache.get(tg_id)
    if hit and time.time() - hit[0] < 20:
        return hit[1], False
    t = now()
    r = profiles.update_one(
        {"_id": tg_id},
        {
            "$set": {"username": username, "username_l": (username or "").lower(), "name": name, "last_seen": t},
            "$setOnInsert": {"joined": t, "banned": False, "allowed": False},
        },
        upsert=True,
    )
    p = _prof(profiles.find_one({"_id": tg_id}))
    _pcache[tg_id] = (time.time(), p)
    return p, r.upserted_id is not None


def set_flag(tg_id: int, field: str, val: bool) -> None:
    assert field in ("banned", "allowed")
    other = "allowed" if field == "banned" else "banned"
    t = now()
    profiles.update_one(
        {"_id": tg_id},
        {
            "$set": {field: bool(val)},
            "$setOnInsert": {other: False, "joined": t, "last_seen": t, "username": None, "username_l": "", "name": None},
        },
        upsert=True,
    )
    _pcache.pop(tg_id, None)


def list_profiles(offset: int, limit: int) -> list[dict]:
    docs = list(profiles.find({}).sort("last_seen", -1).skip(offset).limit(limit))
    ids = [d["_id"] for d in docs]
    with_tok = {d["_id"] for d in users.find({"_id": {"$in": ids}}, {"_id": 1})}
    out = []
    for d in docs:
        p = _prof(d)
        p["has_token"] = d["_id"] in with_tok
        out.append(p)
    return out


def find_profile(query: str) -> dict | None:
    q = query.strip().lstrip("@")
    if q.isdigit():
        return get_profile(int(q))
    d = profiles.find_one({"username_l": q.lower()})
    return get_profile(d["_id"]) if d else None


def all_ids() -> list[int]:
    return [d["_id"] for d in profiles.find({"banned": {"$ne": True}}, {"_id": 1})]


def stats() -> dict:
    day = now() - 86400
    return {
        "total": profiles.count_documents({}),
        "with_token": users.count_documents({}),
        "banned": profiles.count_documents({"banned": True}),
        "new24": profiles.count_documents({"joined": {"$gt": day}}),
        "active24": profiles.count_documents({"last_seen": {"$gt": day}}),
    }
