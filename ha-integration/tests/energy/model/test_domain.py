"""Device-independent decisions: battery commands, currents, PV budget and SoC."""
from datetime import timedelta
import unittest
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.energy.model.domain import (
    battery_command, current_for_power, current_instruction, estimate_soc, house_only, Instruction,
    pv_budget,
)
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.charge_plans import next_departure
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings

from helpers.common import instruction, LIMITS, NOW


class DomainTests(unittest.TestCase):
    def test_balance_and_missing_data(self):
        self.assertEqual(house_only(5050, 2800, 1300), 950)
        self.assertIsNone(house_only(5050, 2800, None))
        self.assertEqual(house_only(1000, 900, 200), 0)

    def test_plan_freshness_duplicates_and_bad_latest(self):
        past = NOW - timedelta(minutes=15)
        future = NOW + timedelta(minutes=5)
        plan = dict(generated_at=NOW.isoformat(), instructions=[instruction(past), instruction(future)])
        self.assertEqual(current_instruction(plan, "battery1", NOW).mode, "IDLE")
        plan["instructions"].append(instruction(NOW, factor=2))
        self.assertIsNone(current_instruction(plan, "battery1", NOW))
        plan["instructions"][-1] = instruction(past)
        self.assertIsNone(current_instruction(plan, "battery1", NOW))
        plan["instructions"].pop()
        plan["valid_until"] = NOW.isoformat()
        self.assertIsNone(current_instruction(plan, "battery1", NOW))
        plan.pop("valid_until")
        plan["generated_at"] = (NOW - timedelta(hours=1)).isoformat()
        self.assertIsNone(current_instruction(plan, "battery1", NOW))

    def test_storage_override_and_safety(self):
        for mode in ("NON_EXPORT", "IDLE"):
            order = Instruction(NOW, mode, 1)
            self.assertEqual(battery_command(order, 40, LIMITS, False, 0, 0, 0).discharge_w, 0)
            self.assertEqual(battery_command(order, 40, LIMITS, True, 0, 0, 0).discharge_w, 4760)
            self.assertEqual(battery_command(order, 20, LIMITS, True, 0, 0, 0).discharge_w, 0)
        self.assertEqual(battery_command(Instruction(NOW, "FORCED_DISCHARGE", 1), 90, LIMITS, True, 0, 0, 0),
                         BatteryCommand("limits"))
        self.assertEqual(battery_command(Instruction(NOW, "PEAK_SHAVING", 1), 90, LIMITS, False, 17750, 300, 100).discharge_w, 700)

    def test_current_rounding_and_hard_limit(self):
        self.assertEqual(current_for_power(6159.669, 3, .1, 16), 8.9)
        self.assertEqual(current_for_power(4263.058, 3, .1, 16, True), 6.2)
        self.assertEqual(current_for_power(4263.058, 3, .1, 16, True, 4263), 6.1)
        self.assertIsNone(current_for_power(1000, 1, .1, 16))
        self.assertEqual(current_for_power(11000, 3, .1, 16), 15.9)

    def test_pv_budget_accounts_for_storage(self):
        self.assertAlmostEqual(pv_budget(7598, -259.17, 4402.6, 0, 100, 3, 6), 4299.17)
        self.assertEqual(pv_budget(7000, 0, 6200, 500, 100, 3, 9), 5610)
        self.assertEqual(pv_budget(7000, -3583, 0, 0, 100), 3483)

    def test_soc_estimate_reconciles_and_does_not_bridge_gaps(self):
        args = (45, 45, False, True, 7700, 7700)
        self.assertAlmostEqual(estimate_soc(*args, 10, 77000, .9), 45.025)
        self.assertEqual(estimate_soc(*args, 100, 77000, .9), 45)
        self.assertEqual(estimate_soc(48, 46, True, True, 7700, 7700, 10, 77000, .9), 46)
        self.assertIsNone(estimate_soc(None, None, False, True, 7700, 7700, 10, 77000, .9))

    def test_schedule_and_validation(self):
        settings = daily_settings({"schedule":"weekly", "weekdays":[0]}, 20)
        departure = next_departure(settings, NOW, ZoneInfo("Europe/Berlin"))
        self.assertEqual(departure.isoformat(), "2026-11-09T07:30:00+01:00")
        with self.assertRaises(ValueError):
            daily_settings({"target_soc": True}, 20)
        with self.assertRaises(ValueError):
            daily_settings({"schedule":"weekly", "weekdays":[]}, 20)
