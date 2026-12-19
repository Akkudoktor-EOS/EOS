% SPDX-License-Identifier: Apache-2.0
(control-smaenergymeter-page)=

# SMA Energy Meter

## Device

```{figure} https://www.sma.de/fileadmin/_processed_/e/1/csm_SMA-Energy-Meter-2-2560_ece9d0d632.png
:height: 200px
:alt: SMA Energy Meter
:target: https://www.sma.de/en/products/energy-management/sma-energy-meter
:align: right

Picture: SMA
```

- **Controller type:** `sma:energy-meter`
- **Models:** SMA Energy Meter (EMETER-20) and Sunny Home Manager, which send the same Speedwire
  telegrams.
- **Role:** reports readings only.
- **Protocol:** SMA Speedwire, UDP multicast.

The meter at the grid connection point sends its readings about once a second to the local
network. The controller receives the telegrams of one meter, selected by its serial number, and
publishes the grid power and grid energy. It sends nothing to the meter.

## Prepare the device

Nothing to set on the meter: it sends its telegrams by default. Note its serial number (type
label or Sunny Portal).

## Connection

- UDP multicast group 239.12.255.254, port 9522. EOS must be in the same network segment as the
  meter, or multicast must be routed to it. In a Docker container, use the host network.
- Any number of receivers: an inverter, a Sunny Home Manager and EOS can read the same meter.
- With several network interfaces, set `interface_ip` to the address of the interface in the
  meter's network.

## Configuration

```json
{
  "adapter": {
    "provider": ["Control"],
    "control": {
      "controllers": {
        "meter1": {
          "controller_type": "sma:energy-meter",
          "serial": 1900123456
        }
      }
    }
  }
}
```

Every setting, with its default:

<!-- pyml disable line-length -->
```{include} ../../../_generated/configadapter.md
:start-after: <!-- config-table akkudoktoreos.adapter.controllers.sma.smaenergymeter.SmaEnergyMeterSettings begin -->
:end-before: <!-- config-table akkudoktoreos.adapter.controllers.sma.smaenergymeter.SmaEnergyMeterSettings end -->
```
<!-- pyml enable line-length -->

## Shared data keys

Published as `<device_id>:<key>`, all from one telegram:

| Key | Unit | Meaning, sign |
|---|---|---|
| `grid_import_kwh` | kWh | Energy drawn from the grid, counter. |
| `grid_export_kwh` | kWh | Energy fed into the grid, counter. |
| `grid_import_w` | W | Power drawn from the grid. |
| `grid_export_w` | W | Power fed into the grid. |
| `grid_net_w` | W | Import minus export: positive when drawing from the grid. |

Read from other controllers: none. `grid_net_w` is the grid power of the
[SMA Sunny Tripower Smart Energy](smastpe.md) controller (`grid_power_key`).

## Readings as measurements

```json
{
  "adapter": {
    "control": {
      "grid_import_emr_data_keys": ["meter1:grid_import_kwh"],
      "grid_export_emr_data_keys": ["meter1:grid_export_kwh"]
    }
  }
}
```

The counters are stored as measurements `meter1_grid_import_kwh` and `meter1_grid_export_kwh` and
count as grid import and export energy meter readings.

## Diagnostics tool

The Speedwire module prints every telegram it receives, of all meters in the network, decoded:

```bash
uv run python -m akkudoktoreos.adapter.controllers.sma.smaspeedwire
```

No output: the multicast telegrams do not reach the host. Check with
`sudo tcpdump -ni any 'udp port 9522'`.

## Troubleshooting

- **No readings, the log says "no telegram ... re-joining multicast group".** The telegrams do
  not reach EOS: network segment, Docker network mode, or the wrong interface (`interface_ip`).
- **The log says "ignoring telegrams of meter ...".** Another meter is in the network; check
  `serial`.
- **"telegram lacks required values".** The meter's telegrams have no grid power or energy
  values; the controller ignores them. Check with the diagnostics tool what the meter sends.

## Sources

- [SMA Energy Meter](https://www.sma.de/en/products/energy-management/sma-energy-meter)
- [SMA Energy Meter protocol](https://developer.sma.de/fileadmin/content/www.developer.sma.de/docs/EMETER-Protokoll-TI-en-10.pdf)
  (SMA). The decoder follows the published protocol; its tests use synthetic telegrams.
