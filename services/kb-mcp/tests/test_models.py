import threading
import time
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import models


def reset_state(monkeypatch):
    monkeypatch.setattr(models, "_reranker", None)
    monkeypatch.setattr(models, "_reranker_state", "not_started")
    monkeypatch.setattr(models, "_reranker_error_type", None)
    monkeypatch.setattr(models, "_reranker_verified_at", None)


def test_prewarm_is_single_flight(monkeypatch):
    reset_state(monkeypatch)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def load(local_files_only=False):
        calls.append(local_files_only)
        started.set()
        release.wait(2)
        return object()

    monkeypatch.setattr(models, "_load_and_verify_reranker", load)
    assert models.start_reranker_prewarm() is True
    assert started.wait(1)
    assert models.start_reranker_prewarm() is False
    assert models.get_ready_reranker() is None
    release.set()
    for _ in range(50):
        if models.get_reranker_status()["state"] == "ready":
            break
        time.sleep(0.01)
    assert models.get_reranker_status()["state"] == "ready"
    assert len(calls) == 1


def test_prewarm_failure_is_sanitized(monkeypatch):
    reset_state(monkeypatch)

    def load(local_files_only=False):
        raise RuntimeError("https://secret.example/?token=abc")

    monkeypatch.setattr(models, "_load_and_verify_reranker", load)
    assert models.start_reranker_prewarm() is True
    for _ in range(50):
        if models.get_reranker_status()["state"] == "unavailable":
            break
        time.sleep(0.01)
    status = models.get_reranker_status()
    assert status["state"] == "unavailable"
    assert status["error_type"] == "RuntimeError"
    assert "token" not in str(status)
