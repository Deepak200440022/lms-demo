"""auth-svc — registration, login, JWT issuing, profile (default language)."""
import hashlib
import os
import re
import sqlite3
import time

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from common import config, db, security

DB_PATH = os.environ.get("DB_PATH", "/data/auth.db")
app = FastAPI(title="securelearn-auth", docs_url=None, redoc_url=None)
db.install_serialization_middleware(app)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def conn() -> sqlite3.Connection:
    return db.connect(DB_PATH)


def init_db():
    c = conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      email TEXT UNIQUE NOT NULL,
      pw_hash TEXT NOT NULL,
      full_name TEXT DEFAULT '',
      default_lang TEXT DEFAULT 'en',
      created_at REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS refresh_tokens (
      token_hash TEXT PRIMARY KEY,
      user_id INTEGER NOT NULL,
      expires_at REAL NOT NULL,
      revoked INTEGER DEFAULT 0
    );
    """)
    # seed demo learner
    row = c.execute("SELECT id FROM users WHERE email=?", ("demo@securelearn.local",)).fetchone()
    if not row:
        c.execute(
            "INSERT INTO users (email, pw_hash, full_name, default_lang, created_at) VALUES (?,?,?,?,?)",
            ("demo@securelearn.local", security.hash_password("Demo@12345"),
             "Demo Learner", "en", time.time()))
    c.commit()
    c.close()


init_db()


class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=120)
    default_lang: str = "en"


class LoginIn(BaseModel):
    email: str
    password: str


class ProfileIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    default_lang: str | None = None


def _token_row(c: sqlite3.Connection, token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _issue_pair(c: sqlite3.Connection, user: dict) -> dict:
    access = security.issue_access(user)
    refresh = security.issue_refresh(user["id"])
    c.execute("INSERT INTO refresh_tokens (token_hash, user_id, expires_at) VALUES (?,?,?)",
              (_token_row(c, refresh), user["id"], time.time() + config.REFRESH_TOKEN_TTL))
    c.commit()
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "user": {"id": user["id"], "email": user["email"],
                 "full_name": user["full_name"], "default_lang": user["default_lang"]},
    }


def _public(user_row) -> dict:
    return {"id": user_row["id"], "email": user_row["email"],
            "full_name": user_row["full_name"], "default_lang": user_row["default_lang"]}


@app.post("/register")
def register(body: RegisterIn):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "invalid email")
    if body.default_lang not in config.LANGS:
        raise HTTPException(400, "unsupported language")
    c = conn()
    try:
        c.execute("INSERT INTO users (email, pw_hash, full_name, default_lang, created_at) VALUES (?,?,?,?,?)",
                  (email, security.hash_password(body.password), body.full_name.strip(),
                   body.default_lang, time.time()))
        c.commit()
        row = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    except sqlite3.IntegrityError:
        c.close()
        raise HTTPException(409, "email already registered")
    out = _issue_pair(c, dict(row))
    c.close()
    return out


@app.post("/login")
def login(body: LoginIn):
    c = conn()
    row = c.execute("SELECT * FROM users WHERE email=?", (body.email.strip().lower(),)).fetchone()
    if not row or not security.verify_password(body.password, row["pw_hash"]):
        c.close()
        raise HTTPException(401, "invalid credentials")
    out = _issue_pair(c, dict(row))
    c.close()
    return out


@app.post("/refresh")
def refresh(body: dict):
    token = body.get("refresh_token", "")
    c = conn()
    th = _token_row(c, token)
    row = c.execute("SELECT * FROM refresh_tokens WHERE token_hash=?", (th,)).fetchone()
    if not row or row["revoked"] or row["expires_at"] < time.time():
        c.close()
        raise HTTPException(401, "invalid refresh token")
    # rotation: revoke the used token, issue a fresh pair
    c.execute("UPDATE refresh_tokens SET revoked=1 WHERE token_hash=?", (th,))
    c.commit()
    user = c.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
    if not user:
        c.close()
        raise HTTPException(401, "user not found")
    out = _issue_pair(c, dict(user))
    c.close()
    return out


@app.get("/me")
def me(user: dict = Depends(security.current_user)):
    c = conn()
    row = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    c.close()
    if not row:
        raise HTTPException(404, "user not found")
    return _public(row)


@app.put("/me")
def update_me(body: ProfileIn, user: dict = Depends(security.current_user)):
    if body.default_lang is not None and body.default_lang not in config.LANGS:
        raise HTTPException(400, "unsupported language")
    c = conn()
    if body.full_name is not None:
        c.execute("UPDATE users SET full_name=? WHERE id=?", (body.full_name.strip(), user["id"]))
    if body.default_lang is not None:
        c.execute("UPDATE users SET default_lang=? WHERE id=?", (body.default_lang, user["id"]))
    c.commit()
    row = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    c.close()
    return _public(row)


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "auth"}