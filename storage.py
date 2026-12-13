"""Encrypted per-user GitHub token storage.

- Heroku:  set DATABASE_URL (Heroku Postgres) + ENCRYPTION_KEY  -> persistent
- Local:   falls back to SQLite file in ./data
"""
import os
import pathlib
import sqlite3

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

if USE_PG:
    import psycopg2

    _url = DATABASE_URL.replace("postgres://", "postgresql://", 1)

    def _conn():
        return psycopg2.connect(_url, sslmode=os.getenv("PGSSLMODE", "require"))

    def _exec(sql, args=(), fetch=False):
        with _conn() as c:
            with c.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchone() if fetch else None

    _exec(
        "CREATE TABLE IF NOT EXISTS users("
        "tg_id BIGINT PRIMARY KEY, token TEXT NOT NULL, login TEXT)"
    )
    _UPSERT = (
        "INSERT INTO users(tg_id, token, login) VALUES(%s,%s,%s) "
        "ON CONFLICT (tg_id) DO UPDATE SET token=EXCLUDED.token, login=EXCLUDED.login"
    )
    _SEL_TOKEN = "SELECT token FROM users WHERE tg_id=%s"
    _SEL_LOGIN = "SELECT login FROM users WHERE tg_id=%s"
    _DEL = "DELETE FROM users WHERE tg_id=%s"
else:
    _data = pathlib.Path(os.getenv("DATA_DIR", "data"))
    _data.mkdir(parents=True, exist_ok=True)
    _db = sqlite3.connect(_data / "bot.db", check_same_thread=False)
    _db.execute(
        "CREATE TABLE IF NOT EXISTS users("
        "tg_id INTEGER PRIMARY KEY, token TEXT NOT NULL, login TEXT)"
    )
    _db.commit()

    def _exec(sql, args=(), fetch=False):
        cur = _db.execute(sql, args)
        row = cur.fetchone() if fetch else None
        _db.commit()
        return row

    _UPSERT = (
        "INSERT INTO users(tg_id, token, login) VALUES(?,?,?) "
        "ON CONFLICT(tg_id) DO UPDATE SET token=excluded.token, login=excluded.login"
    )
    _SEL_TOKEN = "SELECT token FROM users WHERE tg_id=?"
    _SEL_LOGIN = "SELECT login FROM users WHERE tg_id=?"
    _DEL = "DELETE FROM users WHERE tg_id=?"


def save_token(tg_id: int, token: str, login: str) -> None:
    _exec(_UPSERT, (tg_id, _fernet.encrypt(token.encode()).decode(), login))


def get_token(tg_id: int) -> str | None:
    row = _exec(_SEL_TOKEN, (tg_id,), fetch=True)
    if not row:
        return None
    try:
        return _fernet.decrypt(row[0].encode()).decode()
    except InvalidToken:  # ENCRYPTION_KEY changed -> treat as logged out
        return None


def get_login(tg_id: int) -> str | None:
    row = _exec(_SEL_LOGIN, (tg_id,), fetch=True)
    return row[0] if row else None


def delete_token(tg_id: int) -> None:
    _exec(_DEL, (tg_id,))
