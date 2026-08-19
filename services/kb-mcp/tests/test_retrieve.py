import json
import logging
import math
import sys
from pathlib import Path
from types import SimpleNamespace

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import retrieve


class FakeVector:
    def __init__(self):
        self.indices = SimpleNamespace(tolist=lambda: [1])
        self.values = SimpleNamespace(tolist=lambda: [1.0])


class FakeDense:
    def query_embed(self, query):
        yield SimpleNamespace(tolist=lambda: [0.1, 0.2])


class FakeSparse:
    def embed(self, queries):
        yield FakeVector()


class FakePoint:
    def __init__(self, score, name):
        self.score = score
        self.payload = {
            "doc_name": name,
            "heading_path": "section",
            "child_text": "secret document text",
            "parent_text": "secret parent text",
        }


class FakeClient:
    def __init__(self, points):
        self.points = points

    def query_points(self, **kwargs):
        return SimpleNamespace(points=self.points)


def setup_search(monkeypatch, points, reranker=None):
    monkeypatch.setattr(retrieve, "assert_schema_compatible", lambda client: None)
    monkeypatch.setattr(retrieve, "get_dense", lambda: FakeDense())
    monkeypatch.setattr(retrieve, "get_sparse", lambda: FakeSparse())
    monkeypatch.setattr(retrieve, "get_qdrant", lambda: FakeClient(points))
    monkeypatch.setattr(retrieve, "get_ready_reranker", lambda: reranker)
    monkeypatch.setattr(
        retrieve,
        "get_reranker_status",
        lambda: {"state": "warming", "error_type": None},
    )


def test_not_ready_reranker_returns_rrf(monkeypatch):
    points = [FakePoint(0.5, "a.md"), FakePoint(0.3, "b.md")]
    setup_search(monkeypatch, points)
    results = retrieve.hybrid_search("private query", 2)
    assert [result["doc_name"] for result in results] == ["a.md", "b.md"]
    assert [result["score"] for result in results] == [0.5, 0.3]


def test_valid_reranker_reorders(monkeypatch):
    class Reranker:
        def rerank(self, query, texts):
            return [0.1, 0.9]

    points = [FakePoint(0.5, "a.md"), FakePoint(0.3, "b.md")]
    setup_search(monkeypatch, points, Reranker())
    results = retrieve.hybrid_search("private query", 2)
    assert [result["doc_name"] for result in results] == ["b.md", "a.md"]


def test_invalid_reranker_scores_fall_back(monkeypatch):
    class Reranker:
        def rerank(self, query, texts):
            return [math.nan, 0.9]

    points = [FakePoint(0.5, "a.md"), FakePoint(0.3, "b.md")]
    setup_search(monkeypatch, points, Reranker())
    results = retrieve.hybrid_search("private query", 2)
    assert [result["doc_name"] for result in results] == ["a.md", "b.md"]


def test_logs_do_not_contain_sensitive_content(monkeypatch, caplog):
    class Reranker:
        def rerank(self, query, texts):
            raise RuntimeError("private query secret document text token=abc")

    setup_search(monkeypatch, [FakePoint(0.5, "secret.md")], Reranker())
    with caplog.at_level(logging.INFO):
        retrieve.hybrid_search("private query", 1)
    combined = "\n".join(record.getMessage() + str(getattr(record, "fields", "")) for record in caplog.records)
    assert "private query" not in combined
    assert "secret document text" not in combined
    assert "token=abc" not in combined
    assert "secret.md" not in combined
