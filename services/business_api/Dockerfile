# Build context: repo root
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# Dependency layer (cached until a pyproject/lock changes)
COPY pyproject.toml uv.lock ./
COPY services/business_api/pyproject.toml services/business_api/pyproject.toml
COPY services/carrier_mock/pyproject.toml services/carrier_mock/pyproject.toml
COPY services/agent/pyproject.toml services/agent/pyproject.toml
COPY evals/pyproject.toml evals/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-workspace --package business-api

# Source
COPY services/business_api services/business_api
RUN uv sync --frozen --no-dev --package business-api

EXPOSE 8000
CMD ["uvicorn", "business_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
