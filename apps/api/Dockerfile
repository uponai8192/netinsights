FROM python:3.12-slim

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Create a non-root runtime user (uid 1000 — outside the typical system-
# user range, matches the convention shipped by most slim base images).
# Celery refuses to start cleanly as root without --uid override and
# emits a SecurityWarning that's hard to miss in worker logs; running
# the API as non-root is also defense-in-depth (any RCE in a route
# handler doesn't land as root). Apps that bind to ports <1024 would
# need extra setup — we expose 8000, so a plain non-root works.
RUN useradd --create-home --uid 1000 --shell /bin/bash appuser

WORKDIR /app

# Copy dependency manifests first (layer-cache friendly)
COPY pyproject.toml uv.lock ./

# Install production dependencies only (no dev extras). Runs as root
# (default) so the venv lands writable for the install; we chown to
# appuser afterward so the runtime user can read the venv binaries
# (uvicorn, celery, alembic) without write perms.
RUN uv sync --no-dev --frozen

# Copy application source with --chown so the bytecode caches Python
# may write at runtime land in appuser-owned directories.
COPY --chown=appuser:appuser app/ ./app/
COPY --chown=appuser:appuser alembic/ ./alembic/
COPY --chown=appuser:appuser alembic.ini ./

# Sweep ownership of /app (catches the dependency-install artifacts
# from the RUN above + any pip-cache lingerings).
RUN chown -R appuser:appuser /app

ENV PATH="/app/.venv/bin:$PATH"

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
