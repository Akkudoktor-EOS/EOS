"""Overview validity and configuration draft regressions."""

from typing import Any
from unittest.mock import Mock, patch

import pytest
import requests
from fasthtml.common import to_xml

from akkudoktoreos.server.dash.configdraft import (
    DRAFTS,
    apply_draft,
    draft_config,
    draft_for,
    stage_change,
)
from akkudoktoreos.server.dash.overview import Overview, plan_summary
from akkudoktoreos.utils.datetimeutil import to_datetime


def sample_plan():
    return {
        "id": "test-plan",
        "generated_at": "2026-12-11T06:00:00Z",
        "valid_from": "2026-12-11T06:00:00Z",
        "valid_until": "2026-12-11T08:00:00Z",
        "instructions": [
            {
                "id": "battery@1",
                "execution_time": "2026-12-11T06:00:00Z",
                "type": "FRBCInstruction",
                "actuator_id": "battery",
                "operation_mode_id": "SELF_CONSUMPTION",
                "operation_mode_factor": 1.0,
            },
            {
                "id": "battery@2",
                "execution_time": "2026-12-11T07:00:00Z",
                "type": "FRBCInstruction",
                "actuator_id": "battery",
                "operation_mode_id": "FORCED_CHARGE",
                "operation_mode_factor": 1.0,
            },
        ],
    }


class TestPlanSummary:
    @pytest.mark.parametrize(
        "now,status,mode",
        [
            ("2026-12-11T05:59:59Z", "future", None),
            ("2026-12-11T06:00:00Z", "valid", "SELF_CONSUMPTION"),
            ("2026-12-11T07:00:00Z", "valid", "FORCED_CHARGE"),
            ("2026-12-11T08:00:00Z", "expired", None),
        ],
    )
    def test_bounds(self, now, status, mode):
        result = plan_summary(sample_plan(), to_datetime(now, in_timezone="UTC"))
        assert result["status"] == status
        assert [i["mode"] for i in result["active"]] == ([mode] if mode else [])

    def test_missing_validity(self):
        plan = sample_plan()
        plan["valid_until"] = None
        assert plan_summary(plan)["active"] == []

    def test_multiple_devices(self):
        plan = sample_plan()
        plan["instructions"].append(
            dict(plan["instructions"][0], id="other@1", actuator_id="other")
        )
        result = plan_summary(plan, to_datetime("2026-12-11T06:30:00Z", in_timezone="UTC"))
        assert {i["device"] for i in result["active"]} == {"battery", "other"}


class TestOverview:
    def test_missing_plan_is_actionable(self):
        config = Mock(status_code=200)
        config.json.return_value = {"ems": {"mode": "DISABLED"}}
        with patch(
            "akkudoktoreos.server.dash.overview.requests.get",
            side_effect=[config, Mock(status_code=404)],
        ):
            result = to_xml(Overview("localhost", 8503))
        assert "No energy plan yet" in result
        assert "Check setup" in result
        assert "404 Client" not in result

    def test_invalid_response(self):
        config = Mock(status_code=200)
        config.json.return_value = {"ems": {"mode": "OPTIMIZATION"}}
        invalid = Mock(status_code=200)
        invalid.json.return_value = {"valid_from": "nonsense", "valid_until": "tomorrow"}
        with patch(
            "akkudoktoreos.server.dash.overview.requests.get", side_effect=[config, invalid]
        ):
            result = to_xml(Overview("localhost", 8503))
        assert "EOS data is unavailable" in result
        assert "Recommendation now" not in result


class TestConfigDraft:
    def setup_method(self):
        DRAFTS.clear()
        self.live = {"general": {"latitude": 50.0, "longitude": 8.0}}
        self.draft = draft_for({}, "http://localhost:8503")

    def test_stage_does_not_write(self):
        with patch("requests.put") as put:
            stage_change(self.draft, self.live, "general.latitude", "51")
        put.assert_not_called()
        assert self.live["general"]["latitude"] == 50
        assert draft_config(self.draft, self.live)["general"]["latitude"] == 51

    def test_sessions_separate(self):
        session: dict[str, Any] = {}
        draft = draft_for(session, "http://localhost:8503")
        draft["changes"]["private"] = "secret"
        assert draft_for({}, "http://localhost:8503")["changes"] == {}
        assert list(session) == ["setup_draft"]
        assert "secret" not in str(session)

    def test_conflict_prevents_writes(self):
        stage_change(self.draft, self.live, "general.latitude", "51")
        self.live["general"]["latitude"] = 49
        with patch("requests.put") as put:
            result = apply_draft(self.draft, self.live)
        put.assert_not_called()
        assert "changed elsewhere" in result

    def test_verified_apply(self):
        stage_change(self.draft, self.live, "general.latitude", "51")
        response = Mock()
        response.json.return_value = {"general": {"latitude": 51, "longitude": 8}}
        with (
            patch("requests.put", return_value=Mock()),
            patch("requests.get", return_value=response),
        ):
            result = apply_draft(self.draft, self.live)
        assert self.draft["changes"] == {}
        assert "read back" in result

    def test_timeout_keeps_draft(self):
        stage_change(self.draft, self.live, "general.latitude", "51")
        with patch("requests.put", side_effect=requests.Timeout):
            result = apply_draft(self.draft, self.live)
        assert self.draft["changes"]
        assert "may already be active" in result

    def test_post_apply_disconnect_does_not_claim_nothing_changed(self):
        from akkudoktoreos.server.dash.wizard import Wizard

        with (
            patch("akkudoktoreos.server.dash.wizard.get_config", side_effect=[self.live, {}]),
            patch("akkudoktoreos.server.dash.wizard.apply_draft", return_value="Applied"),
        ):
            html = to_xml(Wizard("localhost", 8503, {"action": "apply_draft"}, session={}))
        assert "Changes may already be active" in html
        assert "EOS was not changed" not in html


def test_footer_ingress_does_not_link_private_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ingress serves dashboard only; a second-port API link would be inaccessible."""
    from fasthtml.common import to_xml

    from akkudoktoreos.server.dash import footer

    monkeypatch.setattr(footer, "get_alive", lambda *args: "alive")
    embedded = to_xml(footer.Footer("::", 8503, "ha.example", api_link=False))
    direct = to_xml(footer.Footer("::", 8503, "eos.example"))
    assert 'href="http://ha.example:8503/docs"' not in embedded
    assert 'href="http://eos.example:8503/docs"' in direct
    assert "readthedocs.io" in embedded
