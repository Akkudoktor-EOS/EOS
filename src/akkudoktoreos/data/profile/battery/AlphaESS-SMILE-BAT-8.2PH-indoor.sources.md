# AlphaESS SMILE-BAT-8.2PH indoor: profile data sources

This document describes `AlphaESS-SMILE-BAT-8.2PH-indoor.json`, an EOS planning
profile for **one indoor module** by default. The profile does not replace the battery
management system or inverter limits.

## Manufacturer specifications

The [AlphaESS SMILE-T10-HV datasheet (V04, 2022)](https://www.alphaess.com/Public/Uploads/uploadfile/files/20221122/Datasheet_EN_SMILE-T10-HV_V04.13092022.pdf#page=2)
lists:

- LFP chemistry, 8.2 kWh nominal and 7.8 kWh usable energy per module, and 95% depth of discharge.
- 256 V nominal voltage and 32 A maximum battery charging/discharging current.
- One to six battery modules in parallel and an operating range of −10 to 50 °C.

The [indoor SMILE-BAT-8.2PH datasheet](https://us.alphaess.com/Public/Uploads/uploadfile/files/20220715/Datasheet_EN_SMILE-BAT-8.2PH%28Indoor%29_V01.11052021.pdf#page=2)
identifies the indoor variant and specifies 240–288 V operating voltage and
32 A maximum charging and discharging current. It gives a 10–50 °C operating
range and warns of reduced performance outside that range.

The [SMILE-T10-HV owner's manual, section 9.2](https://5618470.fs1.hubspotusercontent-ap1.net/hubfs/5618470/AlphaESS%20SMILE%20T10%20HV%20Owners%20Manual.pdf#page=41)
specifies a maximum of **1C (32 A)** in both directions for the indoor module.
EOS uses its 0–49 °C charging and −10–49 °C discharging ranges because only
the manual distinguishes the two directions. It mentions derating at the
extremes without specifying numerical temperature/SOC maps.

The T10-HV datasheet also lists 10 kW and 40 A maximum charge/discharge
ratings for the **inverter**. These are separate from the single module's
battery current rating.

## EOS planning assumptions and derived values

- EOS uses **7.8 kWh usable energy** in `nominal_capacity_wh` over a 0–100%
  profile SOC range. This is a planning convention, not a confirmed mapping
  of AlphaESS-reported SOC to usable energy. If reported SOC is referenced
  to gross energy, configured SOC limits can understate available energy.
- At 25 °C and 50% SOC, 1C gives 7.8 kW in either direction. The product
  of 256 V and 32 A (8.192 kW) is a nominal-voltage reference. A fixed cap
  at that value would incorrectly restrict parallel modules.
- For two to six identical modules in parallel, set
  `profile_adjustment.nominal_capacity_wh` to 7,800 times the module count.
  Set both `max_charge_power_w` and `max_discharge_power_w` in
  `profile_adjustment` to the actual system limits, including the inverter.
- The [generic LFP profile](generic-lfp.json) supplies the charge map and
  charge efficiency. Discharge uses 1C at the 20, 25 and 35 °C grid points
  for all SOC values and retains the generic estimates at the other points.
  EOS interpolates between points. The choice of 20–35 °C is an estimate.
- Discharge efficiency follows generic LFP discharge through 0.5C and
  uses the generic charge estimates at 0.75C (95%) and 1C (94%). These
  battery-side estimates exclude inverter conversion and standby losses.
- EOS inhibits charging strictly below 0 °C or above 49 °C and discharging
  strictly below −10 °C or above 49 °C. These thresholds encode the manual's
  ranges. The manual does not establish exact endpoint behavior. The
  maps already give zero charge at 0 °C and zero discharge at −10 °C.
- No full-charge interval is specified. `null` means the interval is unknown.
  User-configured SOC limits and the installed BMS and inverter can impose
  further restrictions.

## Still unknown

AlphaESS-specific one-way efficiency curves, quantitative temperature/SOC
derating and taper, actual continuous battery power limits, the SOC mapping,
and any required full-charge interval are not established by these sources.
A system-level energy counter ratio must not be presented as battery-only
efficiency without validating meter boundaries, resets, data quality and SOC.
