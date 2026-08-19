"""Database-backed Admin accounts, sessions, CSRF and RBAC."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

import psycopg
from argon2 import PasswordHasher
from fastapi import HTTPException, Request, Response
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
ADMIN_KEY_COMPAT = os.environ.get("ADMIN_KEY_COMPAT", "1").lower() in {"1", "true", "yes"}
SESSION_COOKIE = "aeb_admin_session"
CSRF_COOKIE = "aeb_admin_csrf"
SESSION_TTL = int(os.environ.get("ADMIN_SESSION_TTL_SECONDS", "28800"))
SESSION_IDLE = int(os.environ.get("ADMIN_SESSION_IDLE_SECONDS", "1800"))
COOKIE_SECURE = os.environ.get("ADMIN_COOKIE_SECURE", "0").lower() in {"1", "true", "yes"}
LOGIN_MAX_FAILURES = int(os.environ.get("ADMIN_LOGIN_MAX_FAILURES", "5"))
LOCKOUT_SECONDS = int(os.environ.get("ADMIN_LOCKOUT_SECONDS", "900"))
ph = PasswordHasher()

DDL = """
CREATE TABLE IF NOT EXISTS admin_users(
 id UUID PRIMARY KEY,
 username TEXT UNIQUE NOT NULL,
 password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','operator','read-only')),
 is_active BOOLEAN NOT NULL DEFAULT TRUE,
 failed_attempts INTEGER NOT NULL DEFAULT 0,
 locked_until TIMESTAMPTZ,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS admin_sessions(
 id UUID PRIMARY KEY,
 user_id UUID NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
 token_hash TEXT UNIQUE NOT NULL,
 csrf_token_hash TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 expires_at TIMESTAMPTZ NOT NULL,
 last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 revoked_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS admin_audit_events(
 id BIGSERIAL PRIMARY KEY,
 user_id UUID REFERENCES admin_users(id) ON DELETE SET NULL,
 event TEXT NOT NULL,
 success BOOLEAN NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS admin_sessions_user_idx ON admin_sessions(user_id);
CREATE INDEX IF NOT EXISTS admin_sessions_expiry_idx ON admin_sessions(expires_at);
"""


def init_auth_db() -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(DDL)
        conn.commit()
    from app.mcp_keys import init_db as init_mcp_keys
    init_mcp_keys()
    bootstrap_user = os.environ.get("ADMIN_BOOTSTRAP_USER", "admin").strip() or "admin"
    bootstrap_password = os.environ.get("ADMIN_BOOTSTRAP_PASSWORD", "").strip()
    bootstrap_enabled = os.environ.get("ADMIN_BOOTSTRAP_ENABLED", "1").lower() in {"1", "true", "yes"}
    if bootstrap_enabled and bootstrap_password:
        with psycopg.connect(DATABASE_URL) as conn:
            count = conn.execute("SELECT count(*) FROM admin_users").fetchone()[0]
        if count == 0:
            create_user(bootstrap_user, bootstrap_password, "admin")



def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _public(row: dict) -> dict:
    return {"id": str(row["id"]), "username": row["username"], "role": row["role"]}


def audit(user_id, event: str, success: bool) -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("INSERT INTO admin_audit_events(user_id,event,success) VALUES(%s,%s,%s)", (user_id, event, success))
        conn.commit()


def _set_session(response: Response, user_id) -> dict:
    raw = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    now = _now()
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            "INSERT INTO admin_sessions(id,user_id,token_hash,csrf_token_hash,expires_at) VALUES(gen_random_uuid(),%s,%s,%s,%s)",
            (user_id, _digest(raw), _digest(csrf), now + timedelta(seconds=SESSION_TTL)),
        )
        conn.commit()
    response.set_cookie(SESSION_COOKIE, raw, httponly=True, secure=COOKIE_SECURE, samesite="lax", path="/", max_age=SESSION_TTL)
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=COOKIE_SECURE, samesite="lax", path="/", max_age=SESSION_TTL)
    return csrf


def login(response: Response, username: str, password: str) -> dict:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute("SELECT * FROM admin_users WHERE username=%s", (username,)).fetchone()
        if not row:
            audit(None, "login_failed", False)
            raise HTTPException(401, {"code": "invalid_credentials", "message": "用户名或密码错误"})
        row = dict(row)
        now = _now()
        if not row["is_active"] or (row["locked_until"] and row["locked_until"] > now):
            audit(row["id"], "login_locked", False)
            raise HTTPException(429, {"code": "account_locked", "message": "账户暂时不可用"})
        try:
            ph.verify(row["password_hash"], password)
        except Exception:
            attempts = row["failed_attempts"] + 1
            locked = now + timedelta(seconds=LOCKOUT_SECONDS) if attempts >= LOGIN_MAX_FAILURES else None
            conn.execute("UPDATE admin_users SET failed_attempts=%s,locked_until=%s,updated_at=now() WHERE id=%s", (0 if locked else attempts, locked, row["id"]))
            conn.commit()
            audit(row["id"], "login_failed", False)
            raise HTTPException(401, {"code": "invalid_credentials", "message": "用户名或密码错误"})
        conn.execute("UPDATE admin_users SET failed_attempts=0,locked_until=NULL,updated_at=now() WHERE id=%s", (row["id"],))
        conn.commit()
    csrf = _set_session(response, row["id"])
    audit(row["id"], "login_success", True)
    return {"authenticated": True, "user": _public(row), "csrf_token": csrf}


def current_user(request: Request) -> dict | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        now = _now()
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT s.csrf_token_hash, s.id AS session_id, u.* FROM admin_sessions s JOIN admin_users u ON u.id=s.user_id WHERE s.token_hash=%s AND s.revoked_at IS NULL AND s.expires_at>%s AND s.last_seen_at>%s",
                (_digest(raw), now, now - timedelta(seconds=SESSION_IDLE)),
            ).fetchone()
            if row:
                conn.execute("UPDATE admin_sessions SET last_seen_at=now() WHERE id=%s", (row["session_id"],))
                conn.commit()
        if row and row["is_active"]:
            return dict(row)
    if ADMIN_KEY_COMPAT and ADMIN_KEY and hmac.compare_digest(request.headers.get("X-Admin-Key", ""), ADMIN_KEY):
        return {"id": None, "username": "legacy-admin", "role": "admin", "legacy": True}
    return None


def issue_csrf(request: Request, response: Response, user: dict) -> str | None:
    if user.get("legacy"):
        return None
    raw_session = request.cookies.get(SESSION_COOKIE)
    if not raw_session:
        return None
    token = secrets.token_urlsafe(32)
    with psycopg.connect(DATABASE_URL) as conn:
        updated = conn.execute(
            "UPDATE admin_sessions SET csrf_token_hash=%s WHERE token_hash=%s AND revoked_at IS NULL RETURNING id",
            (_digest(token), _digest(raw_session)),
        ).fetchone()
        conn.commit()
    return token if updated else None


def require_user(request: Request, roles: set[str] | None = None) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, {"code": "unauthenticated", "message": "请先登录"})
    if roles and user["role"] not in roles:
        raise HTTPException(403, {"code": "forbidden", "message": "没有执行此操作的权限"})
    return user


def require_csrf(request: Request, user: dict) -> None:
    if user.get("legacy"):
        return
    supplied = request.headers.get("X-CSRF-Token", "")
    raw = request.cookies.get(SESSION_COOKIE)
    if not supplied or not raw:
        raise HTTPException(403, {"code": "csrf_required", "message": "缺少 CSRF token"})
    with psycopg.connect(DATABASE_URL) as conn:
        row = conn.execute("SELECT csrf_token_hash FROM admin_sessions WHERE token_hash=%s AND revoked_at IS NULL", (_digest(raw),)).fetchone()
    if not row or not hmac.compare_digest(row[0], _digest(supplied)):
        raise HTTPException(403, {"code": "csrf_invalid", "message": "CSRF token 无效"})


def logout(request: Request, response: Response) -> None:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        with psycopg.connect(DATABASE_URL) as conn:
            conn.execute("UPDATE admin_sessions SET revoked_at=now() WHERE token_hash=%s", (_digest(raw),))
            conn.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def create_user(username: str, password: str, role: str = "operator") -> dict:
    if role not in {"admin", "operator", "read-only"} or len(username) < 3 or len(password) < 10:
        raise HTTPException(422, {"code": "invalid_input", "message": "用户名、密码或角色不符合要求"})
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        try:
            row = conn.execute("INSERT INTO admin_users(id,username,password_hash,role) VALUES(gen_random_uuid(),%s,%s,%s) RETURNING *", (username, ph.hash(password), role)).fetchone()
            conn.commit()
        except psycopg.errors.UniqueViolation as exc:
            conn.rollback()
            raise HTTPException(409, {"code": "username_exists", "message": "用户名已存在"}) from exc
    return _public(dict(row))


def list_users() -> list[dict]:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        rows = conn.execute("SELECT id,username,role,is_active,created_at,updated_at FROM admin_users ORDER BY created_at").fetchall()
    return [{**_public(dict(row)), "is_active": row["is_active"], "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat()} for row in rows]


def _parse_user_id(value: str):
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(400, {"code": "invalid_user_id", "message": "账户 ID 无效"}) from exc


def _ensure_admin_survives(conn, target_id) -> None:
    remaining = conn.execute(
        "SELECT count(*) FROM admin_users WHERE role='admin' AND is_active AND id<>%s",
        (target_id,),
    ).fetchone()[0]
    if remaining < 1:
        raise HTTPException(409, {"code": "last_active_admin", "message": "不能移除最后一个启用中的管理员"})


def update_user(actor: dict, user_id: str, changes: dict) -> dict:
    target_id = _parse_user_id(user_id)
    if actor.get("id") == target_id:
        raise HTTPException(409, {"code": "self_modify_forbidden", "message": "不能停用或删除当前登录账户"})
    if not isinstance(changes, dict) or set(changes) - {"is_active", "role"}:
        raise HTTPException(422, {"code": "invalid_input", "message": "只允许修改账户状态或角色"})
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute("SELECT * FROM admin_users WHERE id=%s FOR UPDATE", (target_id,)).fetchone()
        if not row:
            raise HTTPException(404, {"code": "user_not_found", "message": "账户不存在"})
        row = dict(row)
        if "role" in changes and changes["role"] not in {"admin", "operator", "read-only"}:
            raise HTTPException(422, {"code": "invalid_role", "message": "账户角色无效"})
        is_active = row["is_active"] if "is_active" not in changes else bool(changes["is_active"])
        role = row["role"] if "role" not in changes else changes["role"]
        if row["role"] == "admin" and row["is_active"] and (not is_active or role != "admin"):
            _ensure_admin_survives(conn, target_id)
        updated = conn.execute(
            "UPDATE admin_users SET is_active=%s, role=%s, updated_at=now() WHERE id=%s RETURNING id,username,role,is_active,created_at,updated_at",
            (is_active, role, target_id),
        ).fetchone()
        if not is_active or role != row["role"]:
            conn.execute("UPDATE admin_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (target_id,))
        conn.execute("INSERT INTO admin_audit_events(user_id,event,success) VALUES(%s,%s,%s)", (actor.get("id"), "user_updated", True))
        conn.commit()
    return {**_public(dict(updated)), "is_active": updated["is_active"], "created_at": updated["created_at"].isoformat(), "updated_at": updated["updated_at"].isoformat()}


def delete_user(actor: dict, user_id: str) -> None:
    target_id = _parse_user_id(user_id)
    if actor.get("id") == target_id:
        raise HTTPException(409, {"code": "self_delete_forbidden", "message": "不能删除当前登录账户"})
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute("SELECT * FROM admin_users WHERE id=%s FOR UPDATE", (target_id,)).fetchone()
        if not row:
            raise HTTPException(404, {"code": "user_not_found", "message": "账户不存在"})
        row = dict(row)
        if row["role"] == "admin" and row["is_active"]:
            _ensure_admin_survives(conn, target_id)
        conn.execute("DELETE FROM admin_users WHERE id=%s", (target_id,))
        conn.execute("INSERT INTO admin_audit_events(user_id,event,success) VALUES(%s,%s,%s)", (actor.get("id"), "user_deleted", True))
        conn.commit()


def bootstrap(username: str, password: str, response: Response) -> dict:
    with psycopg.connect(DATABASE_URL) as conn:
        count = conn.execute("SELECT count(*) FROM admin_users").fetchone()[0]
    if count:
        raise HTTPException(409, {"code": "bootstrap_already_completed", "message": "账户初始化已完成"})
    user = create_user(username, password, "admin")
    with psycopg.connect(DATABASE_URL) as conn:
        row = conn.execute("SELECT id FROM admin_users WHERE username=%s", (username,)).fetchone()
    csrf = _set_session(response, row[0])
    return {"authenticated": True, "user": user, "csrf_token": csrf}
