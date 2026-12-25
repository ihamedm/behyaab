"""Tests for the health endpoint and app setup."""

from fastapi.testclient import TestClient

from behyaab.config import Settings
from behyaab.main import create_app


def test_health_ok():
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert "environment" in body
    assert "uptime_seconds" in body


def test_settings_defaults():
    settings = Settings.from_env()
    assert settings.app_name == "behyaab"
    assert settings.log_level == "INFO"
    assert settings.embedding_model == "Xenova/multilingual-e5-small"


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("BEHYAAB_ENV", "production")
    monkeypatch.setenv("BEHYAAB_DEBUG", "true")
    settings = Settings.from_env()
    assert settings.environment == "production"
    assert settings.debug is True
