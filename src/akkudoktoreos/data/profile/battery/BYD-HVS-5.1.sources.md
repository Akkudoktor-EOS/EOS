# BYD Battery-Box Premium HVS 5.1 profile data sources

This document describes the planning values in [BYD-HVS-5.1.json](BYD-HVS-5.1.json).
The profile was contributed in [issue #1888](https://github.com/Akkudoktor-EOS/EOS/issues/1888).

## Manufacturer specifications

The [BYD Battery-Box Premium HVS datasheet, version 1.0](https://bydbatterybox.com/uploads/downloads/BCU2.0_BBOX_HVS_Datasheet_EN_V1.0_250328-67ee42d4ced21.pdf#page=2)
lists LFP chemistry, 5.12 kWh usable energy, 204.8 V nominal voltage,
25 A maximum output current and 50 A peak output current for 3 seconds.
It gives an operating range of −10 to +50 °C, derating from −10 to +5 °C,
and at least 96% round-trip efficiency.

## Derived values and planning estimates

- The 5.12 kW charge and discharge caps use 204.8 V × 25 A as a nominal-voltage
  reference. The cited output-current rating does not establish a charging rating.
  The short peak current is not represented.
- EOS uses 5.12 kWh usable energy over a 0–100% profile SOC range. The mapping
  between reported SOC and usable energy has not been verified.
- The equal one-way charge and discharge efficiency curves were estimated in
  the issue contribution. The datasheet does not provide these curves. Near
  0.2C is assumed as the reference for the round-trip specification because it
  is the test condition stated for usable energy; the datasheet does not state
  the C-rate for round-trip efficiency. Above about 0.25C, the estimated
  round-trip efficiency is below 96%. The curves are assumptions, not measured
  BYD values. Inverter conversion losses are handled separately.
- The temperature and SOC limit maps are estimates. The datasheet does not
  provide their numerical shape. The 0 °C charging cutoff and the 0.8C charge
  limit at 100% SOC follow the [generic LFP profile](generic-lfp.json).
  The charge map is zero at 0 °C; EOS applies the hard cutoffs strictly
  outside their thresholds.
- The full-charge interval is unknown and left unset. The installed battery
  management system and inverter determine actual operating limits.

## Still unknown

The one-way efficiency curves, quantitative temperature and SOC derating,
charging power rating, reported-SOC mapping and full-charge interval need
manufacturer data or suitable measurements. The contributed profile has not
been verified against a real battery.
