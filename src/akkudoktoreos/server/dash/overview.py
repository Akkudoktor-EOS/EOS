"""Read-only, recommendation-first energy overview with explicit uncertainty."""

import os
from typing import Any

import requests
from fasthtml.common import H2, H3, Button, Details, Div, P, Summary

from akkudoktoreos.core.emplan import EnergyManagementPlan
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.utils.datetimeutil import to_datetime

MODE_LABELS = {
    "SELF_CONSUMPTION": "Use solar energy at home",
    "FORCED_CHARGE": "Charge the battery",
    "FORCED_DISCHARGE": "Discharge the battery",
    "IDLE": "Keep the battery on standby",
    "OFF": "Switch off",
    "RUN": "Run the device",
    "NON_EXPORT": "Avoid feeding energy into the grid",
}


def nav_button(label: str, route: str) -> Any:
    """Create an ingress-aware, keyboard-accessible navigation button."""
    return Button(
        tr(label),
        hx_get=request_url_for(route),
        hx_target="#page-content",
        cls="uk-btn uk-btn-default",
        type="button",
    )


def plan_summary(raw: dict[str, Any], now: Any = None) -> dict[str, Any]:
    """Interpret validity and per-device instructions without implying execution."""
    now = now or to_datetime(in_timezone="UTC")
    start, end = raw.get("valid_from"), raw.get("valid_until")
    summary: dict[str, Any] = {"status": "unknown", "active": [], "next": None}
    if not start or not end:
        return summary
    start_dt = to_datetime(start, in_timezone="UTC")
    end_dt = to_datetime(end, in_timezone="UTC")
    if end_dt <= start_dt:
        return summary
    if now < start_dt:
        summary["status"] = "future"
    elif now >= end_dt:
        summary["status"] = "expired"
    else:
        summary["status"] = "valid"
        plan = EnergyManagementPlan.model_validate(raw)
        summary["active"] = [
            {
                "device": i.resource_id,
                "mode": "UNKNOWN"
                if i.abnormal_condition
                else getattr(i, "operation_mode_id", "UNKNOWN"),
            }
            for i in plan.get_active_instructions(now)
        ]
    future = [
        i
        for i in raw.get("instructions", [])
        if now < to_datetime(i["execution_time"], in_timezone="UTC") < end_dt
    ]
    if future:
        summary["next"] = min(
            future, key=lambda i: to_datetime(i["execution_time"], in_timezone="UTC")
        )
    return summary


def display_time(value: Any, zone: str) -> str:
    """Render a source timestamp in the installation zone, never invent a timestamp."""
    if not value:
        return tr("Unknown")
    return str(to_datetime(value, in_timezone=zone).format("DD.MM.YYYY HH:mm z"))


def Overview(eos_host: str, eos_port: str | int) -> Any:
    """Read EOS configuration and plan independently of the optimization charts."""
    server = f"http://{eos_host}:{eos_port}"
    test = os.getenv("EOSDASH_TEST_INSTANCE") == "1"
    rows: list[Any] = [H2(tr("Your energy overview"))]
    if test:
        rows.append(
            P(tr("TEST · isolated simulation · no device control"), cls="font-bold", role="status")
        )
        rows.append(P(tr("Sample plans use synthetic inputs. These are not live measurements.")))
    try:
        response = requests.get(f"{server}/v1/config", timeout=5)
        response.raise_for_status()
        config = response.json()
        zone = config.get("general", {}).get("timezone") or "UTC"
        mode = config.get("ems", {}).get("mode", "UNKNOWN")
        mode_label = {
            "DISABLED": "Automatic planning is off",
            "PREDICTION": "Forecasts only",
            "OPTIMIZATION": "Energy planning is enabled",
        }.get(mode, "Unknown operating mode")
        rows.extend(
            [
                P(tr("Connection: EOS is reachable")),
                P(tr(mode_label)),
                P(tr("Device control: not verified. A plan is not proof of execution.")),
                P(tr("Measurement freshness: unknown. Query time is not measurement time.")),
            ]
        )
        response = requests.get(f"{server}/v1/energy-management/plan", timeout=5)
        if response.status_code == 404:
            rows.extend(
                [
                    H3(tr("No energy plan yet")),
                    P(
                        tr(
                            "Check the setup and input data. Automatic planning stays off in this test."
                            if test
                            else "Check setup and input data before running energy planning."
                        )
                    ),
                    nav_button("Check setup", "/eosdash/wizard"),
                ]
            )
        else:
            response.raise_for_status()
            raw = response.json()
            summary = plan_summary(raw)
            title = {
                "valid": "Recommendation now",
                "future": "The plan starts later",
                "expired": "This plan has expired",
                "unknown": "Plan validity is unknown",
            }[summary["status"]]
            rows.append(H3(tr(title)))
            for instruction in summary["active"]:
                rows.append(
                    P(
                        f"{instruction['device']}: {tr(MODE_LABELS.get(instruction['mode'], 'Unknown recommendation'))}",
                        cls="text-xl font-semibold",
                    )
                )
            if summary["status"] == "valid" and not summary["active"]:
                rows.append(P(tr("No instruction for the current time.")))
            rows.extend(
                [
                    P(tr("Valid from: {value}", value=display_time(raw.get("valid_from"), zone))),
                    P(tr("Valid until: {value}", value=display_time(raw.get("valid_until"), zone))),
                    P(tr("Calculated: {value}", value=display_time(raw.get("generated_at"), zone))),
                ]
            )
            upcoming = summary["next"]
            rows.append(
                P(
                    tr(
                        "Next instruction: {value}",
                        value=display_time(upcoming["execution_time"], zone),
                    )
                    if upcoming
                    else tr("No further instruction in this plan.")
                )
            )
            rows.append(
                Details(
                    Summary(tr("Why this recommendation?")),
                    P(
                        tr(
                            "EOS compares forecasts, your tariff and device limits. A detailed reason or savings comparison is not available; no savings are claimed here."
                        )
                    ),
                )
            )
            rows.append(nav_button("Open energy plan", "/eosdash/plan"))
        rows.append(Details(Summary(tr("Technical details")), P(f"EMS: {mode}")))
    except (requests.RequestException, ValueError, KeyError, TypeError):
        rows.extend(
            [
                H3(tr("EOS data is unavailable")),
                P(
                    tr(
                        "The connection or response could not be verified. No current recommendation is shown. Try again or check the add-on status."
                    )
                ),
            ]
        )
    rows.append(nav_button("Refresh status", "/eosdash/overview"))
    return Div(*rows, cls="space-y-4", id="energy-overview")
