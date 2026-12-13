"""Closed-perimeter hardening, exercised over real HTTP with real users.

Like test_rbac_enforcement.py, these remove the test_client blanket
override on verify_credentials so role- and token-mode-based rules see
the genuine credentials. Covers: environment_vars redaction for viewers
(REST list/get/version), scoped read-only API tokens, and the Secure
session cookie behind a TLS-terminating proxy.
"""

import base64

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import page_admin, page_user, verify_credentials
from app.main import app as fastapi_app
from app.services.api_token_service import create_token
from app.services.user_service import create_user

pytestmark = pytest.mark.asyncio


def _basic(username: str, password: str) -> dict:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
async def real_auth_client(test_client):
    del fastapi_app.dependency_overrides[verify_credentials]
    del fastapi_app.dependency_overrides[page_user]
    del fastapi_app.dependency_overrides[page_admin]
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    fastapi_app.dependency_overrides[verify_credentials] = lambda: "test_user"


async def test_viewer_never_receives_env_values(
    test_client, real_auth_client, tmp_path, monkeypatch
):
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")
    await create_user("redact-viewer", "viewer-password-123", role="viewer")
    await create_user("redact-admin", "admin-password-123", role="admin")

    viewer = _basic("redact-viewer", "viewer-password-123")
    admin = _basic("redact-admin", "admin-password-123")

    # Create through the real-auth client: real_auth_client removed the
    # blanket override before the test body runs, so test_client's
    # default "admin:admin" header would no longer authenticate.
    created = await real_auth_client.post(
        "/api/scripts",
        json={
            "name": "redaction-target",
            "content": "print('x')\n",
            "environment_vars": "API_KEY=top-secret-value\nMODE=prod\n",
        },
        headers=admin,
    )
    assert created.status_code == 201, created.text
    script_id = created.json()["id"]

    # Detail + list + version: values blanked for the viewer...
    resp = await real_auth_client.get(f"/api/scripts/{script_id}", headers=viewer)
    assert resp.status_code == 200
    assert resp.json()["environment_vars"] == ""
    assert "top-secret-value" not in resp.text

    resp = await real_auth_client.get("/api/scripts", headers=viewer)
    assert "top-secret-value" not in resp.text

    resp = await real_auth_client.get(f"/api/scripts/{script_id}/versions/1", headers=viewer)
    assert resp.status_code == 200
    assert resp.json()["environment_vars"] == ""
    assert "top-secret-value" not in resp.text

    # ...and intact for an admin (the editor needs the real values).
    resp = await real_auth_client.get(f"/api/scripts/{script_id}", headers=admin)
    assert "top-secret-value" in resp.json()["environment_vars"]


async def test_readonly_token_authenticates_but_cannot_mutate(
    test_client, real_auth_client, script_factory
):
    script = await script_factory(name="token-mode-target", enabled=True)
    _, ro_plain = await create_token("ro-monitor", created_by="test", mode="read-only")
    _, admin_plain = await create_token("full-admin", created_by="test", mode="admin")

    ro = {"Authorization": f"Bearer {ro_plain}"}
    resp = await real_auth_client.get("/api/scripts", headers=ro)
    assert resp.status_code == 200, resp.text

    resp = await real_auth_client.post(f"/api/scripts/{script.id}/toggle", headers=ro)
    assert resp.status_code == 403

    resp = await real_auth_client.post(
        "/api/scripts",
        json={"name": "ro-should-fail", "content": "print(1)\n"},
        headers=ro,
    )
    assert resp.status_code == 403

    # Full-access token keeps the historical behavior.
    full = {"Authorization": f"Bearer {admin_plain}"}
    resp = await real_auth_client.post(f"/api/scripts/{script.id}/toggle", headers=full)
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False


async def test_token_modes_survive_the_api_and_revoke_records_actor(
    test_client, real_auth_client, tmp_path, monkeypatch
):
    from app.api import scripts as scripts_api

    monkeypatch.setattr(scripts_api.settings, "scripts_dir", tmp_path / "scripts")
    await create_user("token-admin", "admin-password-123", role="admin")
    admin = _basic("token-admin", "admin-password-123")

    resp = await real_auth_client.post(
        "/api/tokens", json={"name": "scoped-ro", "mode": "read-only"}, headers=admin
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mode"] == "read-only"
    assert body["created_by"] == "token-admin"

    resp = await real_auth_client.get("/api/tokens", headers=admin)
    listed = {t["name"]: t for t in resp.json()}
    assert listed["scoped-ro"]["mode"] == "read-only"
    assert listed["scoped-ro"]["revoked_by"] is None

    resp = await real_auth_client.delete(f"/api/tokens/{body['id']}", headers=admin)
    assert resp.status_code == 204

    resp = await real_auth_client.get("/api/tokens", headers=admin)
    listed = {t["name"]: t for t in resp.json()}
    assert listed["scoped-ro"]["revoked_by"] == "token-admin"


async def test_session_cookie_secure_only_behind_tls(test_client):
    await create_user("cookie-admin", "admin-password-123", role="admin")
    form = {"username": "cookie-admin", "password": "admin-password-123"}

    plain = await test_client.post("/login", data=form)
    assert plain.status_code == 303
    assert "Secure" not in plain.headers.get("set-cookie", "")

    proxied = await test_client.post("/login", data=form, headers={"X-Forwarded-Proto": "https"})
    assert proxied.status_code == 303
    assert "Secure" in proxied.headers.get("set-cookie", "")
