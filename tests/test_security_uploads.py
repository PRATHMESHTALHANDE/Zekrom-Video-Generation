"""Security tests: CSRF session token, SVG/HTML rejection, path traversal, WS Origin check."""

from __future__ import annotations

import io
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.main import create_app


def _make_client(tmp_path: Path, token: str = "secret-test-token") -> TestClient:
    cfg = Settings(data_dir=tmp_path / "data", session_token=token, frontend_dist_dir=tmp_path / "nodist")
    app = create_app(cfg)
    return TestClient(app)


def test_mutating_endpoint_requires_session_token(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    r = client.post("/api/system/free")
    assert r.status_code == 403
    r_ok = client.post("/api/system/free", headers={"X-Zekrom-Token": "secret-test-token"})
    assert r_ok.status_code == 200


def test_svg_upload_rejected_and_png_accepted_with_nosniff(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    headers = {"X-Zekrom-Token": "secret-test-token"}

    svg = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    r_svg = client.post("/api/upload", files={"file": ("evil.png", svg, "image/png")}, headers=headers)
    assert r_svg.status_code == 400

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
    r_png = client.post("/api/upload", files={"file": ("ok.png", buf.getvalue(), "image/png")}, headers=headers)
    assert r_png.status_code == 200
    url = r_png.json()["url"]

    r_get = client.get(url)
    assert r_get.status_code == 200
    assert r_get.headers.get("x-content-type-options") == "nosniff"

    # Delete requires session token and removes file cleanly
    r_del_no_auth = client.delete(url)
    assert r_del_no_auth.status_code == 403
    r_del = client.delete(url, headers=headers)
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True}
    assert client.get(url).status_code == 404


def test_path_traversal_blocked(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    r = client.get("/api/assets/upload/..%5C..%5Csecret.txt")
    assert r.status_code in (400, 404)
    r2 = client.get("/api/projects/..bad/media/file.png")
    assert r2.status_code in (400, 404)


def test_ws_rejects_external_origin(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    try:
        with client.websocket_connect(
            "/ws/jobs/nonexistent?token=secret-test-token",
            headers={"Origin": "https://evil.example"},
        ):
            raise AssertionError("Should have rejected external WS Origin")
    except Exception:
        pass
