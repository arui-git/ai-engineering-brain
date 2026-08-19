"""嵌入模型与可选 reranker 的加载和预热状态。"""
import math
import threading
from datetime import datetime, timezone

from fastembed import SparseTextEmbedding, TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

from config import (
    EMBED_MODEL,
    FASTEMBED_CACHE_PATH,
    RERANKER_ENABLED,
    RERANK_MODEL,
    SPARSE_MODEL,
)

_dense_lock = threading.Lock()
_sparse_lock = threading.Lock()
_reranker_lock = threading.Lock()
_dense = None
_sparse = None
_reranker = None
_reranker_state = "not_started" if RERANKER_ENABLED else "disabled"
_reranker_error_type = None
_reranker_verified_at = None


def get_dense():
    """返回 dense 模型；保持现有 0.8.0 mean/no-prefix embedding 行为。"""
    global _dense
    if _dense is None:
        with _dense_lock:
            if _dense is None:
                _dense = TextEmbedding(
                    EMBED_MODEL, cache_dir=str(FASTEMBED_CACHE_PATH)
                )
    return _dense


def get_sparse():
    """返回 BM25 sparse 模型。"""
    global _sparse
    if _sparse is None:
        with _sparse_lock:
            if _sparse is None:
                _sparse = SparseTextEmbedding(
                    SPARSE_MODEL, cache_dir=str(FASTEMBED_CACHE_PATH)
                )
    return _sparse


def _load_and_verify_reranker(local_files_only: bool = False):
    model = TextCrossEncoder(
        RERANK_MODEL,
        cache_dir=str(FASTEMBED_CACHE_PATH),
        local_files_only=local_files_only,
    )
    scores = list(
        model.rerank(
            "database connection pooling",
            [
                "Database connection pools reuse established connections.",
                "A banana is a type of fruit.",
            ],
        )
    )
    if len(scores) != 2:
        raise ValueError("reranker smoke score count mismatch")
    values = [float(score) for score in scores]
    if not all(math.isfinite(score) for score in values):
        raise ValueError("reranker smoke score is not finite")
    if values[0] <= values[1]:
        raise ValueError("reranker smoke ordering mismatch")
    return model


def _prewarm_reranker() -> None:
    global _reranker, _reranker_error_type, _reranker_state, _reranker_verified_at
    try:
        model = _load_and_verify_reranker()
    except Exception as exc:
        with _reranker_lock:
            _reranker_error_type = type(exc).__name__
            _reranker_state = "unavailable"
        return
    with _reranker_lock:
        _reranker = model
        _reranker_error_type = None
        _reranker_state = "ready"
        _reranker_verified_at = datetime.now(timezone.utc).isoformat()


def start_reranker_prewarm() -> bool:
    """后台单次预热；查询线程不会等待下载或加载。"""
    global _reranker_state
    if not RERANKER_ENABLED:
        return False
    with _reranker_lock:
        if _reranker_state in ("warming", "ready"):
            return False
        _reranker_state = "warming"
    threading.Thread(target=_prewarm_reranker, daemon=True).start()
    return True


def get_ready_reranker():
    """立即返回已验证 reranker；未 ready 时返回 None，绝不触发下载。"""
    with _reranker_lock:
        return _reranker if _reranker_state == "ready" else None


def get_reranker_status() -> dict:
    """返回不含原始异常、URL 或凭据的模型状态。"""
    with _reranker_lock:
        return {
            "model": RERANK_MODEL,
            "state": _reranker_state,
            "error_type": _reranker_error_type,
            "verified_at": _reranker_verified_at,
        }


def verify_reranker_offline() -> dict:
    """使用持久缓存进行 local-only 构造和真实推理验证。"""
    try:
        _load_and_verify_reranker(local_files_only=True)
        return {"ok": True, "model": RERANK_MODEL}
    except Exception as exc:
        return {"ok": False, "model": RERANK_MODEL, "error_type": type(exc).__name__}
