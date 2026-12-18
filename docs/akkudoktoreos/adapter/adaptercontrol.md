% SPDX-License-Identifier: Apache-2.0
(adapter-control-page)=

# Control Adapter

The Control adapter connects EOS to local devices directly, without a home automation system in
between. It runs one **device controller** per configured device. A device controller carries out
the energy management plan on its device, reports the device's readings, or both. One that only
reports readings watches the device and never changes it.

:::{admonition} Warning
:class: warning
Device controllers write to real devices, e.g. the battery power and the PV curtailment of an
inverter. Check the settings of every controller before you enable the adapter.
:::

## Enable the adapter

Add `Control` to `adapter.provider` and configure the controllers in
`adapter.control.controllers`, keyed by a device id of your choice:

```json
{
  "adapter": {
    "provider": ["Control"],
    "control": {
      "controllers": {
        "meter1": {
          "controller_type": "sma:energy-meter",
          "serial": 1900123456
        },
        "inverter1": {
          "controller_type": "sma:sunny-tripower-smart-energy",
          "host": "192.168.1.20",
          "battery_id": "battery1",
          "grid_power_key": "meter1:grid_net_w"
        }
      }
    }
  }
}
```

`controller_type` selects the kind of device and so the settings the controller takes. The other
settings of a type have defaults, see the configuration reference of `adapter.control`.

At every energy management run the adapter starts the configured controllers that are not running
yet and stops the controllers that were removed or whose settings changed; the changed ones start
again with the new settings. Before the optimization the readings of the controllers are written
to the measurements, after it the controllers get the new plan.

## Controller types

Each controller type has a device page: how to prepare the device, connect and configure it, the
readings it provides and, for a controller that controls, how it executes the plan.

<!-- pyml disable line-length -->
| Device | Controller type | Role |
|---|---|---|
| [SMA Energy Meter](control/smaenergymeter.md) | `sma:energy-meter` | Reports grid power and grid energy. |
| [SMA Sunny Tripower Smart Energy](control/smastpe.md) | `sma:sunny-tripower-smart-energy` | Controls the battery along the plan, optionally curtails the PV power. |
| [BYD Battery-Box Premium](control/bydbatterybox.md) | `byd:battery-box-premium` | Reports the state of the battery, its towers and cells. |
<!-- pyml enable line-length -->

```{toctree}
:hidden:

control/smaenergymeter.md
control/smastpe.md
control/bydbatterybox.md
```

## Typical setups

- **SMA hybrid inverter with SMA Energy Meter**: `sma:energy-meter` provides the grid power
  `meter1:grid_net_w` and the grid energy counters; `sma:sunny-tripower-smart-energy` reads the
  grid power through its `grid_power_key` and controls the battery. The same meter is also
  registered at the inverter as its grid connection point meter.
- **Add a BYD Battery-Box Premium** behind the inverter: `byd:battery-box-premium` reports the
  battery details; map the SoC from either the BMU or the inverter, not both.

## Shared data

Controllers publish their current values as **shared data keys** `<device_id>:<key>`, e.g.
`meter1:grid_net_w`, for other controllers to use. The STP-SE controller, for example, takes the
grid power from the key named in its `grid_power_key`.

## Readings as measurements

Shared data keys become measurements by their entries in `adapter.control` (see
[ADR 0014](../../adr/0014-measurement-mapping-at-the-control-adapter.md)):

```json
{
  "adapter": {
    "control": {
      "grid_import_emr_data_keys": ["meter1:grid_import_kwh"],
      "grid_export_emr_data_keys": ["meter1:grid_export_kwh"],
      "device_measurement_data_keys": {"battery1-soc-factor": "inverter1:bat_soc_factor"}
    }
  }
}
```

- An energy meter reading goes into the list of its role: `load_emr_data_keys`,
  `grid_import_emr_data_keys`, `grid_export_emr_data_keys` or `pv_production_emr_data_keys`. It
  is stored as measurement `<device_id>_<key>`, e.g. `meter1_grid_import_kwh`, and counts like the
  keys of `measurement.<role>_emr_keys`.
- A reading that a device measures goes into `device_measurement_data_keys`, keyed by the
  measurement key of the device, e.g. the SoC of a battery.

The readings are written at the start of every energy management run. A reading older than the
`measurement_max_age_s` of its controller is skipped, e.g. while the device is not reachable.

## Diagnostic log

Every controller takes `diagnostic_log_capacity` besides the settings of its type: the number of
diagnostic events (e.g. register reads and writes, calculated set points) the controller keeps in
memory. The default `0` switches the diagnostic log off.

## Diagnostics tools

Each device type comes with a command line tool that talks to the device without EOS, e.g. to
check the connection and the register values before the controller is configured. The device
pages describe them.
