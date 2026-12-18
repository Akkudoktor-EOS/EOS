"""InfluxDB 1.x client (InfluxQL over HTTP)."""
import base64
from urllib.parse import urlencode

from ..sdk.http import base_url, request
from ..sdk.states import ENTITY
from ..sdk.values import instant, number


class Influx:
    def __init__(self, url, database, user, password):
        self.url = base_url(url) if url else None
        self.database = database
        encoded = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": "Basic " + encoded} if user else {}

    def history(self, entity, measurements, reducer="mean", field="value", *, start=None, end=None):
        if not self.url or not ENTITY.fullmatch(entity):
            return []
        domain, entity_id = entity.split(".")
        if field not in {"value", "state"} or reducer not in {"mean", "last"}:
            raise ValueError("Ungültige Verlaufsabfrage")
        bounds = "time >= now() - 24h"
        if start is not None or end is not None:
            first, last = instant(start), instant(end)
            if first is None or last is None or not 0 < (last-first).total_seconds() <= 367*86400:
                raise ValueError("Invalid historical time range")
            bounds = f"time >= '{first.isoformat()}' AND time < '{last.isoformat()}'"
        for measurement, scale in measurements:
            if measurement not in {"W", "kW", "%", "EUR/kWh", "€/kWh", "ct/kWh", "state"}:
                raise ValueError("Ungültiges Measurement")
            # InfluxQL identifiers are restricted by ENTITY and the allowlists above.
            query = (f'SELECT {reducer}("{field}") FROM "{measurement}" WHERE "domain"=\'{domain}\' '  # nosec B608
                     f'AND "entity_id"=\'{entity_id}\' AND {bounds} GROUP BY time(5m) fill(none)')
            response = request(self.url + "/query?" + urlencode({"db": self.database, "q": query}),
                               headers=self.headers)
            results = response.get("results") if isinstance(response, dict) else None
            result = results[0] if isinstance(results, list) and results else None
            if not isinstance(result, dict) or "error" in result:
                raise ValueError("InfluxDB-Abfrage fehlgeschlagen")
            series = result.get("series")
            if series:
                values = series[0].get("values") if isinstance(series, list) and isinstance(series[0], dict) else None
                if not isinstance(values, list) or not all(isinstance(row, (list, tuple)) and len(row) == 2 for row in values):
                    raise ValueError("InfluxDB-Antwort ungültig")
                return [[ts, value if scale is None else value * scale]
                        for ts, value in values
                        if value is not None and (scale is None or number(value) is not None)]
        return []
