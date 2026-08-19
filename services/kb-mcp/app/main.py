"""kb-mcp: 知识库 MCP 服务入口。"""
import threading
from pathlib import Path

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from config import DOCS_DIR, RERANKER_PREWARM
from ingest import ingest_file
from logging_config import configure_logging
from models import get_reranker_status, start_reranker_prewarm
from retrieve import hybrid_search
from store import (
    DocumentNotFoundError,
    DocumentPreconditionError,
    begin_delete,
    delete_doc_points,
    ensure_collection,
    fail_delete,
    finish_delete,
    get_qdrant,
    get_schema_status,
    init_db,
)
from store import list_documents as store_list_documents

configure_logging()
mcp = FastMCP("aeb-knowledge-base")


@mcp.tool()
def search(query: str, top_k: int = 5) -> list[dict]:
    """在内部知识库中混合检索 (dense+sparse 融合 + 可选重排)。"""
    return hybrid_search(query, top_k)


@mcp.tool()
def list_documents() -> list[dict]:
    """列出知识库中已导入的文档及其摄入状态。"""
    return store_list_documents()


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


@mcp.custom_route("/status", methods=["GET"])
async def status(request: Request) -> JSONResponse:
    schema = get_schema_status()
    reranker = get_reranker_status()
    return JSONResponse(
        {
            "ok": bool(schema.get("compatible")),
            "schema": schema,
            "reranker": reranker,
            "degraded": reranker["state"] != "ready",
        },
        status_code=200 if schema.get("compatible") else 503,
    )


@mcp.custom_route("/documents/{doc_id}", methods=["DELETE"])
async def delete_document(request: Request) -> JSONResponse:
    doc_id = request.path_params.get("doc_id", "")
    try:
        body = await request.json()
    except Exception:
        body = {}
    filename = body.get("filename") if isinstance(body, dict) else None
    expected_hash = body.get("expected_content_hash") if isinstance(body, dict) else None
    expected_revision = body.get("expected_revision") if isinstance(body, dict) else None
    if not filename or not isinstance(filename, str) or filename != Path(filename).name:
        return JSONResponse({"error": {"code": "invalid_filename"}}, status_code=400)
    try:
        row = begin_delete(doc_id, filename, expected_hash, expected_revision)
    except DocumentNotFoundError:
        return JSONResponse({"error": {"code": "not_found"}}, status_code=404)
    except DocumentPreconditionError:
        return JSONResponse({"error": {"code": "stale_delete_precondition"}}, status_code=409)
    if row.get("status") == "deleted":
        return JSONResponse({"status": "already_deleted", "doc_id": doc_id, "filename": filename})
    try:
        if row.get("status") != "missing_file":
            delete_doc_points(get_qdrant(), doc_id)
        (DOCS_DIR / filename).unlink(missing_ok=True)
        finish_delete(doc_id)
        return JSONResponse({
            "status": "deleted", "doc_id": doc_id, "filename": filename,
            "qdrant_deleted": True, "file_deleted": True, "retryable": False,
        })
    except Exception as exc:
        fail_delete(doc_id, type(exc).__name__)
        return JSONResponse(
            {"error": {"code": "delete_incomplete", "message": "清理未完成，请重试", "retryable": True}},
            status_code=503,
        )


@mcp.custom_route("/ingest", methods=["POST"])
async def ingest(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"error": {"code": "invalid_json", "message": "invalid json body"}},
            status_code=400,
        )
    filename = body.get("filename") if isinstance(body, dict) else None
    if not filename or not isinstance(filename, str) or filename != Path(filename).name:
        return JSONResponse(
            {"error": {"code": "invalid_filename", "message": "invalid filename"}},
            status_code=400,
        )
    path = DOCS_DIR / filename
    if not path.is_file():
        return JSONResponse(
            {"error": {"code": "file_not_found", "message": "file not found"}},
            status_code=404,
        )
    if path.suffix.lower() not in (".md", ".markdown", ".txt", ".docx"):
        return JSONResponse(
            {"error": {"code": "unsupported_format", "message": "unsupported format"}},
            status_code=415,
        )
    t = threading.Thread(target=ingest_file, args=(filename,), daemon=True)
    t.start()
    return JSONResponse(
        {"accepted": True, "status": "ingesting", "filename": filename},
        status_code=202,
    )


if __name__ == "__main__":
    init_db()
    ensure_collection(get_qdrant())
    if RERANKER_PREWARM:
        start_reranker_prewarm()
    mcp.run(transport="http", host="0.0.0.0", port=8100, path="/mcp")
