<!--
  DOCS.md is used by Home Assistant for the Add-on Store documentation.
-->

# Akkudoktor-EOS – Home Assistant Add-on Documentation

## Overview

**Akkudoktor-EOS** is a Home Assistant add-on that optimizes household energy flows such as battery storage, photovoltaic (PV) generation, grid usage, and controllable loads.

The add-on is designed to be *practical and user-focused*: once configured, it runs automatically in the background and integrates seamlessly with Home Assistant. Advanced optimization logic and simulations are handled internally — no programming required.

EOS is especially suited for users who:

* Have a home battery and/or PV system
* Want to use forecasts to make smarter energy decisions
* Prefer a transparent, configurable, and locally running solution


## Features

* 🔋 Battery and storage optimization
* ☀️ PV forecast integration
* ⚡ Load and power profile optimization
* 🧠 Forecast-based optimization
* 🧩 Modular simulation and controller architecture
* 🏠 Native Home Assistant add-on integration
* 📊 Designed for extensibility with custom energy devices


## Tokens and passwords

Settings made in EOSdash are saved to `EOS.config.json` in plain text, also tokens, API keys and
passwords. To keep them out of this file, provide them with the option `env` in the
**Configuration** tab of the add-on:

```yaml
env:
  - name: EOS_ELECPRICE__TIBBER__ACCESS_TOKEN
    value: "!secret tibber_token"
  - name: EOS_ADAPTER__MQTT__PASSWORD
    value: "!secret mqtt_password"
```

* `name` is `EOS_` and the path of the setting in upper case, with `__` between the levels. Every
  EOS setting works, not only secrets.
* `value` is the value in quotes, or a reference to an entry in the `secrets.yaml` of Home Assistant:
  `tibber_token: "your token"`.
* Restart the add-on after a change.

The options have priority over `EOS.config.json`. A value that you set in EOSdash has priority over
the options until the next restart, and is saved to `EOS.config.json`.

### Move an existing token

1. Add the token to the option `env` and restart the add-on. The log then names the settings that
   `EOS.config.json` still holds.
2. In EOSdash, enter `""` (two quotes) for the setting and save the configuration.
3. Restart the add-on. It now uses the token from the option.

### What a backup contains

A backup of the add-on contains its options. With `!secret`, it contains only the reference if the
Supervisor has version 2026.10.0 or later. A value entered directly, or an older Supervisor, puts the
token into the backup in plain text. A backup of Home Assistant itself contains `secrets.yaml`.

Backups made before still contain the old token. Replace it at its provider to be safe.
