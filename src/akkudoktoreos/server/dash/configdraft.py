"""Bounded server-side setup drafts; secrets never enter session cookies."""

import copy
import json
import secrets
import threading
import time
from typing import Any

import requests

from akkudoktoreos.config.config import SettingsEOS
from akkudoktoreos.server.dash.translation import translate as tr

DRAFTS: dict[str, dict[str, Any]] = {}
DRAFT_LOCK = threading.RLock()
DRAFT_TTL = 3600


def nested_get(config: dict[str, Any], key: str) -> Any:
    """Read an existing dotted setting without substituting defaults."""
    value: Any = config
    for part in key.split("."):
        value = value[part]
    return value


def nested_set(config: dict[str, Any], key: str, value: Any) -> None:
    """Set an existing dotted setting in a private configuration copy."""
    parts = key.split(".")
    node = config
    for part in parts[:-1]:
        node = node[part]
    if parts[-1] not in node:
        raise KeyError(key)
    node[parts[-1]] = value


def draft_for(session: dict[str, Any], server: str) -> dict[str, Any]:
    """Return a browser-specific draft; expire idle drafts and bound memory use."""
    now = time.monotonic()
    with DRAFT_LOCK:
        for key in list(DRAFTS):
            if now - DRAFTS[key]["touched"] > DRAFT_TTL:
                del DRAFTS[key]
        key = str(session.get("setup_draft", ""))
        if key not in DRAFTS or DRAFTS[key]["server"] != server:
            if len(DRAFTS) >= 128:
                del DRAFTS[min(DRAFTS, key=lambda k: DRAFTS[k]["touched"])]
            key = secrets.token_urlsafe(24)
            session["setup_draft"] = key
            DRAFTS[key] = {"server": server, "changes": {}, "before": {}, "touched": now}
        draft = DRAFTS[key]
        draft["touched"] = now
        return draft


def stage_change(draft: dict[str, Any], live: dict[str, Any], key: str, raw: str) -> None:
    """Validate a proposed configuration without writing it to EOS."""
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    candidate = draft_config(draft, live)
    nested_set(candidate, key, value)
    SettingsEOS.model_validate(candidate)
    draft["before"].setdefault(key, copy.deepcopy(nested_get(live, key)))
    if value == draft["before"][key]:
        draft["changes"].pop(key, None)
        draft["before"].pop(key, None)
    else:
        draft["changes"][key] = value


def draft_config(draft: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    """Overlay pending values for dependent wizard fields and prerequisite checks."""
    candidate = copy.deepcopy(live)
    for key, value in draft["changes"].items():
        nested_set(candidate, key, value)
    return candidate


def apply_draft(draft: dict[str, Any], live: dict[str, Any]) -> str:
    """Check conflicts, apply fields and read back; retain unresolved changes on failure."""
    if not draft["changes"]:
        return tr("No pending changes.")
    if any(nested_get(live, k) != v for k, v in draft["before"].items()):
        return tr(
            "Settings changed elsewhere. Nothing was applied. Discard this draft and review the current settings."
        )
    SettingsEOS.model_validate(draft_config(draft, live))
    applied = 0
    for key, value in list(draft["changes"].items()):
        try:
            response = requests.put(
                f"{draft['server']}/v1/config/{key.replace('.', '/')}", json=value, timeout=10
            )
            response.raise_for_status()
            check = requests.get(f"{draft['server']}/v1/config", timeout=10)
            check.raise_for_status()
            if nested_get(check.json(), key) != value:
                return tr(
                    "Readback differs. Stop and inspect the current settings; remaining draft values were not applied."
                )
        except (requests.RequestException, ValueError, KeyError):
            return tr(
                "Application stopped after {count} verified changes. Some settings may already be active. Refresh and inspect before retrying.",
                count=applied,
            )
        applied += 1
        del draft["changes"][key]
        del draft["before"][key]
    return tr(
        "Changes applied and read back. They are active now. File persistence follows your save mode."
    )
