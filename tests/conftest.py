"""Shared pytest fixtures for the Latzu test suite."""

from unittest.mock import AsyncMock, patch

import pytest

from core.config import Settings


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
