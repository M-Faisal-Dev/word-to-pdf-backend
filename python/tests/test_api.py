import io
import zipfile

import fitz
from docx import Document
from docx.enum.section import WD_ORIENT
from fastapi.testclient import TestClient

from app.main import app


def pdf_bytes(text=True, vector=False):
    with fitz.open() as doc:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), "Independent backend editable text")
        if vector:
            page.draw_rect(fitz.Rect(60, 100, 200, 150))
        return doc.tobytes()


def scanned_pdf_bytes(pages=((595, 842),)):
    with fitz.open() as doc:
        for idx, (width, height) in enumerate(pages):
            page = doc.new_page(width=width, height=height)
            # Draw a raster image onto the page with zero extractable text.
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 80, 80), False)
            pix.set_rect(pix.irect, (40 * (idx + 1) % 255, 120, 200))
            page.insert_image(fitz.Rect(36, 36, width - 36, height - 36), pixmap=pix)
        return doc.tobytes()


def encrypted_pdf_bytes():
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Secret")
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret123", owner_pw="secret123")


def test_editable_docx_with_vectors_and_cleanup(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHON_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr("app.main.tempfile.mkdtemp", lambda **kwargs: str(tmp_path / "job"))
    (tmp_path / "job").mkdir()
    with TestClient(app) as client:
        response = client.post("/api/convert/pdf-to-word", files={"file": ("../../unsafe.pdf", pdf_bytes(vector=True), "application/pdf")}, headers={"X-Service-Token": "test-token"})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as docx:
        assert "Independent backend editable text" in docx.read("word/document.xml").decode()
    assert not (tmp_path / "job").exists()


def test_scanned_pdf_falls_back_to_image_embedded_docx(monkeypatch):
    monkeypatch.delenv("PYTHON_SERVICE_TOKEN", raising=False)
    content = scanned_pdf_bytes(pages=[(595, 842), (595, 842), (842, 595)])
    with TestClient(app) as client:
        response = client.post("/api/convert/pdf-to-word", files={"file": ("scan.pdf", content, "application/pdf")})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
        assert len(media) == 3
        assert all(name.endswith((".jpeg", ".jpg")) for name in media)
    parsed = Document(io.BytesIO(response.content))
    assert len(parsed.paragraphs) == 3
    assert len(parsed.sections) == 2
    assert parsed.sections[0].orientation == WD_ORIENT.PORTRAIT
    assert parsed.sections[1].orientation == WD_ORIENT.LANDSCAPE
    assert parsed.paragraphs[0].paragraph_format.page_break_before is None
    assert parsed.paragraphs[1].paragraph_format.page_break_before is True
    assert parsed.paragraphs[2].paragraph_format.page_break_before is None


def test_invalid_upload_auth_and_health(monkeypatch):
    monkeypatch.setenv("PYTHON_SERVICE_TOKEN", "test-token")
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/api/convert/pdf-to-word").status_code == 401
        headers = {"X-Service-Token": "test-token"}
        assert client.post("/api/convert/pdf-to-word", files={"file": ("a.pdf", b"invalid")}, headers=headers).status_code == 415
        assert client.post("/api/convert/pdf-to-word", files={"wrong": ("a.pdf", pdf_bytes())}, headers=headers).status_code == 400
        assert client.post("/api/convert/pdf-to-word", files={"file": ("a.pdf", encrypted_pdf_bytes())}, headers=headers).status_code == 422


def test_page_limit_and_capacity(monkeypatch):
    monkeypatch.delenv("PYTHON_SERVICE_TOKEN", raising=False)
    monkeypatch.setattr("app.main.MAX_PAGES", 1)
    with fitz.open() as doc:
        for _ in range(2):
            page = doc.new_page()
            page.insert_text((72, 72), "test")
        content = doc.tobytes()
    with TestClient(app) as client:
        assert client.post("/api/convert/pdf-to-word", files={"file": ("a.pdf", content)}).status_code == 422
        app.state.active = 1
        assert client.post("/api/convert/pdf-to-word", files={"file": ("a.pdf", content)}).status_code == 503
        app.state.active = 0


def test_timeout_kills_process_and_cleans_up(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTHON_SERVICE_TOKEN", raising=False)
    monkeypatch.setattr("app.main.TIMEOUT", 0.001)
    monkeypatch.setattr("app.main.tempfile.mkdtemp", lambda **kwargs: str(tmp_path / "job"))
    (tmp_path / "job").mkdir()
    with TestClient(app) as client:
        response = client.post("/api/convert/pdf-to-word", files={"file": ("a.pdf", pdf_bytes())})
        assert response.status_code == 504
        assert app.state.active == 0
    assert not (tmp_path / "job").exists()
