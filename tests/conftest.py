"""Shared pytest fixtures for the Latzu test suite."""

from unittest.mock import AsyncMock, patch

import pytest

from core.config import Settings


# Strip the developer's `.env`-driven env vars so default-value assertions
# are stable regardless of local credentials. Applied to every test.
_ENV_VARS_TO_STRIP = (
    "NEO4J_URI",
    "NEO4J_USERNAME",
    "NEO4J_PASSWORD",
    "GEMINI_API_KEY",
    "VERTEX_AI_PROJECT",
    "VERTEX_AI_LOCATION",
    "AI_PROVIDER",
    "AI_MODEL_NAME",
    "AGENT_MODEL_NAME",
    "CONTENT_MODEL_NAME",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSION",
    "JWT_SECRET",
    "API_PORT",
    "AI_PORT",
    "CORS_ORIGINS",
    "STRIPE_API_KEY",
    "CRON_SECRET",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """Run every test with a clean env: no `.env` file lookup, no leaked vars."""
    for name in _ENV_VARS_TO_STRIP:
        monkeypatch.delenv(name, raising=False)
    # Point Settings at a non-existent .env so it never loads the dev one.
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def fake_settings() -> Settings:
    """Return a Settings instance with safe dummy values (no real credentials)."""
    return Settings(
        neo4j_uri="bolt://localhost:7687",
        neo4j_username="neo4j",
        neo4j_password="test-password",
        gemini_api_key="fake-gemini-key",
        vertex_ai_project="",
        vertex_ai_location="us-central1",
        ai_model_name="gemini-2.0-flash",
        embedding_model="models/text-embedding-004",
        embedding_dimension=768,
        api_port=8000,
        ai_port=8001,
        cors_origins="http://localhost:3000,http://localhost:5173",
    )


@pytest.fixture(autouse=False)
def mock_settings(fake_settings):
    """Patch get_settings() globally so no .env file is required during tests."""
    with patch("core.config.get_settings", return_value=fake_settings):
        yield fake_settings


@pytest.fixture
def mock_run_query():
    """Patch core.db.run_query with an AsyncMock returning an empty list by default."""
    with patch("core.db.run_query", new_callable=AsyncMock) as mock:
        mock.return_value = []
        yield mock


@pytest.fixture
def mock_run_write():
    """Patch core.db.run_write with an AsyncMock returning an empty list by default."""
    with patch("core.db.run_write", new_callable=AsyncMock) as mock:
        mock.return_value = []
        yield mock


@pytest.fixture
def mock_db(mock_run_query, mock_run_write):
    """Combined fixture that patches both run_query and run_write."""
    return {"run_query": mock_run_query, "run_write": mock_run_write}
