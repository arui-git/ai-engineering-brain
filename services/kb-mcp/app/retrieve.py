"""混合检索: dense+sparse 双路召回 -> RRF -> 可选重排，结果带引用。"""
from __future__ import annotations

import logging
import math
import time
import uuid

from qdrant_client import models

from config import COLLECTION, DENSE_VEC, SPARSE_VEC
from logging_config import log_event
from models import get_dense, get_ready_reranker, get_reranker_status, get_sparse
from store import assert_schema_compatible, get_qdrant

logger = logging.getLogger("kb_mcp.retrieval")


def _elapsed_ms(start_ns: int) -> float:
    return round((time.monotonic_ns() - start_ns) / 1_000_000, 3)


def hybrid_search(query: str, top_k: int = 5) -> list[dict]:
    """检索知识库；reranker 不可用时降级 RRF，其他异常返回空列表。"""
    retrieval_id = uuid.uuid4().hex
    total_start = time.monotonic_ns()
    candidate_limit = max(20, top_k * 4)
    stage = "schema"
    used_reranker = False
    fallback = None
    try:
        client = get_qdrant()
        stage_start = time.monotonic_ns()
        assert_schema_compatible(client)
        log_event(
            logger,
            logging.DEBUG,
            "retrieval.stage.completed",
            retrieval_id=retrieval_id,
            stage=stage,
            duration_ms=_elapsed_ms(stage_start),
        )

        stage = "dense_embedding"
        stage_start = time.monotonic_ns()
        # 保持现有索引行为：fastembed 0.8.0 mean pooling，应用层不添加前缀。
        dense = list(get_dense().query_embed(query))[0]
        log_event(
            logger,
            logging.DEBUG,
            "retrieval.stage.completed",
            retrieval_id=retrieval_id,
            stage=stage,
            duration_ms=_elapsed_ms(stage_start),
        )

        stage = "sparse_embedding"
        stage_start = time.monotonic_ns()
        sparse = list(get_sparse().embed([query]))[0]
        log_event(
            logger,
            logging.DEBUG,
            "retrieval.stage.completed",
            retrieval_id=retrieval_id,
            stage=stage,
            duration_ms=_elapsed_ms(stage_start),
        )

        stage = "qdrant_rrf"
        stage_start = time.monotonic_ns()
        res = client.query_points(
            collection_name=COLLECTION,
            prefetch=[
                models.Prefetch(
                    query=dense.tolist(), using=DENSE_VEC, limit=candidate_limit
                ),
                models.Prefetch(
                    query=models.SparseVector(
                        indices=sparse.indices.tolist(), values=sparse.values.tolist()
                    ),
                    using=SPARSE_VEC,
                    limit=candidate_limit,
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=candidate_limit,
            with_payload=True,
        )
        points = res.points
        log_event(
            logger,
            logging.DEBUG,
            "retrieval.stage.completed",
            retrieval_id=retrieval_id,
            stage=stage,
            duration_ms=_elapsed_ms(stage_start),
            candidate_count=len(points),
        )
        if not points:
            log_event(
                logger,
                logging.INFO,
                "retrieval.completed",
                retrieval_id=retrieval_id,
                outcome="empty",
                duration_ms=_elapsed_ms(total_start),
                top_k=top_k,
                candidate_limit=candidate_limit,
                candidate_count=0,
                result_count=0,
                used_reranker=False,
            )
            return []

        stage = "rerank"
        ranked = [(point, point.score or 0.0) for point in points]
        reranker = get_ready_reranker()
        if reranker is None:
            fallback = "reranker_not_ready"
        else:
            stage_start = time.monotonic_ns()
            try:
                child_texts = [(p.payload or {}).get("child_text", "") for p in points]
                raw_scores = list(reranker.rerank(query, child_texts))
                if len(raw_scores) != len(points):
                    raise ValueError("score_count")
                scores = [float(score) for score in raw_scores]
                if not all(math.isfinite(score) for score in scores):
                    raise ValueError("score_non_finite")
                ranked = sorted(
                    zip(points, scores), key=lambda item: item[1], reverse=True
                )
                used_reranker = True
                log_event(
                    logger,
                    logging.DEBUG,
                    "retrieval.stage.completed",
                    retrieval_id=retrieval_id,
                    stage=stage,
                    duration_ms=_elapsed_ms(stage_start),
                    candidate_count=len(points),
                )
            except Exception as exc:
                fallback = "reranker_invalid_or_failed"
                log_event(
                    logger,
                    logging.WARNING,
                    "retrieval.rerank.fallback",
                    retrieval_id=retrieval_id,
                    stage=stage,
                    duration_ms=_elapsed_ms(stage_start),
                    candidate_count=len(points),
                    fallback="rrf",
                    error_type=type(exc).__name__,
                )

        if fallback == "reranker_not_ready":
            status = get_reranker_status()
            log_event(
                logger,
                logging.WARNING,
                "retrieval.rerank.fallback",
                retrieval_id=retrieval_id,
                stage=stage,
                candidate_count=len(points),
                fallback="rrf",
                reranker_state=status["state"],
            )

        stage = "assemble_results"
        stage_start = time.monotonic_ns()
        results = []
        for point, score in ranked[:top_k]:
            payload = point.payload or {}
            doc_name = payload.get("doc_name", "")
            heading_path = payload.get("heading_path", "")
            results.append(
                {
                    "text": payload.get("parent_text", ""),
                    "child_text": payload.get("child_text", ""),
                    "doc_name": doc_name,
                    "heading_path": heading_path,
                    "score": float(score),
                    "citation": doc_name + "#" + heading_path,
                }
            )
        log_event(
            logger,
            logging.DEBUG,
            "retrieval.stage.completed",
            retrieval_id=retrieval_id,
            stage=stage,
            duration_ms=_elapsed_ms(stage_start),
            result_count=len(results),
        )
        log_event(
            logger,
            logging.INFO,
            "retrieval.completed",
            retrieval_id=retrieval_id,
            outcome="success",
            duration_ms=_elapsed_ms(total_start),
            top_k=top_k,
            candidate_limit=candidate_limit,
            candidate_count=len(points),
            result_count=len(results),
            used_reranker=used_reranker,
            fallback="rrf" if fallback else None,
        )
        return results
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "retrieval.failed",
            retrieval_id=retrieval_id,
            outcome="error",
            failed_stage=stage,
            duration_ms=_elapsed_ms(total_start),
            top_k=top_k,
            candidate_limit=candidate_limit,
            fallback="empty_result",
            error_type=type(exc).__name__,
        )
        return []
