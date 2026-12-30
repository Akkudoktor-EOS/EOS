# AlphaESS SMILE-BAT-8.2PH indoor: profile data sources

This document describes `AlphaESS-SMILE-BAT-8.2PH-indoor.json`, an EOS planning
profile for **one indoor module**. The profile does not replace the battery
management system or inverter limits.

## Manufacturer specifications

The [AlphaESS SMILE-T10-HV datasheet (V04, 2022)](https://www.alphaess.com/Public/Uploads/uploadfile/files/20221122/Datasheet_EN_SMILE-T10-HV_V04.13092022.pdf#page=2)
lists:

- LFP chemistry, 8.2 kWh nominal and 7.8 kWh usable energy per module, and 95% depth of discharge.
- 256 V nominal voltage and 32 A maximum battery charging/discharging current.
- One to six battery modules in parallel.

The [indoor SMILE-BAT-8.2PH datasheet](https://us.alphaess.com/Public/Uploads/uploadfile/files/20220715/Datasheet_EN_SMILE-BAT-8.2PH%28Indoor%29_V01.11052021.pdf#page=2)
identifies the indoor variant and specifies 240–288 V operating voltage and
32 A maximum charging and discharging current.

The [SMILE-T10-HV owner's manual, section 9.2](https://5618470.fs1.hubspotusercontent-ap1.net/hubfs/5618470/AlphaESS%20SMILE%20T10%20HV%20Owners%20Manual.pdf#page=41)
lists indoor operating temperatures of 0–49 °C for charging and −10–49 °C
for discharging. It notes derating at temperature extremes; it does not
provide numerical temperature/SOC limit maps.

The T10-HV datasheet also lists 10 kW and 40 A maximum charge/discharge
ratings for the **inverter**. These are separate from the single module's
battery current rating.

## EOS planning assumptions and derived values

- EOS uses **7.8 kWh usable energy** in `nominal_capacity_wh` over a 0–100%
  profile SOC range. This is a planning convention, not a confirmed mapping
  of AlphaESS-reported SOC to usable energy. If reported SOC is referenced
  to gross energy, configured SOC limits can understate available energy.
- The 8.192 kW charge and discharge power caps are calculated as 256 V
  nominal voltage × 32 A. They are nominal-voltage references, not published
  continuous power ratings or limits measured on this installation.
- Charge and discharge efficiency curves and temperature/SOC limit maps are
  copied from EOS's [generic LFP profile](generic-lfp.json). They are generic
  planning estimates, **not AlphaESS measurements or manufacturer curves**.
  Battery-side efficiency excludes inverter conversion and standby losses.
- At 25 °C and the default 7.8 kWh capacity, the generic maps give a maximum
  1C charge rate (7.8 kW) and 0.5C discharge rate (3.9 kW), both below the
  8.192 kW cap. EOS uses the effective capacity, including any installation
  adjustment, when converting C-rates to power.
- EOS inhibits charging strictly below 0 °C or above 49 °C and discharging
  strictly below −10 °C or above 49 °C. These thresholds encode the manual's
  ranges; the manual does not establish exact endpoint behavior. The generic
  maps already give zero charge at 0 °C and zero discharge at −10 °C.
- No full-charge interval is specified; `null` means the interval is unknown.
  User-configured SOC limits and the installed BMS and inverter can impose
  further restrictions.

## Still unknown

AlphaESS-specific one-way efficiency curves, quantitative temperature/SOC
derating and taper, actual continuous battery power limits, the SOC mapping,
and any required full-charge interval are not established by these sources.
A system-level energy counter ratio must not be presented as battery-only
efficiency without validating meter boundaries, resets, data quality and SOC.
