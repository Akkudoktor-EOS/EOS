"""EOS client, URL safety, local history and forecast rows."""
from datetime import timedelta
from pathlib import Path
import unittest
from unittest.mock import patch

from custom_components.eos_energiezentrale.energy.sdk.http import base_url
from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.adapters.history import forecast_rows, History

from helpers.common import NOW, temporary_project_directory


class ClientTests(unittest.TestCase):
    def test_eos_goal_keeps_other_vehicles(self):
        eos = EOS("http://eos:8503")
        other = {"capacity_wh":35000}
        before = {"devices":{"electric_vehicles":{"ev1":{"capacity_wh":77000},"ev2":other}}}
        goal = NOW + timedelta(hours=4)
        after = {"devices":{"electric_vehicles":{"ev1":{"min_soc_percentage":80,"max_soc_percentage":80,
                                                        "min_soc_deadline_datetime":goal.isoformat()}}}}
        with patch("custom_components.eos_energiezentrale.energy.adapters.eos_api.request", side_effect=[before,{},after]) as http:
            eos.set_vehicle_goal("ev1",80,goal)
            self.assertEqual(http.call_args_list[1].kwargs["payload"]["ev2"],other)

    def test_url_safety(self):
        for bad in ("file:///data/options.json","http://user:password@eos","http://eos?x=1","http://eos/api"):
            with self.assertRaises(ValueError):
                base_url(bad)

    def test_history_and_forecast(self):
        with temporary_project_directory() as directory:
            history = History(Path(directory) / "sample.db")
            history.write(NOW, {"time":NOW.isoformat(),"solar":1000})
            self.assertEqual(history.read(NOW)[0]["solar"],1000)
        source = {"start_solution_datetime":NOW.isoformat(),"interval_seconds":900,
                  "parameters":{"ems":{"pv_forecast_wh":[1000],"electricity_price_per_wh":[.0003]}},
                  "result":{}}
        rows = forecast_rows(source,NOW)
        self.assertEqual(rows[0]["solar"],4000)
        self.assertAlmostEqual(rows[0]["price"],30)
        self.assertEqual(forecast_rows(source,NOW+timedelta(hours=2)),[])
