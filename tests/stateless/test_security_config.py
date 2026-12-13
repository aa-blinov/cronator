"""Stateless tests for the closed-perimeter hardening in app/config.py,
app/services/user_service.py, app/services/environment.py and the MCP
transport-security helper: secret files, the password floor, PBKDF2
cost, the uv index env and the MCP host allowlist.
"""

import hashlib

import pytest


def _settings(monkeypatch, tmp_path, **overrides):
    from app.config import Settings

    monkeypatch.setenv("ADMIN_PASSWORD", "env-admin-password-123")
    monkeypatch.setenv("SECRET_KEY", "env-secret-key-at-least-32-chars-long!")
    kwargs = {"_env_file": None}
    kwargs.update(overrides)
    return Settings(**kwargs)


def test_secret_file_wins_over_env(monkeypatch, tmp_path):
    """*_FILE (docker secrets / k8s secret volumes) beats the plain env var."""
    secret = tmp_path / "admin_password.txt"
    secret.write_text("file-admin-password-456\n", encoding="utf-8")
    monkeypatch.setenv("ADMIN_PASSWORD_FILE", str(secret))

    settings = _settings(monkeypatch, tmp_path)
    assert settings.admin_password == "file-admin-password-456"


def test_secret_file_unreadable_is_a_hard_error(monkeypatch, tmp_path):
    """A set-but-unreadable *_FILE must fail startup, never fall back."""
    monkeypatch.setenv("ADMIN_PASSWORD_FILE", str(tmp_path / "missing.txt"))

    with pytest.raises(ValueError, match="unreadable"):
        _settings(monkeypatch, tmp_path)


def test_short_admin_password_rejected(monkeypatch, tmp_path):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _settings(monkeypatch, tmp_path, admin_password="short7!")


def test_pbkdf2_cost_floor_and_legacy_hash_still_verifies():
    from app.services.user_service import ITERATIONS, hash_password, verify_password

    assert ITERATIONS >= 600_000

    # A hash written at the old 200k cost must still verify — the stored
    # iteration count, not the current constant, drives verification.
    salt = bytes(range(32))
    dk = hashlib.pbkdf2_hmac("sha256", b"legacy-password", salt, 200_000, dklen=32)
    stored = f"pbkdf2_sha256$200000${salt.hex()}${dk.hex()}"
    assert verify_password("legacy-password", stored)
    assert not verify_password("wrong-password", stored)

    fresh = hash_password("fresh-password-123")
    assert f"pbkdf2_sha256${ITERATIONS}$" in fresh
    assert verify_password("fresh-password-123", fresh)


def test_uv_env_helper(monkeypatch):
    from app.services import environment as environment_module
    from app.services.environment import EnvironmentService

    service = EnvironmentService()
    assert service._uv_env() is None, "unconfigured uv must inherit the ambient env"

    monkeypatch.setattr(
        environment_module.settings, "uv_index_url", "http://mirror.internal/simple"
    )
    env = service._uv_env()
    assert env is not None and env["UV_INDEX_URL"] == "http://mirror.internal/simple"

    monkeypatch.setattr(environment_module.settings, "uv_index_url", "")
    monkeypatch.setattr(environment_module.settings, "uv_no_index", True)
    env = service._uv_env()
    assert env is not None and env["UV_NO_INDEX"] == "true"


def test_mcp_transport_security_helper(monkeypatch):
    from app.config import get_settings
    from app.mcp_server import _transport_security

    monkeypatch.setattr(get_settings(), "mcp_allowed_hosts", "")
    off = _transport_security()
    assert off.enable_dns_rebinding_protection is False

    monkeypatch.setattr(get_settings(), "mcp_allowed_hosts", "cron.example.com, mcp.internal:8080")
    on = _transport_security()
    assert on.enable_dns_rebinding_protection is True
    assert on.allowed_hosts == ["cron.example.com", "mcp.internal:8080"]
