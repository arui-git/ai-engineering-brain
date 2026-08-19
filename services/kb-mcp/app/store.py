"""文档元数据存储 (Postgres) 与 Qdrant 集合管理。"""
from __future__ import annotations

import uuid
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    SparseVectorParams,
    VectorParams,
)

from config import (
    ALLOW_LEGACY_SCHEMA_ADOPTION,
    COLLECTION,
    DATABASE_URL,
    DENSE_DIM,
    DENSE_VEC,
    EMBEDDING_SCHEMA_ID,
    EMBEDDING_SCHEMA_JSON,
    QDRANT_URL,
    SPARSE_VEC,
)

_DDL = """
CREATE TABLE IF NOT EXISTS kb_documents(
    doc_id TEXT PRIMARY KEY,
    filename TEXT UNIQUE NOT NULL,
    content_hash TEXT,
    format TEXT,
    status TEXT,
    chunk_count INTEGER DEFAULT 0,
    error TEXT,
    revision BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);
ALTER TABLE kb_documents ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS kb_index_schemas(
    collection_name TEXT PRIMARY KEY,
    schema_id TEXT NOT NULL,
    schema_json JSONB NOT NULL,
    adopted_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
)
"""
_schema_validated = False


class SchemaMismatchError(RuntimeError):
    """现有 Qdrant 集合与应用 embedding schema 不兼容。"""


class DocumentPreconditionError(RuntimeError):
    """文档身份或版本已发生变化。"""


class DocumentNotFoundError(RuntimeError):
    """文档不存在。"""


def init_db() -> None:
    """建文档与索引 schema 元数据表 (幂等)。"""
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(_DDL)
        conn.commit()


def get_qdrant() -> QdrantClient:
    return QdrantClient(url=QDRANT_URL)


def _validate_collection_geometry(info) -> None:
    vectors = info.config.params.vectors
    sparse_vectors = info.config.params.sparse_vectors or {}
    dense = vectors.get(DENSE_VEC) if isinstance(vectors, dict) else None
    if dense is None or dense.size != DENSE_DIM or dense.distance != Distance.COSINE:
        raise SchemaMismatchError("dense vector geometry mismatch")
    if SPARSE_VEC not in sparse_vectors:
        raise SchemaMismatchError("sparse vector missing")


def _get_registered_schema() -> str | None:
    with psycopg.connect(DATABASE_URL) as conn:
        row = conn.execute(
            "SELECT schema_id FROM kb_index_schemas WHERE collection_name = %s", (COLLECTION,)
        ).fetchone()
    return row[0] if row else None


def _register_schema() -> None:
    sql = """
        INSERT INTO kb_index_schemas(collection_name, schema_id, schema_json)
        VALUES (%s, %s, %s::jsonb)
        ON CONFLICT (collection_name) DO UPDATE SET schema_id=EXCLUDED.schema_id,
            schema_json=EXCLUDED.schema_json, updated_at=now()
    """
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(sql, (COLLECTION, EMBEDDING_SCHEMA_ID, EMBEDDING_SCHEMA_JSON))
        conn.commit()


def ensure_collection(client) -> None:
    global _schema_validated
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config={DENSE_VEC: VectorParams(size=DENSE_DIM, distance=Distance.COSINE)},
            sparse_vectors_config={SPARSE_VEC: SparseVectorParams()},
        )
        _register_schema()
        _schema_validated = True
        return
    info = client.get_collection(COLLECTION)
    _validate_collection_geometry(info)
    registered = _get_registered_schema()
    if registered is None:
        if (info.points_count or 0) > 0 and not ALLOW_LEGACY_SCHEMA_ADOPTION:
            raise SchemaMismatchError("non-empty legacy collection requires adoption")
        _register_schema()
    elif registered != EMBEDDING_SCHEMA_ID:
        raise SchemaMismatchError("registered embedding schema mismatch")
    _schema_validated = True


def assert_schema_compatible(client=None) -> None:
    if not _schema_validated:
        ensure_collection(client or get_qdrant())


def get_schema_status() -> dict:
    try:
        client = get_qdrant()
        ensure_collection(client)
        info = client.get_collection(COLLECTION)
        return {"compatible": True, "schema_id": EMBEDDING_SCHEMA_ID, "points_count": info.points_count or 0}
    except Exception as exc:
        return {"compatible": False, "schema_id": EMBEDDING_SCHEMA_ID, "error_type": type(exc).__name__}


def upsert_document(filename: str, content_hash: str, fmt: str) -> tuple[str, int]:
    """登记文档并递增 revision；返回 doc_id 与本轮 revision。"""
    sql = """
        INSERT INTO kb_documents (doc_id, filename, content_hash, format, status, revision)
        VALUES (%s, %s, %s, %s, 'ingesting', 1)
        ON CONFLICT (filename) DO UPDATE SET content_hash=EXCLUDED.content_hash,
            format=EXCLUDED.format, status='ingesting', error=NULL,
            revision=kb_documents.revision+1, updated_at=now()
        RETURNING doc_id, revision
    """
    with psycopg.connect(DATABASE_URL) as conn:
        row = conn.execute(sql, (uuid.uuid4().hex, filename, content_hash, fmt)).fetchone()
        conn.commit()
    return row[0], row[1]


def set_document_status(doc_id: str, status: str, chunk_count=None, error=None, revision=None) -> bool:
    sql = """
        UPDATE kb_documents SET status=%s, chunk_count=COALESCE(%s, chunk_count),
            error=%s, updated_at=now()
        WHERE doc_id=%s AND (%s IS NULL OR revision=%s) AND status <> 'deleting'
    """
    with psycopg.connect(DATABASE_URL) as conn:
        result = conn.execute(sql, (status, chunk_count, error, doc_id, revision, revision))
        conn.commit()
    return result.rowcount == 1


def _serialize(row: dict) -> dict:
    for key, value in row.items():
        if isinstance(value, datetime):
            row[key] = value.isoformat()
    return row


def list_documents() -> list[dict]:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT doc_id,filename,content_hash,format,status,chunk_count,error,revision,created_at,updated_at "
            "FROM kb_documents ORDER BY created_at DESC"
        ).fetchall()
    return [_serialize(dict(row)) for row in rows]


def get_document_by_filename(filename: str) -> dict | None:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT doc_id,filename,content_hash,format,status,chunk_count,error,revision,created_at,updated_at "
            "FROM kb_documents WHERE filename=%s", (filename,)
        ).fetchone()
    return _serialize(dict(row)) if row else None


def get_document_by_id(doc_id: str) -> dict | None:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT doc_id,filename,content_hash,format,status,chunk_count,error,revision,created_at,updated_at "
            "FROM kb_documents WHERE doc_id=%s", (doc_id,)
        ).fetchone()
    return _serialize(dict(row)) if row else None


def begin_delete(doc_id: str, filename: str, expected_hash: str | None, expected_revision: int | None) -> dict:
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT doc_id,filename,content_hash,status,revision FROM kb_documents WHERE doc_id=%s FOR UPDATE",
            (doc_id,),
        ).fetchone()
        if not row:
            raise DocumentNotFoundError(doc_id)
        row = dict(row)
        if row["filename"] != filename or (expected_hash and row["content_hash"] != expected_hash) or (
            expected_revision is not None and row["revision"] != expected_revision
        ):
            raise DocumentPreconditionError("stale delete precondition")
        if row["status"] == "deleted":
            conn.commit()
            return row
        conn.execute(
            "UPDATE kb_documents SET status='deleting', revision=revision+1, error=NULL, updated_at=now() WHERE doc_id=%s",
            (doc_id,),
        )
        conn.commit()
        row["status"] = "deleting"
        row["revision"] += 1
        return row


def finish_delete(doc_id: str) -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("UPDATE kb_documents SET status='deleted', error=NULL, updated_at=now() WHERE doc_id=%s", (doc_id,))
        conn.commit()


def fail_delete(doc_id: str, error_type: str) -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("UPDATE kb_documents SET status='deleting', error=%s, updated_at=now() WHERE doc_id=%s", (error_type, doc_id))
        conn.commit()


def delete_doc_points(client, doc_id: str) -> None:
    client.delete(
        collection_name=COLLECTION,
        points_selector=FilterSelector(filter=Filter(must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))]),),
        wait=True,
    )
