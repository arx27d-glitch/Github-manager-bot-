"""Storage: encrypted GitHub tokens + user profiles + settings.

- Heroku:  set DATABASE_URL (Heroku Postgres) + ENCRYPTION_KEY  -> persistent
- Local:   falls back to SQLite file in ./data
"""
import os
import pathlib
import sqlite3
import threading
import time

from cryptography.fernet import Fernet, InvalidToken

DATABASE_URL = os.getenv("DATABASE_URL")
USE_PG = bool(DATABASE_URL)


def _key() -> bytes:
    k = os.getenv("ENCRYPTION_KEY")
    if k:
        return k.strip().encode()
    if USE_PG:
        raise RuntimeError(
            "ENCRYPTION_KEY config var set karo (Heroku ka filesystem ephemeral hai, "
            "auto-generated key restart par chali jayegi)."
        )
    data = pathlib.Path(os.getenv("DATA_DIR", "data"))
    data.mkdir(parents=True, exist_ok=True)
    p = data / "secret.key"
    if p.exists():
        return p.read_bytes().strip()
    k = Fernet.generate_key()
    p.write_bytes(k)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return k


_fernet = Fernet(_key())

# ---------------------------------------------------------------- db layer
if USE_PG:
    import psycopg2
    from psycopg2 import pool as _pgpool

    _url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    _pool = _pgpool.ThreadedConnectionPool(1, 8, _url, sslmode=os.getenv("PGSSLMODE", "require"))

    def _exec(sql, args=(), mode=None):
        sql = sql.replace("?", "%s")
        for attempt in (0, 1):
            conn = _pool.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, args)
                    res = cur.fetchone() if mode == "one" else cur.fetchall() if mode == "all" else None
                conn.commit()
                _pool.putconn(conn)
                return res
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                _pool.putconn(conn, close=True)  # stale connection -> retry once
                if attempt:
                    raise
            except Exception:
                conn.rollback()
                _pool.putconn(conn)
                raise
else:
    _data = pathlib.Path(os.getenv("DATA_DIR", "data"))
    _data.mkdir(parents=True, exist_ok=True)
    _db = sqlite3.connect(_data / "bot.db", check_same_thread=False)
    _lock = threading.Lock()

    def _exec(sql, args=(), mode=None):
        with _lock:
            cur = _db.execute(sql, args)
            res = cur.fetchone() if mode == "one" else cur.fetchall() if mode == "all" else None
            _db.commit()
            return res


_exec("CREATE TABLE IF NOT EXISTS users(tg_id BIGINT PRIMARY KEY, token TEXT NOT NULL, login TEXT)")
_exec(
    "CREATE TABLE IF NOT EXISTS profiles("
    "tg_id BIGINT PRIMARY KEY, username TEXT, name TEXT, joined BIGINT, last_seen BIGINT, "
    "banned INTEGER NOT NULL DEFAULT 0, allowed INTEGER NOT NULL DEFAULT 0)"
)
_exec("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")


# ---------------------------------------------------------------- tokens
def save_token(tg_id: int, token: str, login: str) -> None:
    _exec(
        "INSERT INTO users(tg_id, token, login) VALUES(?,?,?) "
        "ON CONFLICT(tg_id) DO UPDATE SET token=excluded.token, login=excluded.login",
        (tg_id, _fernet.encrypt(token.encode()).decode(), login),
    )


def get_token(tg_id: int) -> str | None:
    row = _exec("SELECT token FROM users WHERE tg_id=?", (tg_id,), "one")
    if not row:
        return None
    try:
        return _fernet.decrypt(row[0].encode()).decode()
    except InvalidToken:  # ENCRYPTION_KEY changed -> treat as logged out
        return None


def get_login(tg_id: int) -> str | None:
    row = _exec("SELECT login FROM users WHERE tg_id=?", (tg_id,), "one")
    return row[0] if row else None


def has_token(tg_id: int) -> bool:
    return _exec("SELECT 1 FROM users WHERE tg_id=?", (tg_id,), "one") is not None


def delete_token(tg_id: int) -> None:
    _exec("DELETE FROM users WHERE tg_id=?", (tg_id,))


# ---------------------------------------------------------------- settings (cached 20s)
_scache: dict[str, tuple[float, str]] = {}


def get_setting(key: str, default: str = "") -> str:
    hit = _scache.get(key)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    row = _exec("SELECT value FROM settings WHERE key=?", (key,), "one")
    val = row[0] if row else default
    _scache[key] = (time.time(), val)
    return val


def set_setting(key: str, value: str) -> None:
    _exec(
        "INSERT INTO settings(key, value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    _scache[key] = (time.time(), value)


# ---------------------------------------------------------------- profiles
_COLS = "tg_id, username, name, joined, last_seen, banned, allowed"
_pcache: dict[int, tuple[float, dict]] = {}


def _prof(row) -> dict:
    return {
        "tg_id": row[0], "username": row[1], "name": row[2], "joined": row[3],
        "last_seen": row[4], "banned": bool(row[5]), "allowed": bool(row[6]),
    }


def get_profile(tg_id: int) -> dict | None:
    row = _exec(f"SELECT {_COLS} FROM profiles WHERE tg_id=?", (tg_id,), "one")
    if not row:
        return None
    p = _prof(row)
    p["has_token"] = has_token(tg_id)
    p["login"] = get_login(tg_id)
    return p


def touch_profile(tg_id: int, username: str | None, name: str) -> tuple[dict, bool]:
    """Register/update a user. Returns (profile, is_new). Cached 20s per user."""
    hit = _pcache.get(tg_id)
    if hit and time.time() - hit[0] < 20:
        return hit[1], False
    t = int(time.time())
    is_new = _exec("SELECT 1 FROM profiles WHERE tg_id=?", (tg_id,), "one") is None
    _exec(
        "INSERT INTO profiles(tg_id, username, name, joined, last_seen, banned, allowed) "
        "VALUES(?,?,?,?,?,0,0) ON CONFLICT(tg_id) DO UPDATE SET "
        "username=excluded.username, name=excluded.name, last_seen=excluded.last_seen",
        (tg_id, username, name, t, t),
    )
    row = _exec(f"SELECT {_COLS} FROM profiles WHERE tg_id=?", (tg_id,), "one")
    p = _prof(row)
    _pcache[tg_id] = (time.time(), p)
    return p, is_new


def set_flag(tg_id: int, field: str, val: bool) -> None:
    assert field in ("banned", "allowed")
    t = int(time.time())
    _exec(
        "INSERT INTO profiles(tg_id, username, name, joined, last_seen, banned, allowed) "
        f"VALUES(?,?,?,?,?,?,?) ON CONFLICT(tg_id) DO UPDATE SET {field}=excluded.{field}",
        (tg_id, None, None, t, t, int(val) if field == "banned" else 0, int(val) if field == "allowed" else 0),
    )
    _pcache.pop(tg_id, None)


def list_profiles(offset: int, limit: int) -> list[dict]:
    rows = _exec(
        "SELECT p.tg_id, p.username, p.name, p.joined, p.last_seen, p.banned, p.allowed, "
        "(CASE WHEN u.tg_id IS NULL THEN 0 ELSE 1 END) "
        "FROM profiles p LEFT JOIN users u ON u.tg_id=p.tg_id "
        "ORDER BY p.last_seen DESC LIMIT ? OFFSET ?",
        (limit, offset),
        "all",
    )
    out = []
    for r in rows:
        d = _prof(r)
        d["has_token"] = bool(r[7])
        out.append(d)
    return out


def find_profile(query: str) -> dict | None:
    q = query.strip().lstrip("@")
    if q.isdigit():
        return get_profile(int(q))
    row = _exec(f"SELECT {_COLS} FROM profiles WHERE lower(username)=?", (q.lower(),), "one")
    return get_profile(row[0]) if row else None


def all_ids() -> list[int]:
    return [r[0] for r in _exec("SELECT tg_id FROM profiles WHERE banned=0", (), "all")]


def stats() -> dict:
    day = int(time.time()) - 86400

    def n(sql, args=()):
        return _exec(sql, args, "one")[0]

    return {
        "total": n("SELECT COUNT(*) FROM profiles"),
        "with_token": n("SELECT COUNT(*) FROM users"),
        "banned": n("SELECT COUNT(*) FROM profiles WHERE banned=1"),
        "new24": n("SELECT COUNT(*) FROM profiles WHERE joined>?", (day,)),
        "active24": n("SELECT COUNT(*) FROM profiles WHERE last_seen>?", (day,)),
    }
