"""Credentials and revocable local browser sessions."""

from contextlib import closing, contextmanager
from hashlib import scrypt, sha256
import re
from secrets import compare_digest, token_bytes, token_urlsafe
import sqlite3
from time import monotonic, time
from uuid import uuid4

from .profiles import short_text

ADMIN = "00000000000000000000000000000001"
SESSION_SECONDS = 12 * 60 * 60
LOGIN_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    password BLOB, salt BLOB, recovery TEXT, preferences TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS session_account ON sessions(account);
"""


def digest(value):
    return sha256(value.encode()).hexdigest()


def password_hash(password, salt):
    return scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024)


class Accounts:
    def __init__(self, home):
        self.path = home / "accounts.sqlite3"
        self.setup = None
        self.failures = []
        self.dummy_salt = token_bytes(16)
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO accounts(id,login,name) VALUES (?,'admin','admin')", (ADMIN,))
            db.execute("DELETE FROM sessions WHERE expires<=?", (time(),))

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            yield db

    def setup_code(self):
        with self.connect() as db:
            if db.execute("SELECT password FROM accounts WHERE id=?", (ADMIN,)).fetchone()[0] is None:
                code = token_urlsafe(24)
                self.setup = digest(code)
                return code
        raise ValueError("admin 已初始化。")

    def by_session(self, cookie):
        if not cookie or len(cookie) > 100:
            return None
        with self.connect() as db:
            row = db.execute("""SELECT a.id,a.login,a.name,a.preferences,s.id AS session
                FROM sessions s JOIN accounts a ON a.id=s.account
                WHERE s.id=? AND s.expires>?""", (digest(cookie), time())).fetchone()
        return dict(row) if row else None

    def revoke(self, session):
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE id=?", (session,))

    def change(self, action, data, current):
        if action == "name":
            name = short_text(data.get("name"), "显示名")
            with self.connect() as db:
                db.execute("UPDATE accounts SET name=? WHERE id=?", (name, current["id"]))
            return {"name": name}, None
        login = str(data.get("login", "")).strip().lower()
        password = data.get("password")
        if not LOGIN_NAME.fullmatch(login):
            raise ValueError("登录名须为 3–32 位字母、数字、点、下划线或连字符。")
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            raise ValueError("密码长度无效。")
        if action != "login" and len(password) < 8:
            raise ValueError("请使用至少 8 个字符的密码。")
        now = monotonic()
        self.failures = [attempt for attempt in self.failures if now - attempt < 60]
        if len(self.failures) >= 10:
            raise ValueError("尝试次数过多，请一分钟后再试。")
        recovery = None
        with self.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE login=?", (login,)).fetchone()
            if action == "login":
                computed = password_hash(password, (row and row["salt"]) or self.dummy_salt)
                if not row or not row["password"] or not compare_digest(computed, row["password"]):
                    self.failures.append(now)
                    raise ValueError("登录名或密码无效。")
            elif action in {"register", "setup", "recover"}:
                supplied = digest(str(data.get("code", "")).strip())
                valid = (
                    (action == "register" and row is None)
                    or (action == "setup" and login == "admin" and row["password"] is None
                        and self.setup and compare_digest(self.setup, supplied))
                    or (action == "recover" and row and row["recovery"] and compare_digest(row["recovery"], supplied))
                )
                if not valid:
                    self.failures.append(now)
                    raise ValueError("登录名已使用，或初始化码／恢复码无效。")
                recovery, salt = token_urlsafe(24), token_bytes(16)
                hashed = password_hash(password, salt)
                if action == "register":
                    name = short_text(data.get("name") or login, "显示名")
                    db.execute("INSERT INTO accounts(id,login,name,password,salt,recovery) VALUES (?,?,?,?,?,?)",
                               (uuid4().hex, login, name, hashed, salt, digest(recovery)))
                else:
                    db.execute("UPDATE accounts SET password=?,salt=?,recovery=? WHERE id=?",
                               (hashed, salt, digest(recovery), row["id"]))
                    db.execute("DELETE FROM sessions WHERE account=?", (row["id"],))
                row = db.execute("SELECT * FROM accounts WHERE login=?", (login,)).fetchone()
            else:
                raise LookupError("找不到账户操作。")
            cookie = token_urlsafe(32)
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(cookie), row["id"], time() + SESSION_SECONDS))
        if action == "setup":
            self.setup = None
        return {"recovery": recovery, "account": {"id": row["id"], "login": login, "name": row["name"]}}, cookie
