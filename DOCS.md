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


## Address of EOS

Integrations in Home Assistant, such as EOS Energiezentrale, and other add-ons reach EOS at:

```text
http://ec9bffb2-eos:8503
```

This address works only inside Home Assistant, not in your browser. Open the dashboard with **Open Web UI**.

If you installed the add-on from another repository, such as a fork, the address is different: replace
`ec9bffb2-eos` with the host name that the page of the add-on shows.

EOS has no login, so the add-on does not publish the port 8503 in your network. Only if a program outside of
Home Assistant uses the REST API, open **Configuration → Network**, turn on **Show disabled ports**, enter `8503`
as the host port of `8503/tcp`, save, and restart the add-on. Everyone in your network can then use EOS.
