"""Tests for core.config — Settings validation, properties, and caching."""

import pytest
from pydantic import ValidationError

from core.config import Settings, get_settings


class TestCorsOriginsList:
    def test_splits_comma_separated_origins(self):
        s = Settings(cors_origins="http://localhost:3000,http://localhost:5173")
        assert s.cors_origins_list == ["http://localhost:3000", "http://localhost:5173"]

    def test_strips_whitespace_around_origins(self):
        s = Settings(cors_origins=" http://localhost:3000 , http://localhost:5173 ")
        assert s.cors_origins_list == ["http://localhost:3000", "http://localhost:5173"]

    def test_single_origin(self):
        s = Settings(cors_origins="http://localhost:3000")
        assert s.cors_origins_list == ["http://localhost:3000"]

    def test_empty_string_returns_empty_list(self):
        s = Settings(cors_origins="")
        assert s.cors_origins_list == []

    def test_ignores_blank_entries_between_commas(self):
        s = Settings(cors_origins="http://localhost:3000,,http://localhost:5173")
        assert s.cors_origins_list == ["http://localhost:3000", "http://localhost:5173"]


class TestUseVertexAi:
    def test_false_when_vertex_project_is_empty(self):
        s = Settings(vertex_ai_project="")
        assert s.use_vertex_ai is False

    def test_true_when_vertex_project_is_set(self):
        s = Settings(vertex_ai_project="my-gcp-project")
        assert s.use_vertex_ai is True


class TestSettingsDefaults:
    def test_default_neo4j_uri(self):
        s = Settings()
        assert s.neo4j_uri == "bolt://localhost:7687"

    def test_default_neo4j_username(self):
        s = Settings()
        assert s.neo4j_username == "neo4j"

    def test_default_ports(self):
        s = Settings()
        assert s.api_port == 8000
        assert s.ai_port == 8001

    def test_default_ai_model(self):
        s = Settings()
        assert s.ai_model_name == "gemini-2.0-flash"

    def test_default_embedding_dimension(self):
        s = Settings()
        assert s.embedding_dimension == 768

    def test_gemini_api_key_defaults_to_empty_string(self):
        s = Settings()
        assert s.gemini_api_key == ""


class TestGetSettingsCache:
    def test_returns_settings_instance(self):
        settings = get_settings()
        assert isinstance(settings, Settings)

    def test_is_cached_same_object_on_second_call(self):
        """lru_cache must return the identical object, not a new one."""
        first = get_settings()
        second = get_settings()
        assert first is second

    def test_explicit_construction_creates_independent_instance(self):
        """Direct Settings() must not share identity with get_settings()."""
        cached = get_settings()
        direct = Settings()
        assert cached is not direct


class TestSettingsOverrideViaConstructor:
    def test_override_neo4j_password(self):
        s = Settings(neo4j_password="custom-pass")
        assert s.neo4j_password == "custom-pass"

    def test_override_ports(self):
        s = Settings(api_port=9000, ai_port=9001)
        assert s.api_port == 9000
        assert s.ai_port == 9001

    def test_override_embedding_model(self):
        s = Settings(embedding_model="models/custom-embed")
        assert s.embedding_model == "models/custom-embed"
