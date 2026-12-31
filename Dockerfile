FROM ubuntu:24.04 AS backend-builder

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
      ca-certificates \
      build-essential \
      libpq-dev \
      gcc \
      unixodbc-dev \
      libkrb5-dev \
    && rm -rf /var/lib/apt/lists/*

# Set the working directory in the container for the backend
WORKDIR /app/backend

# Copy only the dependency manifests first so the uv sync layer is cached
# independently of application source changes.
COPY ./backend/pyproject.toml ./backend/uv.lock ./

# Install uv
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv

# Python 3.13 from uv's standalone builds (Ubuntu 24.04 only ships 3.12).
# Installed under /opt/python so the runtime stage can copy it to the same
# path and the venv's interpreter symlink keeps resolving.
ARG PYTHON_VERSION=3.13
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed
RUN uv python install ${PYTHON_VERSION} && \
    uv venv --python ${PYTHON_VERSION} /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# Outbound TLS (LLM providers, data sources) gets post-quantum key exchange
# from the OpenSSL this interpreter links: 3.5+ offers X25519MLKEM768 by
# default (app/core/tls.py). Fail the build, not silently downgrade, if a
# future interpreter build ships an older one.
RUN python -c "import ssl; assert ssl.OPENSSL_VERSION.startswith('OpenSSL ') and ssl.OPENSSL_VERSION_INFO[:2] >= (3, 5), ssl.OPENSSL_VERSION"

# Install locked main deps into the venv; dev group excluded from image.
# The kerberos extra (python-gssapi) enables per-user constrained delegation
# (S4U) for on-prem SQL Server SSO; it builds against libkrb5-dev above.
#
# INSTALL_PII_EXTRA=true also installs the optional `pii` extra: Presidio and a
# small English spaCy model, for detecting names and locations inside the
# backend workers (enterprise PII protection). Off by default — it adds about
# 150 MB and is not needed for pattern rules or when a Presidio service is used
# (`pii.presidio_url`). Build with: --build-arg INSTALL_PII_EXTRA=true
ARG INSTALL_PII_EXTRA=false
# Optional local Qwen training and serving. The first use needs the pinned
# checkpoint available in HF_HOME or a connection to Hugging Face.
ARG INSTALL_DECISION_TRAINING=false
RUN UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --no-dev --no-install-project --extra kerberos \
    $( [ "$INSTALL_PII_EXTRA" = "true" ] && echo "--extra pii" ) \
    $( [ "$INSTALL_DECISION_TRAINING" = "true" ] && echo "--extra decision-training" )

# Isolate the optional training SDK from the application environment.
ARG INSTALL_TINKER=false
COPY ./backend/tinker-requirements.txt ./
RUN mkdir -p /opt/tinker && if [ "$INSTALL_TINKER" = "true" ]; then \
    uv venv --python ${PYTHON_VERSION} /opt/tinker && \
    uv --no-config pip install --python /opt/tinker/bin/python -r tinker-requirements.txt; fi

# httpfs carries DuckDB's OpenSSL crypto: without it DuckDB can read encrypted
# databases but refuses to write them (custom/cached tables are encrypted
# DuckDB files). Shipping it here means the app never downloads it into $HOME
# at runtime, which fails air-gapped and under OpenShift's arbitrary UID.
RUN mkdir -p /opt/duckdb_extensions && python -c "import duckdb; c=duckdb.connect(); c.execute(\"SET extension_directory='/opt/duckdb_extensions'\"); c.execute('INSTALL postgres'); c.execute('INSTALL httpfs')" \
    && chmod -R a+rX,go-w /opt/duckdb_extensions

# pyspark is used only as a Spark Connect client (gRPC to a remote cluster), so
# its ~250 bundled JVM jars (324 MB) never run — the image has no Java. They
# carried most of the image's critical/high CVEs (netty, jackson, avro, ...).
RUN rm -rf /opt/venv/lib/python3*/site-packages/pyspark/jars

# The standalone interpreter ships its own pip (in site-packages and as the
# ensurepip wheel). Nothing uses it: /opt/venv has no pip and deps are installed
# by uv at build time. Removing it keeps pip CVEs out of image scans.
RUN rm -rf /opt/python/cpython-*/lib/python3*/site-packages/pip \
           /opt/python/cpython-*/lib/python3*/site-packages/pip-*.dist-info \
           /opt/python/cpython-*/lib/python3*/ensurepip/_bundled/pip-*.whl \
           /opt/python/cpython-*/bin/pip /opt/python/cpython-*/bin/pip3*

# Copy the full backend source after deps are installed
COPY ./backend /app/backend
RUN rm -f /app/backend/db/app.db

# BOW's own docs, searched by the agent's bow_help tool. In the image so help
# works air-gapped and matches this release; VERSION is copied first so a new
# release never reuses the previous one's cached layer.
COPY ./VERSION /app/VERSION
COPY ./scripts/sync_bow_docs.py /app/scripts/sync_bow_docs.py
RUN python3 /app/scripts/sync_bow_docs.py

# Pre-cache tiktoken encodings for airgapped environments
RUN TIKTOKEN_CACHE_DIR=/opt/tiktoken_cache python3 -c \
    "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base')"

# Install Playwright browser (chromium only to save space). Outside $HOME so any
# runtime UID can read it (OpenShift runs pods as an arbitrary UID that cannot
# enter /home/app).
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN playwright install chromium --with-deps && chmod -R a+rX,go-w /opt/ms-playwright

FROM rust:1-slim-bookworm AS qvd2parquet-builder

WORKDIR /build/qvd2parquet
COPY ./tools/qvd2parquet/Cargo.toml ./tools/qvd2parquet/Cargo.lock ./
# Pre-build dependencies against a stub main so cargo caches the dep graph.
# `cargo clean -p` drops only our crate's artifacts (dependencies stay cached)
# wherever the toolchain keeps them; a hand-written `rm` of target/release/deps
# missed them once cargo 1.100 moved build artifacts, and the stub shipped.
RUN mkdir src && echo 'fn main() {}' > src/main.rs && \
    cargo build --release --locked && \
    cargo clean --release -p qvd2parquet && \
    rm -rf src
COPY ./tools/qvd2parquet/src ./src
# touch: COPY keeps the checkout mtimes, older than the stub build, so cargo
# could otherwise judge the stub up to date. The final check fails the build
# if the stub got through: the real binary exits 2 with a usage line when run
# without arguments, the stub exits 0 silently.
RUN find src -name '*.rs' -exec touch {} + && \
    cargo build --release --locked && \
    strip target/release/qvd2parquet
RUN out="$(./target/release/qvd2parquet 2>&1)"; rc=$?; \
    if [ "$rc" -ne 2 ] || ! printf '%s\n' "$out" | grep -q '^usage: '; then \
        echo "qvd2parquet: built binary is not the real converter (exit=$rc, output='$out')" >&2; \
        exit 1; \
    fi

FROM ubuntu:24.04 AS frontend-builder

ENV DEBIAN_FRONTEND=noninteractive

# Install Node.js 22 and prepare environment
RUN apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg && \
    mkdir -p /etc/apt/keyrings && \
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    apt-get install -y --no-install-recommends nodejs git && \
    npm install --global yarn@1.22.22 && \
    rm -rf /var/lib/apt/lists/*

# Set the working directory in the container for the frontend
WORKDIR /app

# Copy the VERSION and config file first so they can be used by Nuxt
COPY ./VERSION /app/VERSION
COPY ./bow-config.yaml /app/bow-config.yaml

# Copy the frontend directory contents
COPY ./frontend /app/frontend

# `frontend/plugins/i18n.ts` imports `../../locales/*.json` at build time,
# so the repo-root `locales/` dir must be present for Rollup to resolve them.
COPY ./locales /app/locales

# Set working directory for frontend
WORKDIR /app/frontend

# Install frontend dependencies and build the project
RUN yarn install --frozen-lockfile

# Download vendored JS libraries for airgapped artifact rendering
COPY ./scripts/download-vendor-libs.sh /app/scripts/download-vendor-libs.sh
RUN bash /app/scripts/download-vendor-libs.sh /app/frontend/public/libs

# `nuxt generate` produces a fully static SPA under .output/public, which
# FastAPI serves directly in production (see backend/app/core/spa.py).
# This replaces the previous `yarn build` + Node runtime pattern.
RUN yarn generate

FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive

# Install Python runtime and minimal system libs. Node.js is no longer
# needed at runtime: the frontend is pre-generated as static files by the
# frontend-builder stage and served directly by FastAPI.
# Bump APT_REFRESH to force a fresh `apt-get upgrade` past the registry
# build cache when Trivy flags an OS package that already has a fix.
ARG APT_REFRESH=2026-12-10
RUN echo "apt refresh: ${APT_REFRESH}" && \
    apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg git openssh-client tini libpq5 vim-tiny tshark libseccomp2 && \
    # Kerberos runtime for Windows Integrated auth to SQL Server: GSSAPI libs
    # for the ODBC driver / python-gssapi, plus kinit/klist for keytab ops.
    # Mount /etc/krb5.conf and a keytab (see docs/sql-server-kerberos.md).
    apt-get install -y --no-install-recommends krb5-user libgssapi-krb5-2 && \
    curl -sSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg && \
    ARCH="$(dpkg --print-architecture)" && \
    echo "deb [arch=${ARCH} signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/ubuntu/24.04/prod noble main" > /etc/apt/sources.list.d/microsoft-prod-24.04.list && \
    apt-get update && \
    ACCEPT_EULA=Y apt-get install -y --no-install-recommends unixodbc tdsodbc freetds-dev && \
    (ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 || echo "WARN: msodbcsql18 not available for ${ARCH}") && \
    if [ "${ARCH}" = "amd64" ]; then \
      echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/ubuntu/22.04/prod jammy main" > /etc/apt/sources.list.d/microsoft-prod-22.04.list && \
      printf 'Package: *\nPin: origin packages.microsoft.com\nPin: release n=jammy\nPin-Priority: 100\n\nPackage: msodbcsql17\nPin: origin packages.microsoft.com\nPin: release n=jammy\nPin-Priority: 900\n' > /etc/apt/preferences.d/microsoft-odbc && \
      apt-get update && \
      (ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql17 || echo "WARN: msodbcsql17 install failed"); \
    fi && \
    # PPTX/DOCX to PDF to PNG: slide previews (slides mode) and the read_file
    # vision fallback for Office documents that yield no extractable text.
    # Both modules are required — libreoffice-core ships the soffice binary and
    # the UNO framework, but each format's import filter lives with its
    # application module (Writer's WordprocessingML filter is in
    # libreoffice-writer, Impress's in libreoffice-impress). With one missing,
    # type detection still succeeds and the load then fails with
    # "source file could not be loaded".
    apt-get install -y --no-install-recommends libreoffice-impress libreoffice-writer poppler-utils && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# Oracle Instant Client (Basic Light) lets python-oracledb run in "thick"
# mode, which the backend enables at startup whenever these libraries are
# present (see init_thick_mode_if_available in oracledb_client.py). Thin mode
# cannot reach Oracle servers older than 12.1, accounts with 10G-only
# password verifiers (DPY-3015), or Native Network Encryption (DPY-4011
# "connection reset by peer"); thick mode handles all of these and is a
# superset of thin. Pinned to 19c rather than 23c because the 19c client
# connects to servers 11.2+ while 23c requires 19+. Install failure is
# non-fatal so airgapped builds still succeed (the driver stays thin).
RUN ARCH="$(dpkg --print-architecture)" && \
    case "${ARCH}" in \
      amd64) IC_ARCH="linux.x64"; GNU_TRIPLET="x86_64-linux-gnu" ;; \
      arm64) IC_ARCH="linux.arm64"; GNU_TRIPLET="aarch64-linux-gnu" ;; \
      *) IC_ARCH="" ;; \
    esac && \
    if [ -n "${IC_ARCH}" ]; then \
      apt-get update && \
      apt-get install -y --no-install-recommends libaio1t64 unzip && \
      ln -sf "/usr/lib/${GNU_TRIPLET}/libaio.so.1t64" "/usr/lib/${GNU_TRIPLET}/libaio.so.1" && \
      (curl -fsSL -o /tmp/instantclient.zip \
         "https://download.oracle.com/otn_software/linux/instantclient/1928000/instantclient-basiclite-${IC_ARCH}-19.28.0.0.0dbru.zip" && \
       mkdir -p /opt/oracle && \
       unzip -q /tmp/instantclient.zip -d /opt/oracle && \
       ln -s /opt/oracle/instantclient_19_28 /opt/oracle/instantclient && \
       echo /opt/oracle/instantclient > /etc/ld.so.conf.d/oracle-instantclient.conf && \
       ldconfig \
       || echo "WARN: Oracle Instant Client install failed; python-oracledb stays in thin mode") && \
      rm -f /tmp/instantclient.zip && \
      apt-get clean && rm -rf /var/lib/apt/lists/*; \
    else \
      echo "WARN: no Oracle Instant Client build for ${ARCH}; python-oracledb stays in thin mode"; \
    fi

RUN groupadd -r app \
    && useradd -r -g app -m -d /home/app -s /usr/sbin/nologin app \
    && mkdir -p /home/app /app/backend/db /app/frontend \
    && chown -R app:app /app /home/app

# Copy the Python interpreter, virtual environment and application code
COPY --from=backend-builder /opt/python /opt/python
COPY --from=backend-builder --chown=app:app /opt/tinker /opt/tinker
COPY --from=backend-builder --chown=app:app /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=backend-builder /opt/duckdb_extensions /opt/duckdb_extensions
ENV BOW_DUCKDB_EXTENSION_DIR=/opt/duckdb_extensions
COPY --from=backend-builder --chown=app:app /app/backend /app/backend
# Administrator-installable remote readers; never auto-installed on target hosts.
COPY ./tools/remote_server /app/tools/remote_server

# Streaming QVD → Parquet converter (bounded RAM; replaces in-process qvdrs wheel)
COPY --from=qvd2parquet-builder /build/qvd2parquet/target/release/qvd2parquet /usr/local/bin/qvd2parquet

# Copy pre-cached tiktoken encodings for airgapped environments
COPY --from=backend-builder --chown=app:app /opt/tiktoken_cache /opt/tiktoken_cache
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken_cache

# Copy Playwright browser binaries from builder (world-readable, outside $HOME)
COPY --from=backend-builder /opt/ms-playwright /opt/ms-playwright
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

# Install Playwright system dependencies (runtime libs only, no browser download)
RUN playwright install-deps chromium

# Copy demo data sources (SQLite/DuckDB files for demo databases)
COPY --chown=app:app ./backend/demo-datasources /app/backend/demo-datasources

# Copy the generated static SPA (nuxt generate output includes all public/
# assets — libs, artifact-sandbox.html, icons, etc. — copied automatically).
COPY --from=frontend-builder --chown=app:app /app/frontend/.output/public /app/frontend/dist

# Keep the legacy public paths available for backend headless browser
# rendering code that reads files from disk (not over HTTP).
COPY --from=frontend-builder --chown=app:app /app/frontend/public/artifact-sandbox.html /app/frontend/public/artifact-sandbox.html
COPY --from=frontend-builder --chown=app:app /app/frontend/public/libs /app/frontend/public/libs

# Download RDS/Aurora CA certificate bundle for IAM auth SSL verification
RUN mkdir -p /app/certs && \
    curl -sSL -o /app/certs/rds-combined-ca-bundle.pem \
      https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem

# Create directories that the application needs to write to
# These paths match volume mounts in docker-compose.yaml; they must exist with
# app-user ownership so Docker seeds named volumes with writable perms on first run.
# OpenShift runs the container as an arbitrary UID whose only group is 0: giving
# group 0 the owner's rights on $HOME and the runtime-writable folders lets that
# UID write what the `app` user writes (keys, logs, uploads, sqlite db, ~/.duckdb),
# while plain Docker still runs as `app`. Application code and the SPA stay
# read-only for group 0, since the app runs model-written code.
RUN mkdir -p /app/backend/uploads/files /app/backend/uploads/branding \
             /app/backend/branding_uploads /app/backend/logs /app/backend/data \
             /app/backend/db && \
    chown -R app:0 /app /home/app && \
    chmod -R g=u /home/app /app/backend/uploads /app/backend/branding_uploads \
                 /app/backend/logs /app/backend/data /app/backend/db

WORKDIR /app

COPY --chown=app:app ./VERSION /app/VERSION
COPY --chown=app:app ./start.sh /app/start.sh
COPY --chown=app:app ./bow-config.yaml /app/bow-config.yaml
# Release notes served by /api/changelog (backend runs from /app/backend, so
# repo root maps to /app). Keep this so the "What's New" menu works in the image.
COPY --chown=app:app ./CHANGELOG.md /app/CHANGELOG.md

# Set executable permissions for start.sh
RUN chmod +x /app/start.sh

ENV ENVIRONMENT=production
ENV GIT_PYTHON_REFRESH=quiet

ENV PYTHONUNBUFFERED=1
ENV PYTHONIOENCODING=UTF-8
ENV HOME=/home/app

# Tell FastAPI to serve the generated SPA from disk.
ENV SERVE_FRONTEND=1
ENV FRONTEND_DIST_DIR=/app/frontend/dist

# Expose the uvicorn port (documentational).
EXPOSE 3000

# Healthcheck against /health so failures reflect backend readiness, not
# just the static SPA index (which would always 200 even if uvicorn was wedged).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS http://localhost:3000/health || exit 1

USER app

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/bin/bash", "start.sh"]
