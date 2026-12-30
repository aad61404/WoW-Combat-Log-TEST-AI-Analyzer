"""HTTP-level contract regression: exercise the real client, no external requests."""

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import settings
from app.models.schemas import WCLSite
from app.routers.demo import load
from app.services.wcl_client import WCLAPIError, WCLClient


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setattr(settings, "wcl_client_id", "local-test-client")
    monkeypatch.setattr(settings, "wcl_client_secret", "local-test-secret")


async def client_with_transport(handler):
    client = WCLClient()
    await client._http.aclose()
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


@pytest.mark.asyncio
async def test_oauth_report_and_paginated_events_share_token(credentials):
    requests = []
    report = deepcopy(load("sample_report.json"))
    report["data"]["reportData"]["report"]["fights"][0].update(
        fightPercentage=70, bossPercentage=25
    )
    raw_events = load("sample_events.json")
    raw = raw_events["data"]["reportData"]["report"]["events"]["data"]
    actors = report["data"]["reportData"]["report"]["masterData"]["actors"]
    starts = []

    def handler(request):
        requests.append(request)
        if str(request.url) == WCLClient.token_url():
            assert request.headers["authorization"].startswith("Basic ")
            assert request.content == b"grant_type=client_credentials"
            return httpx.Response(200, json={"access_token": "local-token", "expires_in": 3600})
        assert str(request.url) == WCLClient.api_url()
        assert request.headers["authorization"] == "Bearer local-token"
        body = json.loads(request.content)
        assert body["variables"]["code"] == "AbCdEfGh12345678"
        if "query GetReport" in body["query"]:
            assert "bossPercentage" in body["query"]
            return httpx.Response(200, json=report)
        starts.append(body["variables"]["startTime"])
        first = len(starts) == 1
        return httpx.Response(
            200,
            json={
                "data": {
                    "reportData": {
                        "report": {
                            "events": {
                                "data": raw[:2] if first else raw[2:],
                                "nextPageTimestamp": 70000 if first else None,
                            },
                            "masterData": {
                                "actors": actors,
                                "abilities": [
                                    {"gameID": int(k), "name": v}
                                    for k, v in raw_events["_abilityMap"].items()
                                ],
                            },
                        }
                    }
                }
            },
        )

    client = await client_with_transport(handler)
    try:
        summary = await client.get_report("AbCdEfGh12345678")
        assert summary.fights[0].boss_percentage == 25
        assert summary.fights[0].fight_percentage == 70
        events, result_actors, abilities = await client.get_fight_events(
            summary.code, summary.fights[0]
        )
        assert events == raw
        assert starts == [60000, 70000]
        assert result_actors[0].name == actors[0]["name"]
        assert abilities[435136] == "Digestive Acid"
        assert sum(str(r.url) == WCLClient.token_url() for r in requests) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_expired_token_is_refreshed(credentials):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})

    client = await client_with_transport(handler)
    client._tokens[WCLSite.RETAIL] = ("expired", 0)
    try:
        assert await client._ensure_token() == "fresh"
        assert await client._ensure_token() == "fresh"
        assert len(calls) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_concurrent_requests_share_one_token_refresh(credentials, monkeypatch):
    client = WCLClient()
    token_requests = 0

    async def issue_token(*args, **kwargs):
        nonlocal token_requests
        token_requests += 1
        await asyncio.sleep(0)
        return httpx.Response(
            200,
            json={"access_token": "shared", "expires_in": 3600},
            request=httpx.Request("POST", WCLClient.token_url()),
        )

    monkeypatch.setattr(client, "_post_with_retry", issue_token)
    try:
        tokens = await asyncio.gather(*(client._ensure_token() for _ in range(10)))
    finally:
        await client.close()

    assert tokens == ["shared"] * 10
    assert token_requests == 1


@pytest.mark.asyncio
async def test_transient_graphql_failures_are_retried_with_bounded_backoff(
    credentials, monkeypatch
):
    report = deepcopy(load("sample_report.json"))
    api_attempts = 0

    def handler(request):
        nonlocal api_attempts
        if str(request.url) == WCLClient.token_url():
            return httpx.Response(200, json={"access_token": "local-token"})
        api_attempts += 1
        if api_attempts < 3:
            return httpx.Response(503, text="private transient response")
        return httpx.Response(200, json=report)

    sleep = AsyncMock()
    monkeypatch.setattr("app.services.wcl_client.asyncio.sleep", sleep)
    client = await client_with_transport(handler)
    try:
        result = await client.get_report("AbCdEfGh12345678")
    finally:
        await client.close()

    assert result.title == report["data"]["reportData"]["report"]["title"]
    assert api_attempts == 3
    assert [call.args[0] for call in sleep.await_args_list] == [0.25, 0.5]


@pytest.mark.asyncio
async def test_rate_limit_is_not_retried(credentials, monkeypatch):
    api_attempts = 0

    def handler(request):
        nonlocal api_attempts
        if str(request.url) == WCLClient.token_url():
            return httpx.Response(200, json={"access_token": "local-token"})
        api_attempts += 1
        return httpx.Response(429, text="private rate limit response")

    sleep = AsyncMock()
    monkeypatch.setattr("app.services.wcl_client.asyncio.sleep", sleep)
    client = await client_with_transport(handler)
    try:
        with pytest.raises(httpx.HTTPStatusError) as error:
            await client.get_report("AbCdEfGh12345678")
    finally:
        await client.close()

    assert error.value.response.status_code == 429
    assert api_attempts == 1
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_transport_failure_is_retried_and_remains_bounded(credentials, monkeypatch):
    attempts = 0

    def handler(request):
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("private network detail", request=request)

    sleep = AsyncMock()
    monkeypatch.setattr("app.services.wcl_client.asyncio.sleep", sleep)
    client = await client_with_transport(handler)
    try:
        with pytest.raises(httpx.ConnectError):
            await client.get_report("AbCdEfGh12345678")
    finally:
        await client.close()

    assert attempts == WCLClient.MAX_HTTP_ATTEMPTS
    assert sleep.await_count == WCLClient.MAX_HTTP_ATTEMPTS - 1


@pytest.mark.asyncio
async def test_rejected_cached_token_is_refreshed_once(credentials):
    token_attempts = 0
    api_tokens = []
    report = deepcopy(load("sample_report.json"))

    def handler(request):
        nonlocal token_attempts
        if str(request.url) == WCLClient.token_url():
            token_attempts += 1
            return httpx.Response(200, json={"access_token": f"token-{token_attempts}"})
        api_tokens.append(request.headers["authorization"])
        if len(api_tokens) == 1:
            return httpx.Response(401, text="revoked")
        return httpx.Response(200, json=report)

    client = await client_with_transport(handler)
    try:
        result = await client.get_report("AbCdEfGh12345678")
    finally:
        await client.close()

    assert result.code == "AbCdEfGh12345678"
    assert token_attempts == 2
    assert api_tokens == ["Bearer token-1", "Bearer token-2"]


@pytest.mark.asyncio
async def test_graphql_errors_do_not_return_partial_analysis_or_raw_error(credentials):
    def handler(request):
        if str(request.url) == WCLClient.token_url():
            return httpx.Response(200, json={"access_token": "test"})
        return httpx.Response(
            200,
            json={
                "errors": [{"message": "private upstream details"}],
                "data": {"reportData": {"report": None}},
            },
        )

    client = await client_with_transport(handler)
    try:
        with pytest.raises(WCLAPIError) as error:
            await client.get_report("AbCdEfGh12345678")
        assert "private upstream" not in str(error.value)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_missing_boss_hp_is_not_replaced_by_encounter_progress(credentials):
    data = deepcopy(load("sample_report.json")["data"])
    report = data["reportData"]["report"]
    report["owner"] = None
    for fight in report["fights"]:
        fight.pop("bossPercentage")

    async def graphql(*args):
        return data

    client = WCLClient()
    client._graphql = graphql
    try:
        result = await client.get_report("AbCdEfGh12345678")
        assert result.owner == "Unknown"
        assert result.fights[0].boss_percentage is None
        assert result.fights[0].fight_percentage == 34.2
    finally:
        await client.close()
