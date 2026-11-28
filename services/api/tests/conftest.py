"""Shared API fixtures with a real, limited PostgreSQL login."""

from os import environ

import pytest
from fastapi.testclient import TestClient

from services.api.app import create_app
from services.api.config import Config


@pytest.fixture
def config():
    if not (url := environ.get("GRAFT_TEST_DATABASE_URL")):
        pytest.skip("Set GRAFT_TEST_DATABASE_URL to a migrated, seeded test database")
    return Config(
        database_url=url,
        session_secret="week-one-api-test-session-key-only",
        environment="development",
        identity_mode="development",
    )


@pytest.fixture
def client(config):
    with TestClient(create_app(config)) as http:
        yield http
