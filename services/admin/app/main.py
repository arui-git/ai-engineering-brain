"""Admin 管理页面与文档导入 API。"""
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, Header, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from app.auth import (
    bootstrap as bootstrap_account,
    create_user,
    current_user,
    delete_user,
    init_auth_db,
    list_users,
    login,
    logout,
    require_csrf,
    require_user,
    update_user,
)
from app.documents import (
    ALLOWED_EXTENSIONS,
    MAX_UPLOAD_BYTES,
    check_key,
    delete_document,
    get_kb_status,
    list_document_metadata,
    reingest_document,
    save_upload,
)
from app.mcp_keys import create_key, list_keys, revoke_key

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="aeb-admin", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.on_event("startup")
async def startup():
    init_auth_db()


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"page": "home"})


@app.get("/accounts", response_class=HTMLResponse)
async def accounts_page(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"page": "accounts"})


@app.get("/mcp-keys", response_class=HTMLResponse)
async def mcp_keys_page(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"page": "mcp-keys"})


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.post("/api/auth/login")
async def auth_login(payload: dict, response: Response):
    return login(response, str(payload.get("username", "")), str(payload.get("password", "")))


@app.get("/api/auth/session")
async def auth_session(request: Request, response: Response):
    user = require_user(request)
    csrf_token = user.get("csrf_token")
    if not csrf_token and not user.get("legacy"):
        from app.auth import issue_csrf
        csrf_token = issue_csrf(request, response, user)
    return {"authenticated": True, "user": {"id": str(user["id"]), "username": user["username"], "role": user["role"]}, "csrf_token": csrf_token, "csrf_required": not user.get("legacy")}


@app.post("/api/auth/bootstrap")
async def auth_bootstrap(payload: dict, response: Response):
    return bootstrap_account(str(payload.get("username", "")), str(payload.get("password", "")), response)


@app.post("/api/auth/logout")
async def auth_logout(request: Request, response: Response):
    user = require_user(request)
    require_csrf(request, user)
    logout(request, response)
    return Response(status_code=204)


@app.get("/api/admin-users")
async def users_list(request: Request):
    require_user(request, {"admin"})
    return {"users": list_users()}


@app.post("/api/admin-users", status_code=201)
async def users_create(payload: dict, request: Request):
    user = require_user(request, {"admin"})
    require_csrf(request, user)
    return create_user(str(payload.get("username", "")), str(payload.get("password", "")), str(payload.get("role", "operator")))


@app.patch("/api/admin-users/{user_id}")
async def users_update(user_id: str, payload: dict, request: Request):
    actor = require_user(request, {"admin"})
    require_csrf(request, actor)
    return update_user(actor, user_id, payload)


@app.delete("/api/admin-users/{user_id}", status_code=204)
async def users_delete(user_id: str, request: Request):
    actor = require_user(request, {"admin"})
    require_csrf(request, actor)
    delete_user(actor, user_id)
    return Response(status_code=204)


@app.post("/api/mcp-keys", status_code=201)
async def mcp_keys_create(payload: dict, request: Request):
    user = require_user(request)
    require_csrf(request, user)
    return create_key(user["id"], payload.get("name"), payload.get("expires_in_days"))


@app.get("/api/mcp-keys")
async def mcp_keys_list(request: Request):
    user = require_user(request)
    return {"keys": list_keys(user["id"])}


@app.delete("/api/mcp-keys/{key_id}", status_code=204)
async def mcp_keys_revoke(key_id: str, request: Request):
    user = require_user(request)
    require_csrf(request, user)
    revoke_key(user["id"], key_id, owner_id=user["id"])
    return Response(status_code=204)


@app.get("/api/admin/mcp-keys")
async def admin_mcp_keys_list(request: Request):
    user = require_user(request, {"admin"})
    return {"keys": list_keys(include_owner=True)}


@app.delete("/api/admin/mcp-keys/{key_id}", status_code=204)
async def admin_mcp_keys_revoke(key_id: str, request: Request):
    user = require_user(request, {"admin"})
    require_csrf(request, user)
    revoke_key(user["id"], key_id)
    return Response(status_code=204)


@app.get("/api/session")
async def legacy_session(request: Request):
    user = require_user(request)
    return {"authenticated": True, "user": {"id": str(user["id"]), "username": user["username"], "role": user["role"]}}


@app.get("/api/import-config")
async def import_config(request: Request):
    require_user(request)
    return {
        "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "max_upload_mb": round(MAX_UPLOAD_BYTES / 1024 / 1024),
        "multiple": True,
    }


@app.get("/api/documents")
async def api_documents(request: Request):
    require_user(request)
    return list_document_metadata()


@app.post("/api/documents/upload", status_code=202)
async def api_upload(
    file: UploadFile = File(...),
    replace: bool = Form(False),
    request: Request = None,
):
    user = require_user(request, {"admin", "operator"})
    require_csrf(request, user)
    return await save_upload(file, replace)


@app.post("/api/documents/reingest", status_code=202)
async def api_reingest(payload: dict, request: Request):
    user = require_user(request, {"admin", "operator"})
    require_csrf(request, user)
    return reingest_document(payload.get("filename") if isinstance(payload, dict) else None)


@app.delete("/api/documents/{doc_id}")
async def api_delete_document(doc_id: str, payload: dict, request: Request):
    user = require_user(request, {"admin", "operator"})
    require_csrf(request, user)
    if not isinstance(payload, dict):
        payload = {}
    return delete_document(doc_id, payload)
@app.get("/api/kb/status")
async def api_kb_status(request: Request):
    require_user(request)
    return get_kb_status()


# 兼容旧调用方；新页面统一使用 /api/*。
@app.post("/docs/upload", status_code=202)
async def legacy_upload(
    file: UploadFile = File(...), x_admin_key: str | None = Header(None)
):
    check_key(x_admin_key)
    return await save_upload(file, replace=True)


@app.get("/documents")
async def legacy_documents(x_admin_key: str | None = Header(None)):
    check_key(x_admin_key)
    return [item["filename"] for item in list_document_metadata()["documents"]]
