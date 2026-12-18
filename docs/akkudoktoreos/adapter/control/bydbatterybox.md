% SPDX-License-Identifier: Apache-2.0
(control-bydbatterybox-page)=

# BYD Battery-Box Premium

## Device

```{figure} https://www.bydbatterybox.com/wp-content/uploads/2020/01/HV_small_yellow.jpg.png
:height: 200px
:alt: Battery-Box Premium
:target: https://www.bydbatterybox.com/
:align: right

Picture: BYD
```

- **Controller type:** `byd:battery-box-premium`
- **Models:** Battery-Box Premium HVS, HVM and HVL with the Ethernet battery management unit
  (BMU), up to three towers. Tested with an HVS of two towers of four modules (BMU firmware
  3.26/3.27, BMS firmware 3.32). LVS, LVL, HVS+, HVM+ and HVB are not supported.
- **Role:** reports readings only. The inverter controls the battery.
- **Protocol:** Modbus RTU frames over TCP (not Modbus TCP).

The controller reads the state of the battery, its towers and cells from the BMU: SoC, voltages,
current, temperatures, energy counters, warnings and errors. It writes nothing but the requests
the BMU needs to answer with the details of a tower or its event log
([ADR 0013](../../../adr/0013-byd-monitor-writes-only-mailbox-requests.md)).

## Prepare the device

- **Wired network.** Connect the Ethernet port of the BMU. Its Wi-Fi access switches off after a
  while.
- **Route to the BMU.** The BMU has the fixed address 192.168.16.254. EOS needs a route to
  192.168.16.0/24 (e.g. a second address on the host's interface), or a forwarded address.
- **One client only.** While the controller is connected, BE Connect Plus or a Home Assistant
  integration cannot connect. Remove the controller from `adapter.control.controllers` before
  you use BE Connect Plus.

## Connection

TCP port 8080, unit id 1. A read takes about 75 ms, a tower request with its answer well under a
second.

## Configuration

```json
{
  "adapter": {
    "provider": ["Control"],
    "control": {
      "controllers": {
        "battery": {
          "controller_type": "byd:battery-box-premium",
          "host": "192.168.16.254"
        }
      }
    }
  }
}
```

Every setting, with its default:

<!-- pyml disable line-length -->
```{include} ../../../_generated/configadapter.md
:start-after: <!-- config-table akkudoktoreos.adapter.controllers.byd.bydbatterybox.BydBatteryBoxSettings begin -->
:end-before: <!-- config-table akkudoktoreos.adapter.controllers.byd.bydbatterybox.BydBatteryBoxSettings end -->
```
<!-- pyml enable line-length -->

The model is detected from the cell count per module (32: HVS, 16: HVM); HVL cannot be told apart
from HVM this way. If that fails, the model register of the BMU is used, which is not reliable:
an HVS was seen reporting HVL. Set `model` if the detection is wrong; a disagreement is logged.

## Shared data keys

Published as `<device_id>:<key>`. Current and power are positive when the battery discharges and
negative when it charges.

| Key | Unit | Meaning |
|---|---|---|
| `soc_factor` | 0..1 | State of charge, in the unit of the SoC measurement of EOS. |
| `soh_percent` | % | State of health. |
| `battery_voltage_v`, `output_voltage_v` | V | Battery and output voltage. |
| `current_a`, `power_w` | A, W | Current and power, discharge positive. |
| `cell_voltage_max_v`, `cell_voltage_min_v` | V | Highest and lowest cell voltage. |
| `cell_temperature_max_c`, `cell_temperature_min_c`, `bmu_temperature_c` | °C | Temperatures. |
| `charged_energy_kwh`, `discharged_energy_kwh` | kWh | Energy counters. |
| `bmu_error_bits` | | Error bits of the BMU. |
| `tower_count`, `module_count` | | Towers and modules. |
| `bms<n>_soc_percent` | % | SoC of tower n (1 to 3, only towers that exist). |
| `bms<n>_cell_voltage_max_v`, `bms<n>_cell_voltage_min_v` | V | Cell voltages of tower n. |
| `bms<n>_cell_temperature_max_c`, `bms<n>_cell_temperature_min_c` | °C | Cell temperatures of tower n. |
| `bms<n>_warning1_bits` to `bms<n>_warning3_bits`, `bms<n>_error_bits` | | Warnings and errors of tower n. |
| `bms<n>_balancing_cells` | | Number of cells of tower n being balanced. |

Set error or warning bits are logged once per change, with their names. The single cell voltages,
the temperature sensor values and the event log are only in the diagnostic log; the Control tab of
EOSdash graphs the cells and sensors of each tower.

Read from other controllers: none.

## Readings as measurements

```json
{
  "adapter": {
    "control": {
      "device_measurement_data_keys": {"battery1-soc-factor": "battery:soc_factor"}
    }
  }
}
```

Map the SoC to the SoC measurement of the battery device. If the inverter reports the SoC too
(e.g. the [SMA Sunny Tripower Smart Energy](smastpe.md)), map only one of them.

## Diagnostics tool

Close BE Connect Plus and stop the BYD controller of EOS first.

```bash
uv run python -m akkudoktoreos.adapter.controllers.byd.bydbatteryboxdiagnostics \
    --host 192.168.16.254 --count 2 --interval 10 --event-log-history
```

- `--read-only`: no tower requests, so no writes at all.
- `--json`: one JSON object per event, including the raw words of every read.
- `--model HVS`: set the model instead of detecting it.

## Troubleshooting

- **The controller cannot connect.** No route to 192.168.16.254, or another client (BE Connect
  Plus, Home Assistant) is connected.
- **The connect fails with an unsupported serial number.** Only HV towers (serial prefix `P03` or
  `E0P3`) are supported.
- **The readings of one tower are stale and the diagnostic log has `mailbox_error`.** The BMU did
  not answer the tower request within `timeout_s`; the connection is kept and the next request
  tries again.
- **A 5-module HVS shows no cells of its 5th module.** The BMU reports cells 1 to 128 only.

## Sources

- [BYD Battery-Box Premium](https://www.bydbatterybox.com/)
- BYD publishes no register map. The protocol was worked out by the community; every value is
  unchecked except those confirmed on the tested system. The sources and the register details
  are in the
  [developer notes](https://github.com/Akkudoktor-EOS/EOS/blob/main/src/akkudoktoreos/adapter/controllers/byd/README.md).
