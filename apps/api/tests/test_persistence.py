"""Persistence and import API regression tests; no external service is called."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import get_session
from app.main import app
from app.models.database import Base
from app.models.schemas import WCLSite
from app.repositories.reports import ReportRepository
from app.routers.demo import demo_report
from app.services.wcl_client import WCLClient


@pytest.fixture
async def database(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield sessions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_repository_round_trip_and_idempotent_refresh(database):
    report = demo_report()
    report.code = "AbCdEfGh12345678"
    async with database() as session:
        repository = ReportRepository(session)
        await repository.upsert(report)
        stored = await repository.get(report.code)
        assert stored == report

        refreshed = deepcopy(report)
        refreshed.title = "Updated title"
        refreshed.fights[0].boss_percentage = 12.5
        await repository.upsert(refreshed)
        stored = await repository.get(report.code)
        assert stored == refreshed
        assert len(stored.fights) == len(report.fights)
        assert len(stored.actors) == len(report.actors)


def test_import_endpoint_persists_and_get_uses_database(database, monkeypatch):
    report = demo_report()
    report.code = "AbCdEfGh12345678"
    fetch = AsyncMock(return_value=report)
    monkeypatch.setattr(WCLClient, "get_report", fetch)

    async def override_session():
        async with database() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/reports/import",
                json={"url": f"https://www.warcraftlogs.com/reports/{report.code}"},
            )
            assert response.status_code == 201
            assert response.json()["code"] == report.code

            fetch.reset_mock()
            stored = client.get(f"/api/reports/{report.code}")
            assert stored.status_code == 200
            assert stored.json()["title"] == report.title
            fetch.assert_not_awaited()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_same_code_is_independent_across_all_sites(database):
    report = demo_report()
    report.code = "AbCdEfGh12345678"
    async with database() as session:
        repository = ReportRepository(session)
        for site in WCLSite:
            variant = report.model_copy(deep=True)
            variant.site = site
            variant.title = f"{site.value} original"
            await repository.upsert(variant)
        fresh = await repository.get(report.code, WCLSite.FRESH)
        fresh.title = "Fresh updated"
        fresh.actors = fresh.actors[:1]
        await repository.upsert(fresh)
        for site in WCLSite:
            stored = await repository.get(report.code, site)
            assert stored.site == site
            assert stored.title == (
                "Fresh updated" if site == WCLSite.FRESH else f"{site.value} original"
            )
            assert len(stored.actors) == (1 if site == WCLSite.FRESH else len(report.actors))


def test_api_import_site_and_cached_reads_do_not_require_wcl(database, monkeypatch):
    report = demo_report()
    report.code = "AbCdEfGh12345678"

    async def fetch_report(code, site):
        variant = report.model_copy(deep=True)
        variant.site = site
        variant.title = f"{site.value} report"
        return variant

    fetch = AsyncMock(side_effect=fetch_report)
    monkeypatch.setattr(WCLClient, "get_report", fetch)

    async def override_session():
        async with database() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            for site in ["retail", "fresh"]:
                response = client.post(
                    "/api/reports/import", json={"url": report.code, "site": site}
                )
                assert response.status_code == 201
                assert response.json()["site"] == site
            # A URL's domain is authoritative over a raw-code site default.
            response = client.post(
                "/api/reports/import",
                json={
                    "url": f"https://classic.warcraftlogs.com/reports/{report.code}",
                    "site": "fresh",
                },
            )
            assert response.json()["site"] == "classic"
            fetch.assert_awaited_with(report.code, WCLSite.CLASSIC)
            assert (
                client.post(
                    "/api/reports/import", json={"url": report.code, "site": "legacy"}
                ).status_code
                == 422
            )
            from app import main

            monkeypatch.setattr(main, "wcl_client", None)
            fetch.reset_mock()
            for site in ["retail", "fresh", "classic"]:
                response = client.get(f"/api/reports/{report.code}?site={site}")
                assert response.status_code == 200
                assert response.json()["title"] == f"{site} report"
            # An absent site may not fall back to another site's cached data.
            assert client.get(f"/api/reports/{report.code}?site=sod").status_code == 503
            fetch.assert_not_awaited()
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize(
    ("method", "path", "repository_method"),
    [
        ("get", "/api/reports/AbCdEfGh12345678", "get"),
        ("post", "/api/reports/import", "upsert"),
    ],
)
@pytest.mark.parametrize(
    "failure",
    [
        OperationalError("database operation", {}, RuntimeError("secret-database-url")),
        ConnectionRefusedError("secret-database-url"),
    ],
)
def test_report_database_failure_is_safe_and_retryable(
    method, path, repository_method, failure, monkeypatch
):
    report = demo_report()
    report.code = "AbCdEfGh12345678"
    fetch = AsyncMock(return_value=report)
    monkeypatch.setattr(WCLClient, "get_report", fetch)
    monkeypatch.setattr(ReportRepository, repository_method, AsyncMock(side_effect=failure))

    with TestClient(app) as client:
        kwargs = {"json": {"url": report.code}} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 503
    assert "資料庫" in response.json()["detail"]
    assert "secret-database-url" not in response.text
    if method == "get":
        fetch.assert_not_awaited()
    else:
        fetch.assert_awaited_once()


def test_import_validates_input_before_requiring_wcl_client(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "wcl_client", None)
    with TestClient(app) as client:
        response = client.post("/api/reports/import", json={"url": "not-a-report"})

    assert response.status_code == 400
