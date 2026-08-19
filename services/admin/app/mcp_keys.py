"""Database-backed MCP access keys."""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from psycopg.rows import dict_row

DATABASE_URL = __import__("os").environ.get("DATABASE_URL", "")
KEY_ENCRYPTION_KEY = __import__("os").environ.get("MCP_KEY_ENCRYPTION_KEY", "")
KEY_PREFIX = "aeb_live_"

DDL = """
CREATE TABLE IF NOT EXISTS mcp_api_keys(
 id UUID PRIMARY KEY,
 user_id UUID NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
 name TEXT NOT NULL,
 key_prefix TEXT NOT NULL,
 key_fingerprint TEXT UNIQUE NOT NULL,
 key_hash TEXT NOT NULL,
 is_active BOOLEAN NOT NULL DEFAULT TRUE,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 last_used_at TIMESTAMPTZ,
 expires_at TIMESTAMPTZ,
 encrypted_at TIMESTAMPTZ,
 encrypted_key TEXT,
 revoked_at TIMESTAMPTZ
);
ALTER TABLE mcp_api_keys ADD COLUMN IF NOT EXISTS encrypted_at TIMESTAMPTZ;
ALTER TABLE mcp_api_keys ADD COLUMN IF NOT EXISTS encrypted_key TEXT;
CREATE INDEX IF NOT EXISTS mcp_api_keys_user_idx ON mcp_api_keys(user_id);
CREATE INDEX IF NOT EXISTS mcp_api_keys_active_idx ON mcp_api_keys(is_active, revoked_at, expires_at);
"""


def _fernet() -> Fernet:
    if not KEY_ENCRYPTION_KEY:
        raise RuntimeError("MCP_KEY_ENCRYPTION_KEY 未配置")
    try:
        return Fernet(KEY_ENCRYPTION_KEY.encode())
    except Exception as exc:
        raise RuntimeError("MCP_KEY_ENCRYPTION_KEY 格式无效") from exc


def init_db() -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(DDL)
        conn.commit()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parse_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(400, {"code": "invalid_key_id", "message": "MCP Key ID 无效"}) from exc


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _public(row: dict, include_owner: bool = False) -> dict:
    result = {
        "id": str(row["id"]),
        "name": row["name"],
        "key_prefix": row["key_prefix"],
        "key": _fernet().decrypt(row["encrypted_key"].encode()).decode() if row.get("encrypted_key") else None,
        "is_active": row["is_active"] and row["revoked_at"] is None and (row["expires_at"] is None or row["expires_at"] > datetime.now(timezone.utc)),
        "created_at": _iso(row["created_at"]),
        "last_used_at": _iso(row["last_used_at"]),
        "expires_at": _iso(row["expires_at"]),
    }
    if include_owner:
        result.update({"user_id": str(row["user_id"]), "username": row["username"]})
    return result


def create_key(user_id, name: str, expires_in_days=None) -> dict:
    name = str(name or "").strip()
    if not 1 <= len(name) <= 80:
        raise HTTPException(422, {"code": "invalid_key_name", "message": "Key 名称长度必须为 1 至 80 个字符"})
    expires_at = None
    if expires_in_days not in (None, ""):
        try:
            days = int(expires_in_days)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, {"code": "invalid_expiry", "message": "有效期必须是整数天数"}) from exc
        if not 1 <= days <= 3650:
            raise HTTPException(422, {"code": "invalid_expiry", "message": "有效期必须为 1 至 3650 天"})
        expires_at = datetime.now(timezone.utc) + timedelta(days=days)
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    row_id = uuid.uuid4()
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute(
            "INSERT INTO mcp_api_keys(id,user_id,name,key_prefix,key_fingerprint,key_hash,expires_at,encrypted_at,encrypted_key) VALUES(%s,%s,%s,%s,%s,%s,%s,now(),%s) RETURNING *",
            (row_id, user_id, name, raw[: len(KEY_PREFIX) + 8], _digest(raw), _digest(raw), expires_at, _fernet().encrypt(raw.encode()).decode()),
        ).fetchone()
        conn.execute("INSERT INTO admin_audit_events(user_id,event,success) VALUES(%s,%s,%s)", (user_id, "mcp_key_created", True))
        conn.commit()
    return {"key": raw, **_public(dict(row))}


def list_keys(user_id=None, include_owner=False) -> list[dict]:
    query = "SELECT k.*, u.username FROM mcp_api_keys k JOIN admin_users u ON u.id=k.user_id WHERE k.is_active AND k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at > now())"
    args = ()
    if user_id is not None:
        query += " AND k.user_id=%s"
        args = (user_id,)
    query += " ORDER BY k.created_at DESC"
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        rows = conn.execute(query, args).fetchall()
    return [_public(dict(row), include_owner) for row in rows]


def revoke_key(actor_id, key_id: str, owner_id=None) -> None:
    parsed = _parse_id(key_id)
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute("SELECT * FROM mcp_api_keys WHERE id=%s FOR UPDATE", (parsed,)).fetchone()
        if not row:
            raise HTTPException(404, {"code": "key_not_found", "message": "MCP Key 不存在"})
        if owner_id is not None and row["user_id"] != owner_id:
            raise HTTPException(404, {"code": "key_not_found", "message": "MCP Key 不存在"})
        conn.execute("UPDATE mcp_api_keys SET is_active=FALSE,revoked_at=now() WHERE id=%s", (parsed,))
        conn.execute("INSERT INTO admin_audit_events(user_id,event,success) VALUES(%s,%s,%s)", (actor_id, "mcp_key_revoked", True))
        conn.commit()


def authenticate_key(raw_key: str):
    if not raw_key:
        return None
    fingerprint = _digest(raw_key)
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT k.id,k.user_id,k.key_hash,k.expires_at,k.revoked_at,k.is_active,u.username,u.is_active AS user_active FROM mcp_api_keys k JOIN admin_users u ON u.id=k.user_id WHERE k.key_fingerprint=%s",
            (fingerprint,),
        ).fetchone()
        if not row:
            return None
        now = datetime.now(timezone.utc)
        if not row["is_active"] or not row["user_active"] or row["revoked_at"] is not None or (row["expires_at"] and row["expires_at"] <= now):
            return None
        conn.execute("UPDATE mcp_api_keys SET last_used_at=now() WHERE id=%s", (row["id"],))
        conn.commit()
        return {"user_id": str(row["user_id"]), "username": row["username"]}
