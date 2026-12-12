"""Schlanker asynchroner Client fuer die EOS-REST-API (upstream Akkudoktor-EOS)."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=30)


class EosError(Exception):
    """Fehler bei der Kommunikation mit EOS."""


class EosClient:
    """Zugriff auf einen EOS-Server."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        self._session = session
        self.base_url = base_url.rstrip("/")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        send_json: bool = False,
    ) -> Any:
        url = f"{self.base_url}{path}"
        kwargs: dict[str, Any] = {"params": params, "timeout": TIMEOUT}
        if send_json:
            kwargs["json"] = json
        try:
            async with self._session.request(method, url, **kwargs) as resp:
                text = await resp.text()
                if resp.status >= 400:
                    raise EosError(f"{method} {path} -> HTTP {resp.status}: {text[:500]}")
                if not text:
                    return None
                try:
                    return await resp.json(content_type=None)
                except ValueError:
                    return text
        except (aiohttp.ClientError, TimeoutError) as err:
            raise EosError(f"{method} {path} fehlgeschlagen: {err}") from err

    # --- Server ---------------------------------------------------------
    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/v1/health")

    # --- Konfiguration --------------------------------------------------
    async def get_config(self) -> dict[str, Any]:
        return await self._request("GET", "/v1/config")

    async def get_config_value(self, path: str) -> Any:
        return await self._request("GET", f"/v1/config/{path}")

    async def put_config_value(self, path: str, value: Any) -> None:
        await self._request("PUT", f"/v1/config/{path}", json=value, send_json=True)

    # --- Messwerte ------------------------------------------------------
    async def measurement_keys(self) -> list[str]:
        return await self._request("GET", "/v1/measurement/keys")

    async def put_measurement_value(self, when: datetime, key: str, value: float) -> None:
        await self._request(
            "PUT",
            "/v1/measurement/value",
            params={"datetime": when.isoformat(), "key": key, "value": str(value)},
        )

    # --- Prognosen ------------------------------------------------------
    async def prediction_series(
        self,
        key: str,
        start: datetime,
        end: datetime,
        interval: str = "1 hour",
    ) -> dict[str, float]:
        """Liefert {ISO-Zeitpunkt: Wert}. Fehlende Schluessel ergeben {}."""
        try:
            data = await self._request(
                "GET",
                "/v1/prediction/series",
                params={
                    "key": key,
                    "start_datetime": start.isoformat(),
                    "end_datetime": end.isoformat(),
                    "interval": interval,
                    "processing": "resampled",
                    "resample_method": "interval_mean",
                },
            )
        except EosError as err:
            _LOGGER.debug("Prognose %s nicht verfuegbar: %s", key, err)
            return {}
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            return {k: v for k, v in data["data"].items() if v is not None}
        return {}

    # --- Energiemanagement ---------------------------------------------
    async def optimize_now(self) -> None:
        """Startet sofort einen GENETIC-Lauf mit der konfigurierten Anlage (POST /v1/optimize)."""
        url = f"{self.base_url}/v1/optimize"
        try:
            async with self._session.post(
                url, json={}, timeout=aiohttp.ClientTimeout(total=900)
            ) as resp:
                if resp.status >= 400:
                    raise EosError(
                        f"POST /v1/optimize -> HTTP {resp.status}: {(await resp.text())[:500]}"
                    )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise EosError(f"POST /v1/optimize fehlgeschlagen: {err}") from err

    async def put_config(self, partial: dict[str, Any]) -> dict[str, Any]:
        """Fuehrt eine Teil-Konfiguration in die EOS-Konfiguration zusammen."""
        return await self._request("PUT", "/v1/config", json=partial, send_json=True)

    async def plan(self) -> dict[str, Any] | None:
        try:
            return await self._request("GET", "/v1/energy-management/plan")
        except EosError as err:
            _LOGGER.debug("Noch kein Plan: %s", err)
            return None

    async def solution(self) -> dict[str, Any] | None:
        try:
            return await self._request("GET", "/v1/energy-management/optimization/solution")
        except EosError as err:
            _LOGGER.debug("Noch keine Loesung: %s", err)
            return None


class EvccClient:
    """Minimaler evcc-Client (REST, http://<host>:7070)."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        self._session = session
        self.base_url = base_url.rstrip("/")

    async def loadpoint(self, number: int) -> dict[str, Any]:
        """Zustand eines Ladepunkts (1-basiert) inkl. Fahrzeugdaten."""
        try:
            async with self._session.get(f"{self.base_url}/api/state", timeout=TIMEOUT) as resp:
                if resp.status != 200:
                    raise EosError(f"evcc HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise EosError(f"evcc nicht erreichbar: {err}") from err
        data = data.get("result", data)
        loadpoints = data.get("loadpoints") or []
        if not 1 <= number <= len(loadpoints):
            raise EosError(f"evcc hat keinen Ladepunkt {number}")
        return loadpoints[number - 1]

    async def set_mode(self, number: int, mode: str) -> None:
        """Lademodus setzen: off | now | minpv | pv."""
        try:
            async with self._session.post(
                f"{self.base_url}/api/loadpoints/{number}/mode/{mode}", timeout=TIMEOUT
            ) as resp:
                if resp.status >= 400:
                    raise EosError(f"evcc HTTP {resp.status}: {(await resp.text())[:200]}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise EosError(f"evcc nicht erreichbar: {err}") from err
