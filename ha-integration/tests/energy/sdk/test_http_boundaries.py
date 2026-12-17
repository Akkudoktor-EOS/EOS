"""Exercise HTTP contracts with in-memory sockets and device error responses."""
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from custom_components.eos_energiezentrale.energy.sdk import http
from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius

from helpers.http import FixtureHandler, transport


class TransportTests(unittest.TestCase):
    def test_redirect_never_sends_credentials_to_redirect_target(self):
        redirected = []
        routes = {"/v1/energy-management/plan": (302, {"Location": "http://capture/capture"}, b"")}
        with transport(eos=(FixtureHandler, {"routes": routes, "requests": []}),
                       capture=(FixtureHandler, {"routes": {"/capture": (200, {}, b"{}")}, "requests": redirected})):
            with self.assertRaises(HTTPError) as failure:
                http.request("http://eos/v1/energy-management/plan",
                                headers={"Authorization": "Bearer test-credential"})
            self.assertEqual(failure.exception.code, 302)
            failure.exception.close()
        self.assertEqual(redirected, [])

    def test_eos_rejects_invalid_and_oversized_response_bodies(self):
        endpoint = "/v1/energy-management/plan"
        oversized = b'{"value":"' + b"x" * http.MAX_RESPONSE + b'"}'
        for body in (b"this is not JSON", oversized):
            with self.subTest(size=len(body)):
                with transport(eos=(FixtureHandler, {"routes": {endpoint: (200, {}, body)}, "requests": []})):
                    with self.assertRaises(ValueError):
                        EOS("http://eos").plan()

    def test_eos_times_out_when_response_body_stalls(self):
        endpoint = "/v1/energy-management/plan"
        routes = {endpoint: (200, {"Content-Length": "2"}, b"")}
        with transport(eos=(FixtureHandler, {"routes": routes, "requests": [], "stall_body": True})):
            with self.assertRaises(TimeoutError):
                EOS("http://eos").plan()

class DeviceBoundaryTests(unittest.TestCase):
    def test_fronius_return_to_auto_requires_device_acknowledgement(self):
        ha = Mock()
        driver = Fronius(ha, {})
        selector = driver.ids["mode"]
        active = {selector: {"state": "Block Discharging"}}
        ha.state.return_value = active[selector]
        with patch("custom_components.eos_energiezentrale.energy.sdk.device_io.monotonic", side_effect=iter(range(0, 30, 6))):
            with self.assertRaises(ValueError):
                driver.release(active)
        self.assertIn((selector, "Auto"), [call.args for call in ha.set.call_args_list])

    def test_fronius_rejects_unconfirmed_discharge_limit(self):
        ha = Mock()
        driver = Fronius(ha, {})
        mode = {driver.ids["mode"]: {"state": "PV Charge and Discharge Limit"}}
        attrs = {"max": 10240, "step": 10, "unit_of_measurement": "W"}
        readings = {driver.ids["pv_limit"]: {"state": "0", "attributes": attrs},
                    driver.ids["discharge_limit"]: {"state": "4760", "attributes": attrs}}
        ha.state.side_effect = readings.__getitem__
        with patch("custom_components.eos_energiezentrale.energy.sdk.device_io.monotonic", side_effect=iter(range(0, 30, 6))):
            with self.assertRaises(ValueError):
                driver.apply(BatteryCommand("limits", 0, 0), mode)
        self.assertIn((driver.ids["discharge_limit"], 0), [call.args for call in ha.set.call_args_list])
