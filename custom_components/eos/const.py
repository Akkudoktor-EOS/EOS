"""Konstanten der EOS-Integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "eos"

# --- Haupteintrag -------------------------------------------------------------
CONF_URL: Final = "url"
CONF_WEBHOOK_ID: Final = "webhook_id"
CONF_ALGORITHM: Final = "algorithm"
CONF_PUSH_INTERVAL: Final = "push_interval"
CONF_CONFIGURE_EOS: Final = "configure_eos"
CONF_NOTIFY_BASE_URL: Final = "notify_base_url"
CONF_DATA_SOURCE: Final = "data_source"  # energy | dvhub | manual
CONF_DVHUB_URL: Final = "dvhub_url"

# Netz, PV, Haus (aus dem Energie-Dashboard)
CONF_GRID_IMPORT: Final = "grid_import_entity"
CONF_GRID_EXPORT: Final = "grid_export_entity"
CONF_GRID_POWER: Final = "grid_power_entity"
CONF_PV_ENERGY: Final = "pv_energy_entity"
CONF_PV_POWER: Final = "pv_power_entity"
CONF_LOAD_ENERGY: Final = "load_energy_entity"

# PV-Anlage und Standort
CONF_PV_PLANES: Final = "pv_planes"  # [{"kwp", "azimuth", "tilt"}]
CONF_PV_KWP: Final = "pv_kwp"
CONF_PV_AZIMUTH: Final = "pv_azimuth"
CONF_PV_TILT: Final = "pv_tilt"
CONF_LATITUDE: Final = "latitude"
CONF_LONGITUDE: Final = "longitude"
CONF_INVERTER_KW: Final = "inverter_kw"

# Tarife
CONF_IMPORT_MODE: Final = "import_mode"  # fixed | dynamic
CONF_IMPORT_FIXED_CT: Final = "import_fixed_ct"
CONF_IMPORT_FEE_CT: Final = "import_fee_ct"
CONF_IMPORT_VAT: Final = "import_vat_percent"
CONF_FEEDIN_MODE: Final = "feedin_mode"  # fixed | spot | dashboard
CONF_FEEDIN_FIXED_CT: Final = "feedin_fixed_ct"

# --- Geraete (Unter-Eintraege) -----------------------------------------------
SUBENTRY_BATTERY: Final = "battery"
SUBENTRY_EV: Final = "ev"

CONF_NAME: Final = "name"
CONF_DEVICE_ID: Final = "device_id"
CONF_CAPACITY_KWH: Final = "capacity_kwh"
CONF_MAX_CHARGE_KW: Final = "max_charge_kw"
CONF_MAX_DISCHARGE_KW: Final = "max_discharge_kw"
CONF_MIN_SOC: Final = "min_soc_pct"
CONF_SOC_ENTITY: Final = "soc_entity"
CONF_POWER_ENTITY: Final = "power_entity"
CONF_PLUGGED_ENTITY: Final = "plugged_entity"
CONF_EV_SOURCE: Final = "ev_source"  # ha | evcc
CONF_EVCC_URL: Final = "evcc_url"
CONF_EVCC_LOADPOINT: Final = "evcc_loadpoint"
CONF_DEFAULT_TARGET_SOC: Final = "default_target_soc"
CONF_DEFAULT_DEPARTURE: Final = "default_departure"

# Steuerung
CONF_CONTROL: Final = "control"  # none | setpoint | select | evcc | current | switch
CONF_CONTROL_ENTITY: Final = "control_entity"
CONF_SETPOINT_SIGN: Final = "setpoint_sign"  # charge_positive | discharge_positive
CONF_SETPOINT_NORMAL: Final = "setpoint_normal"
# Netz-Sollwert (z. B. Victron ESS): EOS gibt vor, wie viel vom Netz kommt; der Akku gleicht aus
CONF_GRID_SIGN: Final = "grid_sign"  # import_positive | export_positive
CONF_GRID_NORMAL: Final = "grid_normal_w"
CONF_GRID_MAX_IMPORT_KW: Final = "grid_max_import_kw"
CONF_GRID_MAX_EXPORT_KW: Final = "grid_max_export_kw"
CONF_SELECT_MAP: Final = "select_map"
CONF_MIN_CURRENT: Final = "min_current"
CONF_MAX_CURRENT: Final = "max_current"
CONF_PHASES: Final = "phases"
CONF_EVCC_IDLE_MODE: Final = "evcc_idle_mode"

# Verhaltensgruppen, auf die alle EOS-Betriebsmodi abgebildet werden
GROUP_NORMAL: Final = "normal"
GROUP_CHARGE: Final = "charge"
GROUP_HOLD: Final = "hold"
GROUP_DISCHARGE: Final = "discharge"
GROUPS: Final = [GROUP_NORMAL, GROUP_CHARGE, GROUP_HOLD, GROUP_DISCHARGE]

MODE_GROUP: Final = {
    "SELF_CONSUMPTION": GROUP_NORMAL,
    "PEAK_SHAVING": GROUP_NORMAL,
    "RAMP_RATE_CONTROL": GROUP_NORMAL,
    "FREQUENCY_REGULATION": GROUP_NORMAL,
    "FORCED_CHARGE": GROUP_CHARGE,
    "GRID_SUPPORT_IMPORT": GROUP_CHARGE,
    "NON_EXPORT": GROUP_HOLD,
    "IDLE": GROUP_HOLD,
    "RESERVE_BACKUP": GROUP_HOLD,
    "OUTAGE_SUPPLY": GROUP_HOLD,
    "FAULT": GROUP_HOLD,
    "FORCED_DISCHARGE": GROUP_DISCHARGE,
    "GRID_SUPPORT_EXPORT": GROUP_DISCHARGE,
}

ALGORITHMS: Final = ["GENETIC", "GENETIC0"]  # FLEET folgt (upstream PR #1494)
DEFAULT_ALGORITHM: Final = "GENETIC"
DEFAULT_PUSH_INTERVAL: Final = 30
DEFAULT_URL: Final = "http://localhost:8503"
URL_CANDIDATES: Final = [
    "http://eos:8503",
    "http://localhost:8503",
    "http://homeassistant.local:8503",
]

DEFAULT_IMPORT_FEE_CT: Final = 15.0
DEFAULT_IMPORT_VAT: Final = 19.0
DEFAULT_IMPORT_FIXED_CT: Final = 30.0
DEFAULT_FEEDIN_FIXED_CT: Final = 7.9

# Schluessel, unter denen die Integration ihre Zaehlerstaende in EOS ablegt (kWh, kumulativ)
EOS_KEY_GRID_IMPORT: Final = "ha_grid_import_kwh"
EOS_KEY_GRID_EXPORT: Final = "ha_grid_export_kwh"
EOS_KEY_PV: Final = "ha_pv_production_kwh"
EOS_KEY_LOAD: Final = "ha_load_kwh"

PLAN_POLL_SECONDS: Final = 300
# Ab diesem Alter gilt ein Plan als veraltet -> Rueckfall auf Normalbetrieb
PLAN_STALE_SECONDS: Final = 3 * 3600
# Gleiche Vorgabe hoechstens so oft erneut senden
CONTROL_REASSERT_SECONDS: Final = 900

EVENT_INSTRUCTION: Final = "eos_instruction"
STATIC_URL: Final = "/eos_static"
CARD_URL: Final = f"{STATIC_URL}/eos-plan-card.js"

# Netz-Sollwert: so oft nachregeln, und erst ab dieser Abweichung neu schreiben
GRID_TRACK_SECONDS: Final = 10
GRID_DEADBAND_W: Final = 150

# Woerter, an denen typische Regler-Entities erkannt werden (nur Vorschlaege)
GRID_SETPOINT_WORDS: Final = (
    "grid_setpoint",
    "grid_set_point",
    "netz_sollwert",
    "netzsollwert",
    "ac_power_setpoint",
    "sollwert_netz",
)
BATTERY_SETPOINT_WORDS: Final = (
    "akku_sollwert",
    "batterie_sollwert",
    "battery_setpoint",
    "battery_power_setpoint",
    "charge_power_setpoint",
)
BATTERY_MODE_WORDS: Final = (
    "wechselrichter_modus",
    "arbeitsmodus",
    "work_mode",
    "working_mode",
    "ess_mode",
    "battery_mode",
    "storage_mode",
    "betriebsmodus",
)
EV_CURRENT_WORDS: Final = (
    "wallbox_ladestrom",
    "ladestrom",
    "charge_current",
    "charging_current",
    "max_current",
)
EV_SWITCH_WORDS: Final = (
    "wallbox_freigabe",
    "laden_freigabe",
    "charging_enable",
    "charge_enable",
    "charging",
)
