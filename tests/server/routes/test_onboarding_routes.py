"""Regression coverage for the vendor-neutral first-run flow."""

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from aegisops.auth.context import AuthUser
from aegisops.server.routes import onboarding


@pytest.fixture
def app_client():
    app = FastAPI()

    @app.middleware("http")
    async def fixture_auth(request: Request, call_next):
        role = request.headers.get("x-role", "admin")
        if role != "anonymous":
            request.state.auth_user = AuthUser(
                id=request.headers.get("x-user", "first-admin"),
                username="fixture-user", role=role, status="active", must_reset_password=False,
            )
        return await call_next(request)

    app.include_router(onboarding.router, prefix="/api/onboarding")
    return TestClient(app)


def test_fresh_status_reads_no_credentials_without_a_default(app_client, monkeypatch):
    monkeypatch.setattr(onboarding.Storage, "read", AsyncMock(return_value=None))
    monkeypatch.setattr(onboarding.Config, "resolve_default_llm", AsyncMock(return_value=None))
    get_key = Mock(side_effect=AssertionError("No configured provider to check"))
    write = AsyncMock(side_effect=AssertionError("Status must not write"))
    monkeypatch.setattr(onboarding, "get_api_key", get_key)
    monkeypatch.setattr(onboarding.Storage, "write", write)
    assert app_client.get("/api/onboarding/status").json() == {"completed": False, "dismissed": False}
    get_key.assert_not_called()
    write.assert_not_awaited()


@pytest.mark.parametrize("saved_key, inline_key, expected", [("dummy", None, True), (None, "dummy", True), (None, None, False)])
def test_status_keeps_legacy_dismissal_and_only_checks_configured_provider(app_client, monkeypatch, saved_key, inline_key, expected):
    legacy = {"dismissed": True, "intel": {"threatbook_api_key": "must-not-return"}}
    read = AsyncMock(return_value=legacy)
    monkeypatch.setattr(onboarding.Storage, "read", read)
    monkeypatch.setattr(onboarding.Config, "resolve_default_llm", AsyncMock(return_value={
        "provider_id": "example-provider", "model_id": "example-model",
    }))
    get_key = Mock(return_value=saved_key)
    monkeypatch.setattr(onboarding, "get_api_key", get_key)
    monkeypatch.setattr(onboarding, "_get_inline_provider_api_key", Mock(return_value=inline_key))
    assert app_client.get("/api/onboarding/status").json() == {"completed": expected, "dismissed": True}
    get_key.assert_called_once_with("example-provider")
    read.assert_awaited_once_with(["onboarding", "draft", "first-admin"])


def test_dismissal_only_writes_per_user_preference(app_client, monkeypatch):
    data = {}
    async def write(key, value):
        data[tuple(key)] = value
    async def read(key):
        return data.get(tuple(key))
    monkeypatch.setattr(onboarding.Storage, "write", write)
    monkeypatch.setattr(onboarding.Storage, "read", read)
    monkeypatch.setattr(onboarding.Config, "resolve_default_llm", AsyncMock(return_value=None))
    assert app_client.post("/api/onboarding/dismiss").json() == {"dismissed": True}
    assert app_client.get("/api/onboarding/status").json()["dismissed"] is True
    assert app_client.get("/api/onboarding/status", headers={"x-user": "second-admin"}).json()["dismissed"] is False
    assert data == {("onboarding", "draft", "first-admin"): {"dismissed": True}}


@pytest.mark.parametrize("method,path", [("GET", "draft"), ("POST", "draft"), ("POST", "validate"), ("POST", "apply")])
def test_retired_wizard_routes_are_not_available(app_client, method, path):
    assert app_client.request(method, f"/api/onboarding/{path}").status_code == 404


def test_anonymous_user_cannot_access_guide_status_or_preference(app_client):
    headers = {"x-role": "anonymous"}
    assert app_client.get("/api/onboarding/status", headers=headers).status_code == 401
    assert app_client.post("/api/onboarding/dismiss", headers=headers).status_code == 401
