"""Application configuration using pydantic-settings."""

import os
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = "Cronator"
    debug: bool = False
    host: str = "0.0.0.0"
    port: int = 8080

    # Database
    database_url: str = "sqlite+aiosqlite:///./data/cronator.db"

    # Database connection pooling (for PostgreSQL/MySQL)
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_timeout: int = 30
    db_pool_recycle: int = 3600  # Recycle connections after 1 hour
    db_pool_pre_ping: bool = True  # Test connections before using

    # Script git mirror (see app/services/script_git.py). Empty means:
    # fall back to SCRIPT_GIT_REMOTE / SCRIPT_GIT_REPO_DIR env, and only
    # then to the built-in defaults — so nothing needs .env on a fresh
    # install and the Settings UI is the primary place to configure it.
    script_git_remote: str = ""
    script_git_repo_dir: str = ""

    # MCP server for agents (streamable HTTP at /mcp, see app/mcp_server.py).
    # On by default — it is mounted into the FastAPI app, so it starts and
    # stops with the service. MCP_ENABLED=false is the incident kill switch.
    mcp_enabled: bool = True
    # Comma-separated Host header allowlist for /mcp DNS-rebinding
    # protection. Empty keeps the protection off (the endpoint requires
    # verified credentials on every request); set it when the public
    # hostname(s) are known and fixed.
    mcp_allowed_hosts: str = ""

    # Directories
    base_dir: Path = Path(__file__).parent.parent
    scripts_dir: Path = Path("./scripts")
    envs_dir: Path = Path("./envs")
    logs_dir: Path = Path("./logs")
    data_dir: Path = Path("./data")
    artifacts_dir: Path = Path("./data/artifacts")

    @model_validator(mode="after")
    def make_paths_absolute(self) -> "Settings":
        """Convert relative paths to absolute based on base_dir."""
        if not self.scripts_dir.is_absolute():
            self.scripts_dir = self.base_dir / self.scripts_dir
        if not self.envs_dir.is_absolute():
            self.envs_dir = self.base_dir / self.envs_dir
        if not self.logs_dir.is_absolute():
            self.logs_dir = self.base_dir / self.logs_dir
        if not self.data_dir.is_absolute():
            self.data_dir = self.base_dir / self.data_dir
        if not self.artifacts_dir.is_absolute():
            self.artifacts_dir = self.base_dir / self.artifacts_dir

        import warnings

        suppress_config_warnings = bool(os.getenv("SUPPRESS_CONFIG_WARNINGS"))

        # These are copy-pasted verbatim from .env.example often enough that
        # a length check alone doesn't catch them — both placeholders are
        # already 30+ chars, so "SECRET_KEY is too short" never fires. Since
        # SECRET_KEY encrypts sensitive settings at rest (SMTP password,
        # webhook credentials — see settings_service._get_cipher), anyone who
        # forgot to change it is running with a publicly-known key on GitHub.
        # This is a hard failure, not a warning: a warning is easy to miss in
        # container logs and the consequence (silently unencrypted secrets)
        # is worse than a blocked startup.
        placeholder_secrets = {
            "secret_key": "change-me-to-random-256-bit-key-in-production",
            "admin_password": "change-your-admin-password-here",
        }
        for field_name, placeholder in placeholder_secrets.items():
            if getattr(self, field_name) == placeholder:
                raise ValueError(
                    f"{field_name.upper()} is still set to the .env.example placeholder "
                    f"value. Generate a real secret and set it before starting."
                )

        # Hard floor (not a warning): with login lockout as the only
        # throttle, a short admin password is brute-forceable inside
        # one lockout window reset. Mirrors the placeholder rule above.
        if len(self.admin_password) < 8:
            raise ValueError(
                "ADMIN_PASSWORD must be at least 8 characters long. "
                "Generate a long random password before starting."
            )

        if not suppress_config_warnings:
            if not self.database_url or str(self.database_url).startswith("sqlite"):
                warnings.warn(
                    (
                        "DATABASE_URL is not set or points to SQLite; "
                        "use a production database in non-test environments."
                    ),
                    stacklevel=2,
                )

            if len(self.secret_key) < 32:
                warnings.warn(
                    "SECRET_KEY is too short; set a strong random value (32+ chars).",
                    stacklevel=2,
                )

        return self

    # Authentication
    admin_username: str = "admin"
    admin_password: str  # required — no default, must be set via env var
    secret_key: str  # required — no default, must be set via env var

    # SMTP for alerts
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_email: str = ""

    # Execution
    default_timeout: int = 3600  # 1 hour default timeout
    max_log_size: int = 1_000_000  # 1MB max stdout/stderr per execution

    # Artifacts
    max_artifact_size_mb: int = 10  # Maximum size per artifact file
    min_free_space_mb: int = 100  # Minimum free disk space required
    max_filename_length: int = 200  # Maximum filename length

    # Logging
    log_format: str = "human"  # 'human' (default) or 'json'
    log_level: str = "INFO"

    # UV settings
    uv_path: str = "uv"  # path to uv executable
    # Package index for script virtualenvs. Empty = uv's default (PyPI).
    # Set UV_INDEX_URL to an internal mirror in a closed perimeter, or
    # UV_NO_INDEX=true to install only from the local uv cache.
    uv_index_url: str = ""
    uv_no_index: bool = False

    @model_validator(mode="before")
    @classmethod
    def _apply_secret_files(cls, data):
        """Honor <FIELD>_FILE for the sensitive fields (Docker secrets,
        Kubernetes secret volumes): the file's content wins over env.

        A *_FILE that is set but unreadable is a hard error, never a
        silent fallback to a weaker source — falling back to a
        placeholder would be worse than refusing to start.
        """
        if not isinstance(data, dict):
            return data
        for field in ("admin_password", "secret_key", "database_url"):
            file_var = f"{field.upper()}_FILE"
            path = os.getenv(file_var)
            if not path:
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    data[field] = f.read().strip()
            except OSError as exc:
                raise ValueError(f"{file_var} points to an unreadable file: {path}") from exc
        return data

    def ensure_directories(self) -> None:
        """Create required directories if they don't exist."""
        import logging
        import sys

        logger = logging.getLogger(__name__)

        for dir_path in [
            self.scripts_dir,
            self.envs_dir,
            self.logs_dir,
            self.data_dir,
            self.artifacts_dir,
        ]:
            try:
                dir_path.mkdir(parents=True, exist_ok=True)
            except (PermissionError, OSError) as e:
                # Log warning but don't fail - directories might be created externally
                # or have permission issues that don't prevent the app from running
                logger.warning(
                    f"Could not create directory {dir_path}: {e}. "
                    "The directory may already exist or have permission issues."
                )
                # Check if directory exists despite the error
                if not dir_path.exists():
                    # If it doesn't exist and we can't create it, this might be a problem
                    # but we'll continue anyway to allow the app to start
                    print(
                        f"Warning: Directory {dir_path} does not exist "
                        f"and could not be created: {e}",
                        file=sys.stderr,
                    )


_settings_cache: Settings | None = None


def get_settings(reload: bool = False) -> Settings:
    """Get settings instance with optional reload."""
    global _settings_cache
    if _settings_cache is None or reload:
        _settings_cache = Settings()
    return _settings_cache
