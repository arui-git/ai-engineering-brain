"""kb-mcp 服务配置常量。"""
import hashlib
import json
import os
from pathlib import Path

DOCS_DIR = Path(os.environ.get("DOCS_DIR", "/data/docs"))
QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
FASTEMBED_CACHE_PATH = Path(
    os.environ.get("FASTEMBED_CACHE_PATH", "/root/.cache/fastembed")
)

COLLECTION = "kb_chunks"
DENSE_VEC = "dense"
SPARSE_VEC = "sparse"
DENSE_DIM = 1024

# 当前索引由 fastembed 0.8.0 生成：mean pooling，不在应用层添加 E5 query/passage 前缀。
# pooling、前缀、normalization、模型或维度变化都必须使用新 schema 并全量重建索引。
FASTEMBED_VERSION = "0.8.0"
EMBED_MODEL = "intfloat/multilingual-e5-large"
SPARSE_MODEL = "Qdrant/bm25"
RERANK_MODEL = "BAAI/bge-reranker-base"
EMBEDDING_SCHEMA_VERSION = "kb-e5-large-fe080-mean-no-prefix-v1"
EMBEDDING_SCHEMA = {
    "version": EMBEDDING_SCHEMA_VERSION,
    "collection": COLLECTION,
    "dense_vector": DENSE_VEC,
    "sparse_vector": SPARSE_VEC,
    "dense_model": EMBED_MODEL,
    "sparse_model": SPARSE_MODEL,
    "dense_dimension": DENSE_DIM,
    "distance": "Cosine",
    "fastembed_version": FASTEMBED_VERSION,
    "pooling": "mean",
    "query_prefix": "none",
    "passage_prefix": "none",
    "normalization": "fastembed-0.8.0-default",
}
EMBEDDING_SCHEMA_JSON = json.dumps(
    EMBEDDING_SCHEMA, ensure_ascii=False, sort_keys=True, separators=(",", ":")
)
EMBEDDING_SCHEMA_ID = hashlib.sha256(EMBEDDING_SCHEMA_JSON.encode("utf-8")).hexdigest()
ALLOW_LEGACY_SCHEMA_ADOPTION = os.environ.get(
    "KB_ALLOW_LEGACY_SCHEMA_ADOPTION", "0"
).lower() in ("1", "true", "yes")

RERANKER_ENABLED = os.environ.get("RERANKER_ENABLED", "1").lower() in (
    "1",
    "true",
    "yes",
)
RERANKER_PREWARM = os.environ.get("RERANKER_PREWARM", "1").lower() in (
    "1",
    "true",
    "yes",
)
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

PARENT_MAX_CHARS = 1500
CHILD_CHARS = 400
CHILD_OVERLAP = 80
