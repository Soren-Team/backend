"""Public demo request endpoint tests."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from soren_api.core.rate_limit import TokenBucketLimiter
from soren_api.demo_requests.repo import get_demo_request_repository
from soren_api.demo_requests.router import get_demo_limiter
from soren_api.demo_requests.schemas import CONSENT_VERSION, DemoRequestIn
from soren_api.main import create_app

URL = "/api/v1/public/demo-requests"
CREATED_ID = UUID("00000000-0000-4000-8000-000000000123")
PAYLOAD: dict[str, Any] = {
    "name": "Ana Souza",
    "email": "Ana@Acme.Test",
    "company": "Acme",
    "role": "Head of Integrations",
    "systems": ["sap", "google-cloud"],
    "phone": None,
    "message": None,
    "consent": True,
    "website": None,
    "locale": "pt-BR",
}


class FakeRepository:
    def __init__(self) -> None:
        self.created: list[DemoRequestIn] = []

    async def create(self, payload: DemoRequestIn) -> UUID:
        self.created.append(payload)
        return CREATED_ID


def client(repository: FakeRepository | None = None, *, capacity: int = 100) -> TestClient:
    app = create_app()
    limiter = TokenBucketLimiter(capacity, capacity)
    app.dependency_overrides[get_demo_request_repository] = lambda: repository or FakeRepository()
    app.dependency_overrides[get_demo_limiter] = lambda: limiter
    return TestClient(app)


def test_valid_request_is_recorded_and_returns_created() -> None:
    repository = FakeRepository()
    response = client(repository).post(URL, json=PAYLOAD)
    assert response.status_code == 201
    assert response.json() == {"id": str(CREATED_ID)}
    assert len(repository.created) == 1
    assert repository.created[0].email == "ana@acme.test"
    assert repository.created[0].systems == ["sap", "google-cloud"]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "   "},
        {"email": "not-an-email"},
        {"company": ""},
        {"role": ""},
        {"systems": []},
        {"systems": ["sap", "sap"]},
        {"consent": False},
    ],
)
def test_invalid_request_returns_422_without_writing(change: dict[str, Any]) -> None:
    repository = FakeRepository()
    response = client(repository).post(URL, json={**PAYLOAD, **change})
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert repository.created == []


def test_optional_fields_are_blank_normalized_to_none() -> None:
    repository = FakeRepository()
    response = client(repository).post(URL, json={**PAYLOAD, "phone": "  ", "message": ""})
    assert response.status_code == 201
    assert repository.created[0].phone is None
    assert repository.created[0].message is None


def test_honeypot_returns_success_without_writing() -> None:
    repository = FakeRepository()
    response = client(repository).post(URL, json={**PAYLOAD, "website": "spam.example"})
    assert response.status_code == 201
    assert "id" in response.json()
    assert repository.created == []


def test_rate_limit_by_ip_returns_429() -> None:
    repository = FakeRepository()
    test_client = client(repository, capacity=1)
    headers = {"x-forwarded-for": "203.0.113.10"}
    assert test_client.post(URL, json=PAYLOAD, headers=headers).status_code == 201
    blocked = test_client.post(URL, json=PAYLOAD, headers=headers)
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"
    assert blocked.headers["retry-after"].isdigit()
    assert len(repository.created) == 1


def test_consent_version_is_the_current_policy() -> None:
    assert CONSENT_VERSION == "2026-12-14"
    assert uuid4()
