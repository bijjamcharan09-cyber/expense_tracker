"""Tests for shared responsive header, role badges, and UI layout integrity."""


def test_dashboard_header_and_role_badges(client, admin_client):
    user_resp = client.get("/")
    assert user_resp.status_code == 200
    user_html = user_resp.get_data(as_text=True)
    assert 'class="app-header"' in user_html
    assert 'class="brand-logo"' in user_html
    assert 'id="balance-line"' in user_html
    assert 'class="header-account-group"' in user_html
    assert 'badge-user' in user_html
    assert 'USER' in user_html
    assert 'class="tx-table"' in user_html
    assert 'href="/admin"' not in user_html

    admin_resp = admin_client.get("/")
    assert admin_resp.status_code == 200
    admin_html = admin_resp.get_data(as_text=True)
    assert 'badge-admin' in admin_html
    assert 'ADMIN' in admin_html
    assert 'href="/admin"' in admin_html
    assert 'href="/profile"' in admin_html
    assert 'href="/logout"' in admin_html


def test_release2_pages_use_shared_responsive_header(client):
    for route in ("/budgets", "/recurring", "/goals", "/subscriptions", "/forecast", "/notifications", "/profile"):
        resp = client.get(route)
        assert resp.status_code == 200, f"Failed on {route}"
        html = resp.get_data(as_text=True)
        assert 'class="app-header"' in html
        assert 'class="brand-logo"' in html
        assert 'class="user-pill"' in html
        assert 'data-pwa-install' in html


def test_guest_dashboard_responsive_header_and_banner(unauth_client):
    resp = unauth_client.post("/guest/start", follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'class="guest-banner"' in html
    assert 'class="app-header"' in html
    assert 'Guest Explorer' in html
    assert 'data-pwa-install' in html
