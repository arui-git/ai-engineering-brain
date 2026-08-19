"""Admin 文档管理：鉴权、元数据、原子上传与 kb-mcp 调用。"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import psycopg
from fastapi import HTTPException, UploadFile
from psycopg.rows import dict_row

DOCS_DIR = Path(os.environ.get("DOCS_DIR", "/data/docs"))
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
KB_MCP_URL = os.environ.get("KB_MCP_URL", "http://kb-mcp:8100")
MAX_UPLOAD_BYTES = int(os.environ.get("ADMIN_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
ALLOWED_EXTENSIONS = {".md", ".markdown", ".txt", ".docx"}
_CHUNK_SIZE = 1024 * 1024
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_locks_guard = threading.Lock()
_file_locks: dict[str, threading.Lock] = {}


def check_key(value: str | None) -> None:
    if not ADMIN_KEY or value is None or not secrets.compare_digest(value, ADMIN_KEY):
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_admin_key", "message": "管理员密钥无效"},
        )


def validate_filename(raw_name: str | None) -> str:
    name = raw_name or ""
    if (
        not name
        or name in (".", "..")
        or name != Path(name).name
        or "/" in name
        or "\\" in name
        or _CONTROL_RE.search(name)
    ):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_filename", "message": "文件名无效"},
        )
    if Path(name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail={
                "code": "unsupported_format",
                "message": "仅支持 MD、Markdown、TXT 和 DOCX 文件",
            },
        )
    return name


def _get_file_lock(filename: str) -> threading.Lock:
    with _locks_guard:
        return _file_locks.setdefault(filename, threading.Lock())


def _validate_content(path: Path, extension: str, size: int) -> None:
    if size == 0:
        raise HTTPException(
            status_code=400,
            detail={"code": "empty_file", "message": "不能上传空文件"},
        )
    if extension == ".docx":
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                if not {"[Content_Types].xml", "word/document.xml"}.issubset(names):
                    raise zipfile.BadZipFile
        except zipfile.BadZipFile as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_docx", "message": "DOCX 文件结构无效"},
            ) from exc
    else:
        with path.open("rb") as stream:
            if b"\x00" in stream.read(min(size, 65536)):
                raise HTTPException(
                    status_code=400,
                    detail={"code": "binary_text_file", "message": "文本文件包含二进制内容"},
                )


def trigger_ingest(filename: str) -> dict:
    url = KB_MCP_URL.rstrip("/") + "/ingest"
    request = urllib.request.Request(
        url,
        data=json.dumps({"filename": filename}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8")
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError("invalid response")
            return result
    except urllib.error.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "ingest_rejected",
                "message": "知识库服务拒绝了摄入请求",
                "retryable": True,
            },
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "ingest_trigger_failed",
                "message": "文件已保存，但未能启动摄入",
                "retryable": True,
            },
        ) from exc


async def save_upload(file: UploadFile, replace: bool) -> dict:
    name = validate_filename(file.filename)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    destination = DOCS_DIR / name
    lock = _get_file_lock(name)
    with lock:
        if destination.exists() and not replace:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "document_exists",
                    "message": "同名文档已经存在",
                    "filename": name,
                },
            )
        fd, temp_name = tempfile.mkstemp(prefix=".upload-", suffix=".tmp", dir=DOCS_DIR)
        temp_path = Path(temp_name)
        size = 0
        try:
            with os.fdopen(fd, "wb") as target:
                while True:
                    chunk = await file.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail={
                                "code": "file_too_large",
                                "message": "文件超过允许的最大大小",
                                "max_upload_bytes": MAX_UPLOAD_BYTES,
                            },
                        )
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            _validate_content(temp_path, Path(name).suffix.lower(), size)
            os.replace(temp_path, destination)
        finally:
            temp_path.unlink(missing_ok=True)
    try:
        ingest = trigger_ingest(name)
    except HTTPException as exc:
        detail = dict(exc.detail)
        detail.update({"filename": name, "file_saved": True})
        raise HTTPException(status_code=exc.status_code, detail=detail) from exc
    return {
        "filename": name,
        "file_saved": True,
        "replaced": replace,
        "size_bytes": size,
        "ingest": ingest,
    }


def delete_document(doc_id: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        KB_MCP_URL.rstrip("/") + "/documents/" + doc_id,
        data=data,
        headers={"Content-Type": "application/json"},
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("invalid response")
            return result
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = {"error": {"code": "delete_failed", "retryable": True}}
        raise HTTPException(status_code=exc.code, detail=detail.get("error", detail)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "delete_trigger_failed", "message": "清理未完成，请重试", "retryable": True},
        ) from exc


def reingest_document(filename: str) -> dict:
    name = validate_filename(filename)
    path = DOCS_DIR / name
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail={"code": "file_not_found", "message": "原始文件不存在"},
        )
    return trigger_ingest(name)


def _serialize(value):
    return value.isoformat() if isinstance(value, datetime) else value


def list_document_metadata() -> dict:
    rows = []
    if DATABASE_URL:
        try:
            with psycopg.connect(DATABASE_URL, row_factory=dict_row) as connection:
                rows = connection.execute(
                    "SELECT doc_id,filename,content_hash,revision,format,status,chunk_count,error,created_at,updated_at "
                    "FROM kb_documents WHERE status <> 'deleted' ORDER BY updated_at DESC"
                ).fetchall()
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "database_unavailable", "message": "无法读取文档状态"},
            ) from exc
    files = {
        path.name: path
        for path in DOCS_DIR.iterdir()
        if DOCS_DIR.exists() and path.is_file() and not path.name.startswith(".upload-")
    } if DOCS_DIR.exists() else {}
    documents = []
    known = set()
    for row in rows:
        item = {key: _serialize(value) for key, value in dict(row).items() if key != "content_hash"}
        item["expected_content_hash"] = dict(row).get("content_hash")
        item["expected_revision"] = dict(row).get("revision")
        name = item["filename"]
        known.add(name)
        item["file_present"] = name in files
        if not item["file_present"]:
            item["status"] = "missing_file"
        documents.append(item)
    for name, path in sorted(files.items()):
        if name not in known and path.suffix.lower() in ALLOWED_EXTENSIONS:
            stat = path.stat()
            documents.append({
                "doc_id": None, "filename": name,
                "format": path.suffix.lstrip(".").lower(), "status": "unregistered",
                "chunk_count": 0, "error": None, "expected_content_hash": None,
                "expected_revision": None,
                "created_at": datetime.fromtimestamp(stat.st_ctime).isoformat(),
                "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "file_present": True,
            })
    counts = {key: 0 for key in ("indexed", "ingesting", "failed", "unregistered", "missing_file", "deleting", "deleted")}
    for document in documents:
        if document["status"] in counts:
            counts[document["status"]] += 1
    return {"documents": documents, "summary": {"total": len(documents), **counts}}


def get_kb_status() -> dict:
    request = urllib.request.Request(KB_MCP_URL.rstrip("/") + "/status", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            value = json.loads(response.read().decode("utf-8"))
            return {
                "reachable": True,
                "ok": bool(value.get("ok")),
                "degraded": bool(value.get("degraded")),
                "schema": {
                    "compatible": bool(value.get("schema", {}).get("compatible")),
                    "points_count": value.get("schema", {}).get("points_count", 0),
                },
                "reranker": {"state": value.get("reranker", {}).get("state", "unknown")},
            }
    except Exception:
        return {
            "reachable": False,
            "ok": False,
            "degraded": True,
            "message": "知识库服务暂时不可用",
        }
