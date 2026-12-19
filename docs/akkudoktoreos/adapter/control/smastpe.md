% SPDX-License-Identifier: Apache-2.0
(control-smastpe-page)=

# SMA Sunny Tripower Smart Energy

## Device

```{figure} https://www.sma.de/fileadmin/_processed_/c/7/csm_SMA-Sunny-Tripower-Smart-Energy-Hero-2560_832a60c6cf.png
:height: 200px
:alt: Sunny Tripower Smart Energy
:target: https://www.sma.de/en/products/hybrid-inverters/sunny-tripower-smart-energy
:align: right

Picture: SMA
```

- **Controller type:** `sma:sunny-tripower-smart-energy`
- **Models:** Sunny Tripower Smart Energy (STP 5.0 to 10.0 SE) with a battery. Tested with an
  STP SE and a BYD Battery-Box Premium HVS.
- **Role:** controls the battery along the energy management plan; optionally curtails the PV
  power.
- **Protocol:** Modbus TCP, SMA Modbus register profile.

The controller executes the battery instructions of the energy management plan for one battery:
it sets the battery power, lets the inverter hold the grid connection point at a setpoint, or
holds it there itself with a grid power controller. It also reports the inverter's readings.
Without a valid instruction it hands the battery back to the inverter's own self-consumption
control.

## Prepare the device

- **Modbus TCP server on.** Enable the Modbus server of the inverter (web interface of the
  inverter, Modbus TCP, port 502).
- **Grid connection point meter registered at the inverter.** Register the SMA Energy Meter or
  Sunny Home Manager at the grid connection point in the inverter's own setup. The inverter
  needs it to hold the grid setpoint by itself (modes marked "inverter" below). It is a separate
  link to the same meter the [SMA Energy Meter](smaenergymeter.md) controller of EOS reads.
  Without it the controller falls back to its own grid power controller and battery setpoints
  (see "Without a meter in the inverter" below); registering the meter is recommended.
- **For PV curtailment only:** set the inverter parameter "active power limitation mode"
  (register 40210) to "plant control" (1079), and check the inverter's fallback timeout for a
  missing plant control. The controller checks the parameter on connect and does not use the PV
  limit without it; it never changes the parameter itself.
- **In EOS:** a battery device `devices/batteries/<battery_id>` and the inverter device with this
  `battery_id`. They give the power limits of the battery (see "Control behaviour").

## Connection

Modbus TCP on port 502, unit id 3. SMA expects all registers of one control method to be written
within 10 s and rewritten at least every 300 s; the controller does both.

## Configuration

Minimal:

```json
{
  "adapter": {
    "provider": ["Control"],
    "control": {
      "controllers": {
        "inverter1": {
          "controller_type": "sma:sunny-tripower-smart-energy",
          "host": "192.168.178.6",
          "battery_id": "battery1",
          "grid_power_key": "meter1:grid_net_w"
        }
      }
    }
  }
}
```

With PV curtailment, and the meter controller that provides the grid power:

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
          "host": "192.168.178.6",
          "battery_id": "battery1",
          "grid_power_key": "meter1:grid_net_w",
          "pv_curtailment": {"rated_power_w": 10000}
        }
      }
    }
  }
}
```

Every setting, with its default:

<!-- pyml disable line-length -->
```{include} ../../../_generated/configadapter.md
:start-after: <!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaStpeSettings begin -->
:end-before: <!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaStpeSettings end -->
```
<!-- pyml enable line-length -->

<!-- pyml disable line-length -->
```{include} ../../../_generated/configadapter.md
:start-after: <!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaPvCurtailmentSettings begin -->
:end-before: <!-- config-table akkudoktoreos.adapter.controllers.sma.smastpe.SmaPvCurtailmentSettings end -->
```
<!-- pyml enable line-length -->

## Shared data keys

Published as `<device_id>:<key>`:

| Key | Unit | Meaning, sign |
|---|---|---|
| `ac_power_w` | W | AC power of the inverter. |
| `dc_pv_power_w` | W | PV power of both DC inputs. |
| `bat_power_w` | W | Battery power, discharge positive, charge negative. |
| `bat_soc_percent` | % | State of charge of the battery. |
| `bat_soc_factor` | 0..1 | State of charge, in the unit of the SoC measurement of EOS. |
| `bat_temperature_c` | °C | Battery temperature. |

Read from other controllers: the grid power from `grid_power_key`, in W, positive when drawing
from the grid, typically `meter1:grid_net_w` of the [SMA Energy Meter](smaenergymeter.md). Older
than `grid_power_max_age_s` or missing, the grid power controller holds the battery at 0 W.

## Readings as measurements

```json
{
  "adapter": {
    "control": {
      "device_measurement_data_keys": {"battery1-soc-factor": "inverter1:bat_soc_factor"}
    }
  }
}
```

Map the SoC to the SoC measurement of the battery device. If a BYD Battery-Box is connected, its
BMU reports the SoC too ([BYD Battery-Box Premium](bydbatterybox.md)); map only one of them.

## Control behaviour

The operation mode factor (0.0 to 1.0) of the plan is the power relative to the maximum charge or
discharge power the battery allows at its current temperature and SoC.

<!-- pyml disable line-length -->
| Mode | Who regulates | Behaviour |
|---|---|---|
| `IDLE` | inverter | Neither charge nor discharge. |
| `SELF_CONSUMPTION`, `PEAK_SHAVING` | inverter | Grid setpoint 0 W; the factor limits charge and discharge. |
| `NON_EXPORT` | controller (grid power controller) | Grid held at 0 W; if the battery cannot take the surplus, the PV power is curtailed (optional). |
| `GRID_SUPPORT_EXPORT` | inverter | Grid setpoint: export of factor × maximum discharge power. |
| `GRID_SUPPORT_IMPORT` | inverter | Grid setpoint: import of factor × maximum charge power, at most the AC charge power of the inverter device. |
| `FORCED_CHARGE` | controller (setpoint) | Battery charges with factor × maximum charge power, at most the AC charge power plus the PV power. |
| `FORCED_DISCHARGE` | controller (setpoint) | Battery discharges with factor × maximum discharge power. |
| `FAULT`, unplanned modes, no instruction | inverter | Safe state: the inverter's self-consumption control, grid setpoint 0 W. |
<!-- pyml enable line-length -->

**Without a meter in the inverter.** On every connect the controller checks whether a grid
connection point meter is registered at the inverter: without one, the inverter reports its grid
power (registers 30865, 30867) as not available. This check is a heuristic, not confirmed by SMA
and not yet verified on a real STP-SE: check the result in the status after the first connect,
and set `inverter_grid_meter` to `present` or `absent` if it is wrong. Without a meter the modes
the inverter regulates are executed by the controller:

<!-- pyml disable line-length -->
| Mode | Who regulates | Behaviour |
|---|---|---|
| `SELF_CONSUMPTION`, `PEAK_SHAVING` | controller (grid power controller) | Grid held at 0 W; the factor limits charge and discharge. |
| `GRID_SUPPORT_EXPORT` | controller (setpoint) | Battery discharges with factor × maximum discharge power. |
| `GRID_SUPPORT_IMPORT` | controller (setpoint) | Battery charges as with `FORCED_CHARGE`. |
| `IDLE`, `FAULT`, unplanned modes, no instruction | controller (setpoint) | Battery held at 0 W. |
<!-- pyml enable line-length -->

The other modes are the same. On shutdown the controller releases the PV limit and only
deactivates its setpoint, and the inverter returns to its own operation. The result is logged on
connect when it changes, shown in the status (`inverter_grid_meter`: `present` or `absent`, a
badge in EOSdash) and in the report of the diagnostics tool.

**Battery limits.** The limits are resolved like for the optimization: the battery profile
(temperature and SoC derating, hard temperature cutoffs), the operational SoC range of the
battery, the maximum AC power and AC charge power of the inverter device, and the maximum powers
the inverter reports. They are evaluated in every control interval, and configuration changes
apply live. Without SoC or temperature reading the battery is held at 0 W. If the battery or
inverter device cannot be resolved, the last usable limits are kept; without any, the battery is
held at 0 W and an error is logged.

**PV curtailment.** With `pv_curtailment`, `NON_EXPORT` limits the AC output of the inverter
(register 41255, percent of `rated_power_w`) when the battery cannot take the surplus and export
persists for `hold_s`. The limit is a persistent inverter parameter: it is written rarely (at most
every `min_write_interval_s`, in steps of `step_percent`) and released to 100 % when leaving
`NON_EXPORT`, when the battery can take the surplus again, in the safe state and on shutdown. If
EOS stops without releasing it, the inverter's own fallback timeout for a missing plant control
applies.

## Diagnostics tool

The tool runs the real control code against the inverter and shows what the controller reads,
decides and writes. By default it does not write (dry run).

```bash
uv run python -m akkudoktoreos.adapter.controllers.sma.smastpediagnostics \
    --host 192.168.178.6 --meter-serial 1900123456 --interval 5
```

- `--mode FORCED_CHARGE --factor 0.5`: show the writes of a mode.
- `--pv-rated-power-w 10000`: also read the PV limit registers and show the PV limiter.
- `--inverter-grid-meter absent`: as the setting `inverter_grid_meter`; by default the tool
  detects the meter and reports the result on connect.
- `--write-registers`: send the writes; on exit the inverter is left to itself, as by the
  controller on shutdown.
- `--json`: one JSON object per line.

## Troubleshooting

- **The battery is held at 0 W.** The grid power is missing or older than
  `grid_power_max_age_s` (check the meter controller), or the SoC or temperature reading is
  missing. The log names the missing input.
- **The grid is not held at the setpoint in the "inverter" modes.** No grid connection point meter
  is registered at the inverter, see "Prepare the device", but the controller sees one. Check the
  status: with `inverter_grid_meter` `present`, set the setting to `absent`.
- **The status says `absent` although a meter is registered.** The inverter reports no grid
  power; check the meter in the inverter's setup, or set `inverter_grid_meter` to `present`.
- **PV curtailment does nothing.** "Active power limitation mode" is not "plant control"; the log
  says so on connect.
- **The inverter reports "Timeout in communication for active power limitation".** Set
  `pv_curtailment.keepalive_s` below the inverter's timeout.

## Sources

- [SMA Sunny Tripower Smart Energy](https://www.sma.de/en/products/hybrid-inverters/sunny-tripower-smart-energy)
- [Modbus register reference of the STP SE](https://github.com/Optic00/ha-modbus-akku-adapter/blob/main/docs/modbus-register-referenz.md)
  (community). SMA's own Modbus documentation of the inverter is the authority; the diagnostics
  tool shows the values your inverter reports.
