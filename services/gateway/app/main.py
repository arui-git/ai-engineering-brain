"""Single public MCP Gateway with namespaced remote-tool aggregation."""
from __future__ import annotations

import contextvars
import os
from contextlib import asynccontextmanager

import hashlib
import httpx
from datetime import datetime, timezone
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastmcp import FastMCP
from fastmcp.server.providers.proxy import FastMCPProxy
from fastmcp.client.transports import StreamableHttpTransport
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get("DATABASE_URL", "")
MCP_KEY_ENV_COMPAT = os.environ.get("MCP_KEY_ENV_COMPAT", "1").lower() in {"1", "true", "yes"}

ROUTES = {
    "kb": os.environ.get("KB_MCP_URL", "http://kb-mcp:8100") + "/mcp",
    "code": os.environ.get("CODE_MCP_URL", "http://code-mcp:8101") + "/mcp",
    "mem": os.environ.get("MEM_MCP_URL", "http://mem-mcp:8102") + "/mcp",
}
_user_id: contextvars.ContextVar[str] = contextvars.ContextVar("gateway_user_id", default="")


def load_keys() -> dict[str, str]:
    raw = os.environ.get("API_KEYS", "")
    pairs = {}
    for item in raw.split(","):
        item = item.strip()
        if ":" in item:
            key, user_id = item.split(":", 1)
            if key.strip() and user_id.strip():
                pairs[key.strip()] = user_id.strip()
    return pairs


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def authenticate_database_key(token: str) -> str | None:
    if not DATABASE_URL:
        return None
    try:
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT k.id,k.user_id,k.expires_at,k.revoked_at,k.is_active,u.is_active AS user_active "
                "FROM mcp_api_keys k JOIN admin_users u ON u.id=k.user_id WHERE k.key_fingerprint=%s",
                (_digest(token),),
            ).fetchone()
            if not row:
                return None
            now = datetime.now(timezone.utc)
            if not row["is_active"] or not row["user_active"] or row["revoked_at"] is not None or (row["expires_at"] and row["expires_at"] <= now):
                return None
            conn.execute("UPDATE mcp_api_keys SET last_used_at=now() WHERE id=%s", (row["id"],))
            conn.commit()
            return str(row["user_id"])
    except Exception:
        return None


def authenticate(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    token = token.strip()
    user_id = authenticate_database_key(token)
    if user_id:
        return user_id
    if MCP_KEY_ENV_COMPAT:
        return load_keys().get(token)
    return None


def upstream_proxy(service: str):
    async def client_factory():
        user_id = _user_id.get()
        transport = StreamableHttpTransport(
            ROUTES[service],
            headers={"x-user-id": user_id},
        )
        from fastmcp import Client
        return Client(transport)

    return FastMCPProxy(client_factory=client_factory, name=f"aeb-{service}-proxy")


aggregate = FastMCP("aeb-gateway")
for _service in ROUTES:
    aggregate.mount(upstream_proxy(_service), namespace=_service)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10.0)):
        yield


http_app = aggregate.http_app(path="/mcp", transport="streamable-http")
app = FastAPI(title="aeb-gateway", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"ok": True, "mcp": "/mcp", "services": sorted(ROUTES)}


@app.middleware("http")
async def gateway_auth(request: Request, call_next):
    if request.url.path == "/healthz" or not request.url.path.startswith("/mcp"):
        return await call_next(request)
    user_id = authenticate(request)
    if not user_id:
        return JSONResponse({"error": "invalid or missing API key"}, status_code=401)
    token = _user_id.set(user_id)
    try:
        return await call_next(request)
    finally:
        _user_id.reset(token)


app.mount("/mcp", http_app)
