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


## CPU requirements and startup errors

On **amd64/x86-64**, the NumPy version used by EOS requires **x86-64-v2** CPU features.
If Home Assistant runs in a VM, those features must be available to the guest, not only to the
physical host. This requirement does not apply to the **aarch64/ARM64** image.

If the add-on stops with `NumPy was built with baseline optimizations` and `X86_V2`, check the
VM's CPU model before changing EOS settings or reinstalling. Back up the VM, shut it down and
select a CPU model exposing x86-64-v2, or host passthrough if appropriate for the hypervisor and
any VM migration requirements. The physical CPU must also support those features.

See the [installation troubleshooting guide](https://akkudoktor-eos.readthedocs.io/en/latest/develop/install.html#numpy-x86-v2-startup-error)
and [issue #901](https://github.com/Akkudoktor-EOS/EOS/issues/901) for details.

## Features

* 🔋 Battery and storage optimization
* ☀️ PV forecast integration
* ⚡ Load and power profile optimization
* 🧠 Forecast-based optimization
* 🧩 Modular simulation and controller architecture
* 🏠 Native Home Assistant add-on integration
* 📊 Designed for extensibility with custom energy devices
