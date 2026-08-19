import io
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from app import documents
from app.main import app


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "DOCS_DIR", tmp_path)
    monkeypatch.setattr(documents, "ADMIN_KEY", "test-key")
    monkeypatch.setattr(
        documents,
        "trigger_ingest",
        lambda name: {"accepted": True, "status": "ingesting", "filename": name},
    )
    return TestClient(app)


def auth():
    return {"X-Admin-Key": "test-key"}


def test_root_and_security_headers(tmp_path, monkeypatch):
    response = client(tmp_path, monkeypatch).get("/")
    assert response.status_code == 200
    assert "文档知识库" in response.text
    assert "EASTCOM" in response.text
    assert "/static/images/eastcom-logo.png" in response.text
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_logo_static_asset(tmp_path, monkeypatch):
    response = client(tmp_path, monkeypatch).get("/static/images/eastcom-logo.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert len(response.content) > 0


def test_api_requires_key(tmp_path, monkeypatch):
    response = client(tmp_path, monkeypatch).get("/api/import-config")
    assert response.status_code == 401


def test_upload_markdown(tmp_path, monkeypatch):
    response = client(tmp_path, monkeypatch).post(
        "/api/documents/upload",
        headers=auth(),
        files={"file": ("guide.md", b"# Guide\nHello", "text/markdown")},
        data={"replace": "false"},
    )
    assert response.status_code == 202
    assert (tmp_path / "guide.md").read_bytes() == b"# Guide\nHello"


def test_duplicate_requires_replace(tmp_path, monkeypatch):
    (tmp_path / "guide.md").write_text("old")
    response = client(tmp_path, monkeypatch).post(
        "/api/documents/upload",
        headers=auth(),
        files={"file": ("guide.md", b"new", "text/markdown")},
        data={"replace": "false"},
    )
    assert response.status_code == 409
    assert (tmp_path / "guide.md").read_text() == "old"


def test_rejects_unsupported_and_empty(tmp_path, monkeypatch):
    test_client = client(tmp_path, monkeypatch)
    unsupported = test_client.post(
        "/api/documents/upload",
        headers=auth(),
        files={"file": ("bad.pdf", b"pdf", "application/pdf")},
        data={"replace": "false"},
    )
    empty = test_client.post(
        "/api/documents/upload",
        headers=auth(),
        files={"file": ("empty.txt", b"", "text/plain")},
        data={"replace": "false"},
    )
    assert unsupported.status_code == 415
    assert empty.status_code == 400


def test_validates_docx(tmp_path, monkeypatch):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "x")
        archive.writestr("word/document.xml", "x")
    response = client(tmp_path, monkeypatch).post(
        "/api/documents/upload",
        headers=auth(),
        files={"file": ("valid.docx", stream.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"replace": "false"},
    )
    assert response.status_code == 202


def test_lists_unregistered_file(tmp_path, monkeypatch):
    (tmp_path / "orphan.txt").write_text("hello")
    monkeypatch.setattr(documents, "DATABASE_URL", "")
    response = client(tmp_path, monkeypatch).get("/api/documents", headers=auth())
    body = response.json()
    assert body["documents"][0]["status"] == "unregistered"
    assert "content_hash" not in body["documents"][0]
