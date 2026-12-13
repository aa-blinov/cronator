# Base images and tool downloads are pinned by digest/checksum
# (resolved 2026-12-13) so the build is reproducible and can be
# mirrored into a closed perimeter (docker save/load or a private
# registry). Bump deliberately: update digests, rebuild, and
# re-verify the download checksums below when you do.

# Build stage
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

# Install uv & git (needed for GitPython in tests)
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /usr/local/bin/uv

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Argument to control including dev dependencies
ARG INSTALL_DEV=false

# Install dependencies first (better layer caching)
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_DEV" = "true" ]; then \
    uv sync --frozen --all-extras --no-install-project; \
    else \
    uv sync --frozen --no-dev --no-install-project; \
    fi

# Copy application code
COPY . .

# Install the project
RUN if [ "$INSTALL_DEV" = "true" ]; then \
    uv sync --frozen --all-extras; \
    else \
    uv sync --frozen --no-dev; \
    fi

# Build CSS stage
FROM node:25-slim@sha256:81db02c4b671288a03915da9534dbd54f96d0e7c24d80ccc54f5b36b2e684370 AS css-builder

WORKDIR /app

# Copy package files and templates for content scanning
COPY package.json tailwind.config.js ./
COPY app/static/input.css ./app/static/
COPY app/templates ./app/templates

# Install dependencies and build CSS with caching
RUN --mount=type=cache,target=/root/.npm \
    npm install && \
    npx tailwindcss -i ./app/static/input.css -o ./app/static/output.css --minify


# Runtime stage
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Install dependencies for Oracle client, uv, git, gosu, and nodejs
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    gosu \
    curl \
    wget \
    unzip \
    xz-utils \
    libnsl2 \
    libaio1t64 \
    gcc \
    g++ \
    make \
    libssl-dev \
    python3-dev \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Node.js runtime (for scripts that shell out to it) from a pinned,
# checksum-verified tarball — no curl|bash setup script. Bump
# NODE_VERSION and NODE_SHA256 together from
# https://nodejs.org/dist/v<VERSION>/SHASUMS256.txt.
ARG NODE_VERSION=20.20.2
ARG NODE_SHA256=df770b2a6f130ed8627c9782c988fda9669fa23898329a61a871e32f965e007d
RUN curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" -o /tmp/node.tar.xz \
    && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
    && mkdir -p /usr/local/lib/nodejs \
    && tar -xJf /tmp/node.tar.xz -C /usr/local/lib/nodejs --strip-components=1 \
    && ln -s /usr/local/lib/nodejs/bin/node /usr/local/bin/node \
    && ln -s /usr/local/lib/nodejs/bin/npm /usr/local/bin/npm \
    && ln -s /usr/local/lib/nodejs/bin/npx /usr/local/bin/npx \
    && rm -f /tmp/node.tar.xz

# Install Oracle Instant Client Basic Lite. Oracle serves only the
# unversioned "latest" zip; the pinned checksum (23.26, resolved
# 2026-12-13) is what stops a silent substitution. If Oracle rotates
# the zip this build fails loudly — recompute, bump, rebuild.
ARG ORACLE_CLIENT_SHA256=c36bd3c341cf194fed0a1b71cbd66bfcd37a9d12e1bcfb2c841def272bc9446a
RUN mkdir -p /usr/lib/instantclient/lib && \
    cd /tmp && \
    curl -o instantclient-basiclite.zip https://download.oracle.com/otn_software/linux/instantclient/instantclient-basiclite-linuxx64.zip -SL && \
    echo "${ORACLE_CLIENT_SHA256}  instantclient-basiclite.zip" | sha256sum -c - && \
    unzip instantclient-basiclite.zip && \
    mv instantclient*/* /usr/lib/instantclient/lib/ && \
    rm -rf /tmp/* && \
    # Create symlinks in the lib directory itself
    ln -s /usr/lib/instantclient/lib/libclntsh.so.19.1 /usr/lib/instantclient/lib/libclntsh.so || true && \
    # Create symlinks in /usr/lib for system-wide access
    ln -s /usr/lib/instantclient/lib/libclntsh.so.19.1 /usr/lib/libclntsh.so || true && \
    ln -s /usr/lib/instantclient/lib/libocci.so.19.1 /usr/lib/libocci.so || true && \
    ln -s /usr/lib/instantclient/lib/libociicus.so /usr/lib/libociicus.so || true && \
    ln -s /usr/lib/instantclient/lib/libnnz19.so /usr/lib/libnnz19.so || true && \
    ln -s /lib/x86_64-linux-gnu/libnsl.so.2 /usr/lib/libnsl.so.1 || true && \
    ln -s /lib/x86_64-linux-gnu/libc.so.6 /usr/lib/libresolv.so.2 || true && \
    ln -s /lib64/ld-linux-x86-64.so.2 /usr/lib/ld-linux-x86-64.so.2 || true && \
    ln -s /lib/x86_64-linux-gnu/libaio.so.1t64 /lib/x86_64-linux-gnu/libaio.so.1 || true

COPY --from=ghcr.io/astral-sh/uv@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /usr/local/bin/uv

# Create non-root user
RUN useradd --create-home --shell /bin/bash cronator

WORKDIR /app

# Copy virtual environment and application from builder
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/cronator_lib /app/cronator_lib
COPY --from=builder /app/pyproject.toml /app/
COPY --from=builder /app/alembic /app/alembic
COPY --from=builder /app/alembic.ini /app/
COPY --from=builder /app/CHANGELOG.md /app/CHANGELOG.md
COPY --from=builder /app/LICENSE /app/LICENSE

# Copy built CSS from css-builder stage — only the compiled output is needed at runtime
COPY --from=css-builder /app/app/static/output.css /app/app/static/output.css

# Copy entrypoint script and fix Windows line endings
COPY docker-entrypoint.sh /usr/local/bin/
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && \
    chmod +x /usr/local/bin/docker-entrypoint.sh

# Create directories
RUN mkdir -p /app/scripts /app/envs /app/logs /app/data /app/data/artifacts \
    && chown -R cronator:cronator /app

# Set entrypoint (runs as root to fix permissions, then switches to cronator user)
# Note: We don't set USER cronator here because entrypoint needs to run as root
# The entrypoint script will switch to cronator user before executing the command
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

# Environment variables
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    UV_PYTHON_INSTALL_DIR=/app/envs/.python \
    ORACLE_BASE=/usr/lib/instantclient \
    LD_LIBRARY_PATH=/usr/lib/instantclient \
    TNS_ADMIN=/usr/lib/instantclient \
    ORACLE_HOME=/usr/lib/instantclient

# Expose port
EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD sh -c "python -c \"import os,httpx; httpx.get('http://localhost:' + os.getenv('PORT','8080') + '/health')\"" || exit 1

# `exec` replaces the shell process with uvicorn instead of forking a child
# — without it, SIGTERM (docker stop / compose down) is delivered to the
# shell, not uvicorn, which never runs the FastAPI lifespan shutdown
# (cancelling in-flight executions, killing orphaned env-setup processes).
# Docker just waits out the stop timeout and SIGKILLs everything instead.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}
