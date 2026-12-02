"""Tests for Settings & Account menu, Support & Help route, and secure profile picture uploads."""
import io
from PIL import Image

from app import db


def _make_png_bytes(color=(15, 23, 42), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_bytes(color=(37, 99, 235), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_settings_menu_structure_and_links_for_authenticated_user(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Trigger button and menu panel
    assert 'id="settings-menu-btn"' in html
    assert 'id="settings-menu-panel"' in html
    assert "Settings &amp; Account" in html

    # Three required sections
    assert "User Profile" in html
    assert "Upload profile picture" in html
    assert "Edit profile" in html
    assert 'href="/profile#profile-picture-section"' in html
    assert 'href="/profile"' in html

    assert "Application" in html
    assert "Dashboard" in html
    assert "Transactions" in html
    assert "Budgets" in html
    assert "Recurring Transactions" in html
    assert "Subscriptions" in html
    assert "Reports &amp; Analytics" in html
    assert 'href="/#list-h"' in html
    assert 'href="/budgets"' in html
    assert 'href="/recurring"' in html
    assert 'href="/subscriptions"' in html
    assert 'href="/forecast"' in html

    assert "More" in html
    assert "GitHub Repository" in html
    assert 'href="https://github.com/bijjamcharan09-cyber/expense_tracker"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html
    assert "Support &amp; Help" in html
    assert 'href="/support"' in html
    assert "Logout" in html
    assert 'href="/logout"' in html

    # Admin routes never exposed to normal user
    assert 'href="/admin"' not in html


def test_settings_menu_active_highlighting_across_pages(client):
    route_markers = [
        ("/", 'data-settings-item="dashboard"'),
        ("/budgets", 'data-settings-item="budgets"'),
        ("/recurring", 'data-settings-item="recurring"'),
        ("/subscriptions", 'data-settings-item="subscriptions"'),
        ("/forecast", 'data-settings-item="reports"'),
        ("/profile", 'data-settings-item="profile"'),
        ("/support", 'data-settings-item="support"'),
    ]
    for route, marker in route_markers:
        resp = client.get(route)
        assert resp.status_code == 200, f"Failed on {route}"
        html = resp.get_data(as_text=True)
        assert marker in html
        # Confirm active class & aria-current appear on the matching item
        idx = html.find(marker)
        snippet = html[max(0, idx - 260):idx + len(marker)]
        assert "active" in snippet
        assert 'aria-current="page"' in snippet


def test_support_page_public_and_authenticated(unauth_client, client, admin_client):
    for c in (unauth_client, client, admin_client):
        resp = c.get("/support")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Support &amp; Help Center" in html
        assert "https://github.com/bijjamcharan09-cyber/expense_tracker/issues" in html


def test_guest_settings_menu_and_access_restrictions(unauth_client):
    resp = unauth_client.post("/guest/start", follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert 'id="settings-menu-btn"' in html
    assert 'id="settings-menu-panel"' in html
    # Guests must not see registered-only profile upload/edit or admin links
    assert "Upload profile picture" not in html
    assert "Edit profile" not in html
    assert 'href="/admin"' not in html
    assert 'href="/guest/exit"' in html

    # Backend authorization still blocks guest from /profile and /profile/avatar
    assert unauth_client.get("/profile", follow_redirects=False).status_code == 302
    assert unauth_client.get("/api/profile/avatar").status_code == 401
    assert unauth_client.post("/api/profile/avatar").status_code == 401


def test_avatar_upload_preview_ownership_and_validation(client, other_client, unauth_client, app_instance):
    # Unauthenticated blocked
    assert unauth_client.get("/profile/avatar", follow_redirects=False).status_code == 302
    assert unauth_client.get("/api/profile/avatar").status_code == 401
    assert unauth_client.post("/api/profile/avatar").status_code == 401

    # No avatar yet -> 404 on image route, has_avatar=False on API
    assert client.get("/profile/avatar").status_code == 404
    meta0 = client.get("/api/profile/avatar")
    assert meta0.status_code == 200
    assert meta0.get_json()["has_avatar"] is False

    # Reject invalid file signature (fake PNG / SVG payload)
    bad_resp = client.post(
        "/api/profile/avatar",
        data={"avatar": (io.BytesIO(b"<svg><script>alert(1)</script></svg>"), "evil.png")},
        content_type="multipart/form-data",
    )
    assert bad_resp.status_code == 400
    assert "Unsupported or invalid image" in bad_resp.get_json()["error"]

    # Reject oversized file (> 2 MB)
    oversized = b"\x89PNG\r\n\x1a\n" + (b"0" * (2 * 1024 * 1024 + 10))
    size_resp = client.post(
        "/api/profile/avatar",
        data={"avatar": (io.BytesIO(oversized), "big.png")},
        content_type="multipart/form-data",
    )
    assert size_resp.status_code == 400
    assert "2 MB" in size_resp.get_json()["error"]

    # Valid PNG upload via API
    png_bytes = _make_png_bytes()
    up_resp = client.post(
        "/api/profile/avatar",
        data={"avatar": (io.BytesIO(png_bytes), "avatar.png")},
        content_type="multipart/form-data",
    )
    assert up_resp.status_code == 200
    up_json = up_resp.get_json()
    assert up_json["success"] is True
    assert up_json["avatar_url"].startswith("/profile/avatar?v=")

    # Retrieve own avatar
    img_resp = client.get("/profile/avatar")
    assert img_resp.status_code == 200
    assert img_resp.mimetype == "image/png"
    assert img_resp.data == png_bytes

    # Reflected in dashboard & profile header
    dash_html = client.get("/").get_data(as_text=True)
    assert "/profile/avatar?v=" in dash_html

    # Confirm DB users schema has no base64 or modified columns
    with app_instance.app_context():
        user = db.get_user_by_email("test@example.com")
        owner_id = user["id"]
        cols = [r[1] for r in db.get_db().execute("PRAGMA table_info(users)").fetchall()]
        assert "avatar" not in cols
        assert "avatar_base64" not in cols

    # Strict ownership check: other user cannot access owner's avatar by ID
    assert other_client.get(f"/profile/avatar/{owner_id}").status_code == 403
    assert other_client.get("/profile/avatar").status_code == 404
    assert client.get(f"/profile/avatar/{owner_id}").status_code == 200

    # Replace with JPEG via web form route
    jpg_bytes = _make_jpeg_bytes()
    form_resp = client.post(
        "/profile/avatar",
        data={"avatar": (io.BytesIO(jpg_bytes), "photo.jpg")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert form_resp.status_code == 200
    assert "Profile picture updated successfully" in form_resp.get_data(as_text=True)
    img_resp2 = client.get("/profile/avatar")
    assert img_resp2.status_code == 200
    assert img_resp2.mimetype == "image/jpeg"

    # Delete avatar via API
    del_resp = client.delete("/api/profile/avatar")
    assert del_resp.status_code == 200
    assert del_resp.get_json()["removed"] is True
    assert client.get("/profile/avatar").status_code == 404


def test_profile_name_update_immediately_refreshes_header_and_settings_menu(client):
    res = client.post("/profile", data={"full_name": "Immediate Sync Name"}, follow_redirects=True)
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert html.count("Immediate Sync Name") >= 3  # Header pill, Settings menu card, Profile Details
