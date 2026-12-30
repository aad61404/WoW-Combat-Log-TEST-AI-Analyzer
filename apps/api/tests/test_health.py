"""Liveness and readiness contracts."""

import logging
import re
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import main
from app.db import get_session
from app.main import app
from app.repositories.reports import ReportRepository


def test_liveness_and_database_readiness_are_separate():
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok", "version": "0.1.0"}
        response = client.get("/api/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}
    assert main.wcl_client is None


def test_request_id_is_echoed_only_when_safe():
    with TestClient(app) as client:
        supplied = client.get("/api/health", headers={"X-Request-ID": "trace-123"})
        generated = client.get("/api/health", headers={"X-Request-ID": "x" * 65})

    assert supplied.headers["X-Request-ID"] == "trace-123"
    assert generated.headers["X-Request-ID"] != "x" * 65
    assert re.fullmatch(r"[0-9a-f]{32}", generated.headers["X-Request-ID"])


def test_browser_can_read_request_id_header():
    with TestClient(app) as client:
        response = client.get(
            "/api/health",
            headers={"Origin": "http://localhost:3000"},
        )

    assert response.headers["Access-Control-Expose-Headers"] == "X-Request-ID"


def test_request_log_uses_route_template_not_report_identifier(caplog):
    with caplog.at_level(logging.INFO, logger="app.main"), TestClient(app) as client:
        response = client.get("/api/reports/private-report-code")

    assert response.status_code == 400
    summary = next(record.message for record in caplog.records if "request_complete" in record.message)
    assert "route=/api/reports/{code}" in summary
    assert "private-report-code" not in summary


def test_unhandled_error_is_public_safe_and_correlated(monkeypatch):
    private_message = "private implementation detail"
    monkeypatch.setattr(
        ReportRepository,
        "get",
        AsyncMock(side_effect=ValueError(private_message)),
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/reports/AbCdEfGh12345678",
            headers={"Origin": "http://localhost:3000"},
        )
        disallowed = client.get(
            "/api/reports/AbCdEfGh12345678",
            headers={"Origin": "https://untrusted.example"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "服務發生未預期錯誤，請稍後重試。"
    assert response.json()["request_id"] == response.headers["X-Request-ID"]
    assert private_message not in response.text
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
    assert response.headers["Access-Control-Expose-Headers"] == "X-Request-ID"
    assert "Access-Control-Allow-Origin" not in disallowed.headers


@pytest.mark.parametrize(
    "failure",
    [
        OperationalError("SELECT", {}, RuntimeError("secret-database-url")),
        ConnectionRefusedError("secret-database-url"),
    ],
)
def test_database_outage_fails_readiness_but_not_liveness(failure):
    session = AsyncMock()
    session.execute.side_effect = failure

    async def failing_session():
        yield session

    app.dependency_overrides[get_session] = failing_session
    try:
        with TestClient(app) as client:
            readiness = client.get("/api/ready")
            liveness = client.get("/api/health")
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert readiness.status_code == 503
    assert readiness.json() == {"detail": "服務尚未就緒，請稍後重試。"}
    assert "secret-database-url" not in readiness.text
    assert liveness.status_code == 200
