"""The Kora Trading brand (Dec 2026): logo, avatar and icons are served and used on every page."""
import json
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "dashboard" / "static"


def test_brand_files_exist_and_manifest_points_at_real_icons():
    for name in ("brand/kora-avatar-256.webp", "brand/kora-avatar-512.png", "brand/kora-logo.png", "brand/kora-logo-480.webp",
                 "brand/kora-wordmark.webp", "brand/kora-mark.png", "icon-180.png", "icon-192.png", "icon-512.png", "favicon-32.png"):
        assert (STATIC / name).stat().st_size > 500, name
    man = json.loads((STATIC / "manifest.json").read_text(encoding="utf-8"))
    assert man["name"] == "Kora Trading"
    for icon in man["icons"]:
        assert (STATIC / icon["src"].removeprefix("/static/")).exists()


def test_pages_show_the_logo_avatar_and_favicon(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("KORA_CANDLES_DB", str(tmp_path / "c.db"))
    from src.dashboard.app import app
    html = app.test_client().get("/today").get_data(as_text=True)
    assert "brand/kora-wordmark.webp" in html and "brand/kora-avatar-256.webp" in html and "favicon-32.png" in html
    assert 'id="kora-avatar"' in html and "· Kora Trading</title>" in html
    for asset in ("/static/brand/kora-avatar-256.webp", "/static/brand/kora-wordmark.webp", "/static/favicon-32.png"):
        assert app.test_client().get(asset).status_code == 200
