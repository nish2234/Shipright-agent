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
RUN uv sync --frozen --no-dev --no-install-workspace --package carrier-mock

# Source
COPY services/carrier_mock services/carrier_mock
RUN uv sync --frozen --no-dev --package carrier-mock

EXPOSE 8001
CMD ["uvicorn", "carrier_mock.main:app", "--host", "0.0.0.0", "--port", "8001"]
