"""
Warcraft Logs API v2 GraphQL Client.

Handles OAuth2 Client Credentials flow and provides typed methods
for fetching report data, fight events, and table summaries.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from app.config import settings
from app.models.schemas import Actor, FightSummary, ReportSummary, WCLSite

logger = logging.getLogger(__name__)


class WCLClient:
    """Warcraft Logs API v2 GraphQL client with automatic OAuth token management."""

    MAX_HTTP_ATTEMPTS = 3
    RETRYABLE_STATUS_CODES = frozenset({502, 503, 504})
    RETRY_BACKOFF_SECONDS = 0.25

    @staticmethod
    def token_url(site: WCLSite = WCLSite.RETAIL) -> str:
        return f"https://{site.host}/oauth/token"

    @staticmethod
    def api_url(site: WCLSite = WCLSite.RETAIL) -> str:
        return f"https://{site.host}/api/v2/client"

    def __init__(self) -> None:
        # Tokens are cached per site: WCL does not document cross-site token validity.
        self._tokens: dict[WCLSite, tuple[str, float]] = {}
        self._token_locks = {site: asyncio.Lock() for site in WCLSite}
        self._http = httpx.AsyncClient(timeout=30.0)

    async def _post_with_retry(self, url: str, **kwargs: Any) -> httpx.Response:
        """Retry bounded transient failures; rate limits remain caller-visible."""
        for attempt in range(self.MAX_HTTP_ATTEMPTS):
            try:
                response = await self._http.post(url, **kwargs)
            except httpx.TransportError as exc:
                if attempt + 1 == self.MAX_HTTP_ATTEMPTS:
                    raise
                reason = type(exc).__name__
            else:
                if response.status_code not in self.RETRYABLE_STATUS_CODES:
                    return response
                if attempt + 1 == self.MAX_HTTP_ATTEMPTS:
                    return response
                reason = f"HTTP {response.status_code}"
            logger.warning(
                "WCL request retrying after %s (attempt %d/%d)",
                reason,
                attempt + 1,
                self.MAX_HTTP_ATTEMPTS,
            )
            await asyncio.sleep(self.RETRY_BACKOFF_SECONDS * (2**attempt))
        raise RuntimeError("unreachable")

    # -------------------------------------------------------------------------
    # OAuth2 Token Management
    # -------------------------------------------------------------------------

    async def _ensure_token(self, site: WCLSite = WCLSite.RETAIL) -> str:
        """Get a valid access token for the site, refreshing if expired."""
        if not settings.wcl_client_id or not settings.wcl_client_secret:
            raise WCLAPIError(
                "請在根目錄 .env 設定 WCL_CLIENT_ID 和 WCL_CLIENT_SECRET，並重新啟動後端。", 503
            )
        cached = self._tokens.get(site)
        if cached and time.monotonic() < cached[1] - 60:
            return cached[0]

        async with self._token_locks[site]:
            # Another request may have refreshed the token while this one waited.
            cached = self._tokens.get(site)
            if cached and time.monotonic() < cached[1] - 60:
                return cached[0]

            resp = await self._post_with_retry(
                self.token_url(site),
                data={"grant_type": "client_credentials"},
                auth=(settings.wcl_client_id, settings.wcl_client_secret),
            )
            if resp.status_code in (400, 401, 403):
                raise WCLAPIError("WCL 憑證驗證失敗，請檢查 Client ID 與 Client Secret。", 503)
            resp.raise_for_status()
            data = resp.json()

            token = data["access_token"]
            self._tokens[site] = (token, time.monotonic() + data.get("expires_in", 3600))
            return token

    # -------------------------------------------------------------------------
    # GraphQL Execution
    # -------------------------------------------------------------------------

    async def _graphql(
        self, query: str, variables: dict | None = None, site: WCLSite = WCLSite.RETAIL
    ) -> dict:
        """Execute a GraphQL query against the WCL API of the given site."""
        token = await self._ensure_token(site)
        request = {"query": query, "variables": variables or {}}
        resp = await self._post_with_retry(
            self.api_url(site), json=request, headers={"Authorization": f"Bearer {token}"}
        )
        if resp.status_code == 401:
            # A token can be revoked before its advertised expiry. Refresh it once;
            # a second rejection is returned to the route's normal error mapping.
            cached = self._tokens.get(site)
            if cached and cached[0] == token:
                self._tokens.pop(site, None)
            token = await self._ensure_token(site)
            resp = await self._post_with_retry(
                self.api_url(site), json=request, headers={"Authorization": f"Bearer {token}"}
            )
        resp.raise_for_status()
        result = resp.json()

        if result.get("errors"):
            raise WCLAPIError(
                "WCL 無法處理此查詢，請確認戰報可公開存取；若持續失敗需檢查 API 查詢。"
            )

        return result["data"]

    # -------------------------------------------------------------------------
    # Report Queries
    # -------------------------------------------------------------------------

    REPORT_QUERY = """
    query GetReport($code: String!) {
      reportData {
        report(code: $code) {
          title
          owner { name }
          startTime
          endTime
          fights(killType: Encounters) {
            id
            name
            startTime
            endTime
            kill
            difficulty
            encounterID
            fightPercentage
            bossPercentage
          }
          masterData {
            actors(type: "Player") {
              id
              name
              type
              subType
              server
            }
          }
        }
      }
    }
    """

    @staticmethod
    def _require_report(data: dict) -> dict:
        report = (data.get("reportData") or {}).get("report")
        if report is None:
            raise WCLAPIError(
                "找不到戰報，或此戰報未公開；請確認網址與存取權限。經典版戰報請貼完整網址。", 404
            )
        return report

    async def get_report(self, code: str, site: WCLSite = WCLSite.RETAIL) -> ReportSummary:
        """Fetch report summary including fights and player actors."""
        data = await self._graphql(self.REPORT_QUERY, {"code": code}, site)
        report = self._require_report(data)

        fights = [
            FightSummary(
                id=f["id"],
                name=f["name"],
                start_time=f["startTime"],
                end_time=f["endTime"],
                kill=f["kill"],
                difficulty=f.get("difficulty"),
                encounter_id=f["encounterID"],
                fight_percentage=f.get("fightPercentage"),
                boss_percentage=f.get("bossPercentage"),
            )
            for f in report["fights"]
        ]

        actors = [
            Actor(
                id=a["id"],
                name=a["name"],
                type=a["type"],
                sub_type=a.get("subType") or "",
                server=a.get("server"),
            )
            for a in report["masterData"]["actors"]
        ]

        return ReportSummary(
            code=code,
            site=site,
            title=report["title"],
            owner=(report.get("owner") or {}).get("name") or "Unknown",
            start_time=report["startTime"],
            end_time=report["endTime"],
            fights=fights,
            actors=actors,
        )

    # -------------------------------------------------------------------------
    # Fight Events Query (with pagination)
    # -------------------------------------------------------------------------

    EVENTS_QUERY = """
    query GetFightEvents($code: String!, $fightID: Int!, $startTime: Float!, $endTime: Float!) {
      reportData {
        report(code: $code) {
          events(
            fightIDs: [$fightID]
            startTime: $startTime
            endTime: $endTime
            filterExpression: "type in ('begincast','cast','interrupt','death','damage','heal','applydebuff','refreshdebuff','removedebuff','applydebuffstack','removedebuffstack','applybuff','removebuff')"
          ) {
            data
            nextPageTimestamp
          }
          masterData {
            abilities { gameID name }
            actors {
              id
              name
              type
              subType
              server
            }
          }
        }
      }
    }
    """

    async def get_fight_events(
        self, code: str, fight: FightSummary, site: WCLSite = WCLSite.RETAIL
    ) -> tuple[list[dict], list[Actor], dict[int, str]]:
        """
        Fetch all events for a specific fight, handling pagination.

        Returns:
            Tuple of (raw_events, actors, ability_names)
        """
        all_events: list[dict] = []
        next_page: float | None = None
        actors: list[Actor] = []
        ability_names: dict[int, str] = {}

        while True:
            variables: dict = {
                "code": code,
                "fightID": fight.id,
                "startTime": float(fight.start_time),
                "endTime": float(fight.end_time),
            }
            if next_page is not None:
                variables["startTime"] = next_page

            data = await self._graphql(self.EVENTS_QUERY, variables, site)
            report = self._require_report(data)
            events_data = report["events"]
            ability_names.update(
                {a["gameID"]: a["name"] for a in report["masterData"].get("abilities", [])}
            )

            all_events.extend(events_data["data"])

            # Parse actors on first page
            if not actors:
                actors = [
                    Actor(
                        id=a["id"],
                        name=a["name"],
                        type=a["type"],
                        sub_type=a.get("subType") or "",
                        server=a.get("server"),
                    )
                    for a in report["masterData"]["actors"]
                ]

            previous_start = variables["startTime"]
            next_page = events_data.get("nextPageTimestamp")
            if next_page is not None and next_page <= previous_start:
                raise WCLAPIError("WCL pagination did not advance")
            if next_page is None:
                break

        return all_events, actors, ability_names

    # -------------------------------------------------------------------------
    # Table Query
    # -------------------------------------------------------------------------

    TABLE_QUERY = """
    query GetFightTable($code: String!, $fightID: Int!, $startTime: Float!, $endTime: Float!, $dataType: TableDataType!) {
      reportData {
        report(code: $code) {
          table(
            fightIDs: [$fightID]
            startTime: $startTime
            endTime: $endTime
            dataType: $dataType
          )
        }
      }
    }
    """

    async def get_fight_table(
        self, code: str, fight: FightSummary, data_type: str, site: WCLSite = WCLSite.RETAIL
    ) -> dict:
        """
        Fetch table data for a fight (DamageDone, DamageTaken, Healing, Deaths, Interrupts).
        """
        data = await self._graphql(
            self.TABLE_QUERY,
            {
                "code": code,
                "fightID": fight.id,
                "startTime": float(fight.start_time),
                "endTime": float(fight.end_time),
                "dataType": data_type,
            },
            site,
        )
        return data["reportData"]["report"]["table"]

    # -------------------------------------------------------------------------
    # Cleanup
    # -------------------------------------------------------------------------

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()


class WCLAPIError(Exception):
    """Safe public error text with an appropriate HTTP status."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code
