"""Dev/test tooling: in-memory business-api + retriever fakes (used by tests, evals and demo mode).

Not used by the production code path. Imports `business_api` (seed builder), which is part of the
uv workspace / local venv but not of the agent Docker image — import lazily.
"""
