FROM python:3.12-slim-bookworm AS builder
WORKDIR /app
RUN python -m pip install --no-cache-dir uv==0.9.26
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev

FROM python:3.12-slim-bookworm
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY docs ./docs
COPY adapters ./adapters
COPY domain ./domain
COPY ml ./ml
COPY services ./services
ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --system --uid 10001 graft
USER graft
CMD ["uvicorn", "services.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
