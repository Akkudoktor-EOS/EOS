# AlphaESS SMILE-BAT-8.2PH: evidence for a battery profile

This document records sources and assumptions for the EOS profile of one indoor
SMILE-BAT-8.2PH module. The packaged profile uses generic LFP estimates where
model-specific efficiency curves and temperature/SOC limit maps are unavailable.
The profile's 5–100% technical SOC range is a planning assumption derived from
95% depth of discharge, not a confirmed mapping to displayed SOC; it may count
a reserve twice if the battery already normalizes its SOC. The user must verify
the correct SOC convention and adjust the profile for their installation.

## Published specifications

The [AlphaESS SMILE-T10-HV datasheet (V04, 2022)](https://www.alphaess.com/Public/Uploads/uploadfile/files/20221122/Datasheet_EN_SMILE-T10-HV_V04.13092022.pdf#page=2)
lists the following battery module specifications:

- Chemistry: lithium iron phosphate (LFP).
- Nominal energy: 8.2 kWh per module; usable energy: 7.8 kWh at 95% depth of discharge.
- Nominal voltage: 256 V.
- Maximum charge/discharge current: 32 A.
- Operating temperature range: −10 to 50 °C, with performance potentially limited at temperature extremes.
- One to six battery modules may be connected in parallel.

The same datasheet lists a 10 kW maximum charge/discharge power and 40 A
maximum charge/discharge current for the SMILE-T10-HV inverter. These are
inverter specifications, not a measured continuous power rating for a single
battery module. Multiplying 256 V by 32 A gives 8.192 kW at nominal voltage;
this is an arithmetic reference, not an independently established operating
limit. AlphaESS notes that charge/discharge current can be derated with
temperature and SOC in its
[product brochure](https://www.alphaess.com/Public/Uploads/uploadfile/files/20230629/AlphaESS_ProductBrochure_AU_V02.20230421.pdf#page=10).

## Indoor-variant sources and temperature ranges

The [indoor SMILE-BAT-8.2PH battery datasheet](https://us.alphaess.com/Public/Uploads/uploadfile/files/20220715/Datasheet_EN_SMILE-BAT-8.2PH%28Indoor%29_V01.11052021.pdf#page=2)
also specifies 240–288 V operating voltage, IP21 protection and 32 A maximum
charge and discharge current. The temperature range in its extracted text
should be checked against the original PDF before using its lower bound.

The [SMILE-T10-HV owner's manual, section 9.2](https://5618470.fs1.hubspotusercontent-ap1.net/hubfs/5618470/AlphaESS%20SMILE%20T10%20HV%20Owners%20Manual.pdf#page=41)
separately lists the indoor variant's operating temperature as 0–49 °C for
charging and −10–49 °C for discharging, with derating at temperature extremes.
The manual does not supply numerical derating maps. Its tabulated endpoints
and EOS's strict cutoff comparisons should be checked when encoding them.

## Remaining evidence needed

- Battery-side one-way charge and discharge efficiency versus C-rate, with a
  defined measurement boundary. Inverter conversion and standby losses must
  not be represented as battery-only efficiency.
- Charge and discharge limits versus battery temperature and SOC, including
  taper and derating.
- Technical SOC bounds and the relationship between displayed SOC, nominal
  energy and usable energy. A 95% depth-of-discharge specification alone does
  not determine how displayed SOC maps to technical SOC.
- Reconcile the temperature ranges across applicable document revisions and
  determine boundary semantics for EOS cutoffs.
- Confirmation of how the EOS capacity convention represents nominal and
  usable energy, so the usable fraction is not applied twice.

Do not infer efficiency from long-term charge/discharge counter ratios without
validating their measurement boundaries, resets, data quality and starting and
ending SOC. An inverter-system ratio may include conversion or auxiliary
losses.
