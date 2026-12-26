"""Test isolation from the developer's .env, plus opt-in live-database fixtures.

pydantic-settings gives real environment variables priority over `.env`, so pinning them here
keeps unit tests deterministic no matter what keys a developer has configured locally.
Unit tests never talk to Gemini or a real database.

Database tests (`@pytest.mark.db`) run only with RUN_DB_TESTS=1 (`make test-db`). They use
DATABASE_URL from .env (or TEST_DATABASE_URL) and RESET the biz/carrier data.
"""

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parent


def _dotenv(key: str) -> str:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return ""
    for line in env_file.read_text().splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip().strip('"').strip("'")
    return ""


RUN_DB_TESTS = os.environ.get("RUN_DB_TESTS") == "1"
LIVE_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or (_dotenv("DATABASE_URL") if RUN_DB_TESTS else "")

os.environ["SERVICE_API_KEY"] = ""
os.environ["ADMIN_API_KEY"] = ""
os.environ["GOOGLE_API_KEY"] = ""
os.environ["SMTP_HOST"] = ""
os.environ["DATABASE_URL"] = "postgresql+psycopg://test:test@localhost:1/test"
os.environ["TENANTS_DIR"] = str(ROOT / "tenants")


def pytest_collection_modifyitems(config, items):
    if RUN_DB_TESTS and LIVE_DATABASE_URL:
        return
    reason = "database test: run with RUN_DB_TESTS=1 (make test-db)"
    for item in items:
        if "db" in item.keywords:
            item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(scope="session")
def live_db():
    """Point every service at the live DB and migrate it to head (once per session)."""
    from agent.db import reset_engine as reset_agent
    from alembic import command
    from alembic.config import Config
    from business_api.db import reset_engine as reset_biz
    from carrier_mock.db import reset_engine as reset_carrier

    os.environ["DATABASE_URL"] = LIVE_DATABASE_URL
    reset_biz()
    reset_carrier()
    reset_agent()
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    yield LIVE_DATABASE_URL
    reset_biz()
    reset_carrier()
    reset_agent()


@pytest.fixture(scope="session")
def apps(live_db):
    """(business_client, carrier_client): business-api wired to an in-process carrier-mock."""
    from business_api.carrier import CarrierClient, get_carrier
    from business_api.main import app as business_app
    from carrier_mock.main import app as carrier_app
    from fastapi.testclient import TestClient

    carrier_client = TestClient(carrier_app, base_url="http://carrier")
    business_app.dependency_overrides[get_carrier] = lambda: CarrierClient(carrier_client)
    with TestClient(business_app) as business_client:
        yield business_client, carrier_client
    business_app.dependency_overrides.clear()
