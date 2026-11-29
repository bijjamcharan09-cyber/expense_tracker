"""Tests for PWA manifest, root-scoped service worker, icons, offline page, and security."""
import json
from pathlib import Path
from PIL import Image


def test_manifest_json_valid_and_complete(unauth_client):
    resp = unauth_client.get("/static/manifest.json")
    assert resp.status_code == 200
    data = json.loads(resp.get_data(as_text=True))

    assert data["name"] == "Expense Tracker"
    assert data["short_name"] == "ExpenseTracker"
    assert data["start_url"] == "/"
    assert data["scope"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"] == "#1E293B"
    assert data["background_color"] == "#0F172A"

    sizes = {icon["sizes"] for icon in data["icons"]}
    assert "192x192" in sizes
    assert "512x512" in sizes
    # Ensure purposes are split (not combined "any maskable")
    for icon in data["icons"]:
        assert icon["purpose"] in ("any", "maskable")


def test_pwa_icons_exist_with_exact_dimensions(unauth_client):
    static_dir = Path("app/static/icons")
    expected = {
        "icon-192.png": (192, 192),
        "icon-512.png": (512, 512),
        "apple-touch-icon.png": (180, 180),
    }
    for name, dims in expected.items():
        path = static_dir / name
        assert path.exists(), f"Missing icon: {path}"
        with Image.open(path) as img:
            assert img.size == dims
        r = unauth_client.get(f"/static/icons/{name}")
        assert r.status_code == 200


def test_service_worker_root_scope_and_security(unauth_client):
    resp = unauth_client.get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.content_type
    assert resp.headers.get("Service-Worker-Allowed") == "/"
    assert "no-store" in resp.headers.get("Cache-Control", "")

    sw_code = resp.get_data(as_text=True)
    # Must never cache API, auth, or admin routes
    for sensitive in ("/api/", "/login", "/register", "/logout", "/guest/", "/admin"):
        assert sensitive in sw_code
    assert "/offline" in sw_code


def test_offline_fallback_page_public_and_no_sensitive_data(unauth_client):
    resp = unauth_client.get("/offline")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Offline" in html
    assert "Retry Connection" in html
    assert "transactions" not in html.lower()


def test_pwa_install_button_and_script_present(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'rel="manifest"' in html
    assert 'rel="apple-touch-icon"' in html
    assert 'data-pwa-install' in html
    assert '/static/pwa.js' in html
