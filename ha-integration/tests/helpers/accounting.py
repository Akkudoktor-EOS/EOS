"""Shared test helpers (accounting); no tests are defined here."""
from custom_components.eos_energiezentrale.energy.eos.efficiency_curves import battery_curves, inverter_curves

from helpers.common import NOW


def sample(now=NOW, **changes):
    return {"time":now.isoformat(),"solar":1800,"grid":1800,"battery_charge":0,
            "battery_discharge":0,"battery_soc":0,"house_total":3600,
            "house":1800,"heat":900,"car":900,"price":30,**changes}


BATTERY_PROFILE = {
    'battery_model': 'Generic LFP home battery',
    'charge_efficiency': {'c_rate': [0.05, 0.1, 0.25, 0.5, 0.75, 1.0], 'efficiency': [0.975, 0.975, 0.97, 0.96, 0.95, 0.94],
                          'interpolation': 'linear', 'out_of_range_behavior': 'clamp_to_nearest'},
    'discharge_efficiency': {'c_rate': [0.05, 0.1, 0.25, 0.5], 'efficiency': [0.975, 0.975, 0.97, 0.96]},
}


INVERTER_PROFILE = {
    'inverter_model': 'Generic hybrid', 'nominal_power_w': 10000,
    'dc_to_ac_efficiency': {'load_fraction': [0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0],
                            'efficiency': [0.88, 0.93, 0.955, 0.965, 0.97, 0.968, 0.965]},
    'ac_to_dc_efficiency': {'load_fraction': [0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0],
                            'efficiency': [0.86, 0.92, 0.95, 0.96, 0.965, 0.963, 0.96]},
}


def curves(inverter=True):
    return {'battery': battery_curves(BATTERY_PROFILE),
            'inverter': inverter_curves(INVERTER_PROFILE, 5000) if inverter else None}
