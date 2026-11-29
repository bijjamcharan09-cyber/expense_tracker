"""Tests for Release 1 Admin Portal frontend pages, API endpoints, and strict RBAC."""
import logging
import pytest


def _register_and_login(app, email, role="user", full_name="Test User"):
    from app import db
    from app.auth import hash_password

    with app.app_context():
        uid = db.create_user(
            full_name=full_name,
            email=email,
            password_hash=hash_password("StrongPass123!"),
            role=role,
            is_active=1,
        )
    client = app.test_client()
    resp = client.post(
        "/api/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert resp.status_code == 200
    return client, uid


ADMIN_VIEW_ROUTES = [
    "/admin",
    "/admin/health",
    "/admin/database",
    "/admin/audit-logs",
    "/admin/logs",
    "/admin/security",
    "/admin/backups",
    "/admin/migrations",
]

ADMIN_GET_APIS = [
    "/api/admin/overview",
    "/api/admin/health",
    "/api/admin/database",
    "/api/admin/audit-logs",
    "/api/admin/audit-logs/actions",
    "/api/admin/logs",
    "/api/admin/security",
    "/api/admin/backups",
    "/api/admin/migrations",
]


def test_admin_pages_and_apis_allow_admin_only(app_instance):
    app = app_instance
    admin_client, _ = _register_and_login(app, "admin_r1@example.com", role="admin", full_name="Admin One")
    user_client, _ = _register_and_login(app, "user_r1@example.com", role="user", full_name="Regular User")
    anon_client = app.test_client()

    for route in ADMIN_VIEW_ROUTES:
        r_admin = admin_client.get(route)
        assert r_admin.status_code == 200, f"Admin failed on {route}"
        assert "Admin Portal" in r_admin.get_data(as_text=True)

        r_user = user_client.get(route)
        assert r_user.status_code == 403, f"Standard user was not blocked on {route}"

        r_anon = anon_client.get(route)
        assert r_anon.status_code in (302, 401), f"Unauth user was not redirected on {route}"

    for api_path in ADMIN_GET_APIS:
        r_admin = admin_client.get(api_path)
        assert r_admin.status_code == 200, f"Admin API failed on {api_path}: {r_admin.get_data(as_text=True)}"

        r_user = user_client.get(api_path)
        assert r_user.status_code == 403, f"Standard user API was not blocked on {api_path}"

        r_anon = anon_client.get(api_path)
        assert r_anon.status_code == 401, f"Unauth API was not blocked on {api_path}"


def test_non_admin_dashboard_hides_admin_links(app_instance):
    app = app_instance
    user_client, _ = _register_and_login(app, "normal_ui@example.com", role="user", full_name="Normal User")
    resp = user_client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'href="/admin"' not in html


def test_admin_database_health_security_and_logs(app_instance):
    app = app_instance
    admin_client, _ = _register_and_login(app, "admin_obs@example.com", role="admin", full_name="Obs Admin")

    # Emit a log entry and verify sanitization
    logging.getLogger("expense_tracker.test").error("Simulated error event for admin log check")

    h = admin_client.get("/api/admin/health").get_json()
    assert h["status"] in ("healthy", "warning")
    assert h["database"]["connected"] is True
    assert h["database"]["tables_ok"] is True

    db_stats = admin_client.get("/api/admin/database").get_json()
    assert db_stats["table_count"] >= 10
    assert db_stats["index_count"] >= 1
    assert any(t["name"] == "users" for t in db_stats["tables"])

    sec = admin_client.get("/api/admin/security").get_json()
    assert "rate_limiting" in sec
    assert sec["session_security"]["cookie_httponly"] is True
    assert sec["security_counts"].get("login", 0) >= 1

    logs = admin_client.get("/api/admin/logs?level=ERROR").get_json()
    assert any("Simulated error event" in item["message"] for item in logs["logs"])


def test_admin_audit_logs_search_and_pagination(app_instance):
    app = app_instance
    admin_client, _ = _register_and_login(app, "admin_audit@example.com", role="admin", full_name="Audit Admin")
    resp = admin_client.get("/api/admin/audit-logs?q=login&page=1&per_page=5")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["pagination"]["per_page"] == 5
    assert any("login" in item["action"] for item in data["audit_logs"])


def test_admin_backup_confirmation_create_and_verify(app_instance, tmp_path, monkeypatch):
    app = app_instance
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    admin_client, _ = _register_and_login(app, "admin_bkp@example.com", role="admin", full_name="Backup Admin")
    user_client, _ = _register_and_login(app, "user_bkp@example.com", role="user", full_name="User Bkp")

    # Non-admin blocked
    assert user_client.post("/api/admin/backups", json={"confirm": True}).status_code == 403

    # Missing confirmation rejected
    r_noconf = admin_client.post("/api/admin/backups", json={})
    assert r_noconf.status_code == 400

    # Valid backup
    r_ok = admin_client.post("/api/admin/backups", json={"confirm": True})
    assert r_ok.status_code == 201
    bkp = r_ok.get_json()
    assert bkp["success"] is True
    assert bkp["filename"].endswith(".db")

    # Verify backup
    r_ver = admin_client.post("/api/admin/backups/verify", json={"filename": bkp["filename"]})
    assert r_ver.status_code == 200
    assert r_ver.get_json()["integrity_ok"] is True

    # Reject path traversal
    r_trav = admin_client.post("/api/admin/backups/verify", json={"filename": "../tracker.db"})
    assert r_trav.status_code == 400


def test_admin_migrations_endpoint(app_instance):
    app = app_instance
    admin_client, _ = _register_and_login(app, "admin_mig@example.com", role="admin", full_name="Mig Admin")
    resp = admin_client.get("/api/admin/migrations")
    assert resp.status_code == 200
    data = resp.get_json()
    assert "migrations" in data
    assert data["applied_count"] >= 0
