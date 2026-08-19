"""摄入流水线: 路径校验 -> 哈希判重 -> 解析分块 -> 双路向量化 -> 写 Qdrant 与 Postgres。"""
from __future__ import annotations

import hashlib
import threading
import uuid
from pathlib import Path

from qdrant_client import models

from chunking import build_parent_child
from config import COLLECTION, DENSE_VEC, DOCS_DIR, SPARSE_VEC
from models import get_dense, get_sparse
from parsing import parse_document
from store import (assert_schema_compatible, delete_doc_points, get_document_by_filename,
                   get_qdrant, set_document_status, upsert_document)


_file_locks_guard = threading.Lock()
_file_locks = {}  # filename -> Lock, 串行化同一文件的并发摄入


def _get_file_lock(filename):
    with _file_locks_guard:
        lock = _file_locks.get(filename)
        if lock is None:
            lock = threading.Lock()
            _file_locks[filename] = lock
        return lock


def ingest_file(filename: str) -> dict:
    """摄入单个文档: 返回 {status, ...}, 异常时落库 failed 状态而不抛出。"""
    with _get_file_lock(filename):
        return _ingest_file_locked(filename)


def _ingest_file_locked(filename: str) -> dict:
    doc_id = None
    revision = None
    try:
        # 防目录穿越: 仅允许纯文件名
        if filename != Path(filename).name:
            raise ValueError("非法文件名: %s" % filename)
        path = DOCS_DIR / filename
        content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        fmt = path.suffix.lstrip(".").lower()

        existing = get_document_by_filename(filename)
        if (
            existing
            and existing.get("content_hash") == content_hash
            and existing.get("status") == "indexed"
        ):
            return {"status": "skipped", "reason": "unchanged"}

        doc_id, revision = upsert_document(filename, content_hash, fmt)
        blocks = parse_document(path)
        parents = build_parent_child(blocks)

        children = []  # [(parent, child)]
        for parent in parents:
            for child in parent.children:
                children.append((parent, child))
        texts = [child.text for _, child in children]

        client = get_qdrant()
        assert_schema_compatible(client)
        delete_doc_points(client, doc_id)
        if texts:
            # 保持现有索引 schema：fastembed 0.8.0 mean pooling，应用层不添加前缀。
            dense_embs = list(get_dense().passage_embed(texts))
            sparse_embs = list(get_sparse().embed(texts))
            points = []
            for (parent, child), dense, sparse in zip(
                children, dense_embs, sparse_embs
            ):
                point_id = str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        "aeb-kb:"
                        + doc_id
                        + ":"
                        + parent.parent_id
                        + ":"
                        + str(child.chunk_index),
                    )
                )
                points.append(
                    models.PointStruct(
                        id=point_id,
                        vector={
                            DENSE_VEC: dense.tolist(),
                            SPARSE_VEC: models.SparseVector(
                                indices=sparse.indices.tolist(),
                                values=sparse.values.tolist(),
                            ),
                        },
                        payload={
                            "doc_id": doc_id,
                            "doc_name": filename,
                            "parent_id": parent.parent_id,
                            "chunk_index": child.chunk_index,
                            "heading_path": child.heading_path,
                            "child_text": child.text,
                            "parent_text": parent.text,
                            "format": fmt,
                        },
                    )
                )
            client.upsert(collection_name=COLLECTION, points=points)

        set_document_status(doc_id, "indexed", chunk_count=len(children), revision=revision)
        return {"status": "indexed", "doc_id": doc_id, "chunks": len(children)}
    except Exception as e:
        if doc_id is not None:
            set_document_status(doc_id, "failed", error=str(e), revision=revision)
        return {"status": "failed", "error": str(e)}
