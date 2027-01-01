## Grid load index: diagnosis of grid connections and load of the local transformer

<!-- pyml disable line-length -->
:::{table} gridload
:widths: 10 20 10 5 5 30
:align: left

| Name | Environment Variable | Type | Read-Only | Default | Description |
| ---- | -------------------- | ---- | --------- | ------- | ----------- |
| connections | `EOS_GRIDLOAD__CONNECTIONS` | `dict[str, akkudoktoreos.gridload.gridloadsettings.MeasuredConnectionSettings]` | `rw` | `required` | Measured grid connections by name: your own, and those of other houses behind the same transformer whose owners agree. |
| enabled | `EOS_GRIDLOAD__ENABLED` | `bool` | `rw` | `False` | Switch the grid load index on. |
| history_days | `EOS_GRIDLOAD__HISTORY_DAYS` | `int` | `rw` | `730` | Days the quarter-hour values are kept. At least one year is useful: a learned model only holds for the seasons it has seen. |
| interval_sec | `EOS_GRIDLOAD__INTERVAL_SEC` | `int` | `rw` | `900` | Time between two evaluations of the measurements [s]. |
| max_gap_seconds | `EOS_GRIDLOAD__MAX_GAP_SECONDS` | `int` | `rw` | `300` | Longest time a reading holds until the next one [s]. A source that only sends changes has to repeat its value within this time. A reading of the meter at the transformer always holds for 900 s. |
| planning | `EOS_GRIDLOAD__PLANNING` | `GridLoadPlanningSettings` | `rw` | `required` | Use of the expected load in the planning. |
| transformer | `EOS_GRIDLOAD__TRANSFORMER` | `LocalTransformerSettings` | `rw` | `required` | The local transformer and the houses behind it. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "gridload": {
           "enabled": false,
           "interval_sec": 900,
           "history_days": 730,
           "max_gap_seconds": 300,
           "connections": {
               "home": {
                   "voltage_keys": [
                       "grid_voltage_l1",
                       "grid_voltage_l2",
                       "grid_voltage_l3"
                   ],
                   "voltage_reference": "phase_neutral",
                   "import_power_keys": [
                       "grid_power"
                   ],
                   "export_power_keys": []
               }
           },
           "transformer": {
               "rated_power_kva": null,
               "households": 0,
               "pv_kwp": 0.0,
               "household_peak_kw": 30.0,
               "other_load_kw": 0.0,
               "impedance_voltage_pct": 4.0,
               "copper_loss_pct": 1.2,
               "supply_voltage_pct": null,
               "supply_tolerance_pct": 3.0,
               "load_power_keys": [],
               "feedback_power_keys": []
           },
           "planning": {
               "enabled": false,
               "load_threshold_pct": 80.0,
               "feedback_threshold_pct": 50.0,
               "import_surcharge_eur_per_kwh": 0.05,
               "export_surcharge_eur_per_kwh": 0.05
           }
       }
   }
```
<!-- pyml enable line-length -->

### What is known about the local transformer and the houses behind it

<!-- pyml disable line-length -->
:::{table} gridload::transformer
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| copper_loss_pct | `float` | `rw` | `1.2` | Short-circuit losses in percent of the rated power, at most 'impedance_voltage_pct'. Only used with 'supply_voltage_pct'. |
| feedback_power_keys | `list[str]` | `rw` | `required` | Measurement keys of the power from the houses back through the transformer [W], as positive values. Empty for a meter with one signed value. |
| household_peak_kw | `float` | `rw` | `30.0` | Highest load of one household alone [kW]. Many houses do not reach it at the same time; EOS takes that into account. The default covers houses with a heat pump or a wallbox. |
| households | `int` | `rw` | `0` | Number of households behind the transformer. |
| impedance_voltage_pct | `float` | `rw` | `4.0` | Short-circuit voltage u_k of the transformer [%], see its type plate. Only used with 'supply_voltage_pct'. |
| load_power_keys | `list[str]` | `rw` | `required` | Measurement keys of the power at the transformer towards the houses [W]; they are added up. EOS learns from it how the load depends on the time, the sun and the houses measured. The measurement may end after the learning. |
| other_load_kw | `float` | `rw` | `0.0` | Highest load of farms, shops and other consumers behind it [kW]. |
| pv_kwp | `float` | `rw` | `0.0` | PV power installed behind the transformer on the low voltage side [kWp], your own included. Public registers of generators list it. |
| rated_power_kva | `Optional[float]` | `rw` | `None` | Rated power of the local transformer [kVA]. It is written on the type plate and in the grid plan of the network operator. Without it there is no load index. |
| supply_tolerance_pct | `float` | `rw` | `3.0` | How far 'supply_voltage_pct' is exceeded or missed at most [%]. |
| supply_voltage_pct | `Optional[float]` | `rw` | `None` | Mean voltage in front of the transformer, referred to the low voltage side without load, in percent of 230 V. Set it only if you know it: it narrows the range, and a wrong value makes the range wrong. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "gridload": {
           "transformer": {
               "rated_power_kva": null,
               "households": 0,
               "pv_kwp": 0.0,
               "household_peak_kw": 30.0,
               "other_load_kw": 0.0,
               "impedance_voltage_pct": 4.0,
               "copper_loss_pct": 1.2,
               "supply_voltage_pct": null,
               "supply_tolerance_pct": 3.0,
               "load_power_keys": [],
               "feedback_power_keys": []
           }
       }
   }
```
<!-- pyml enable line-length -->

### How the planner takes the expected load of the transformer into account

<!-- pyml disable line-length -->
:::{table} gridload::planning
:widths: 10 10 5 5 30
:align: left

| Name | Type | Read-Only | Default | Description |
| ---- | ---- | --------- | ------- | ----------- |
| enabled | `bool` | `rw` | `False` | Let the planner avoid hours with a high expected load or feedback of the transformer. It needs a model learned from a measurement at the transformer, and the plan can become more expensive for you. |
| export_surcharge_eur_per_kwh | `float` | `rw` | `0.05` | Full surcharge on power fed into the grid [EUR/kWh]. Only the search for the plan uses it. It never turns a positive feed-in tariff negative, and it has no effect with a tariff of 0 or below. |
| feedback_threshold_pct | `float` | `rw` | `50.0` | Feedback from which on it counts as high [% of the rated power]: for the verdict on the page Grid load, and for a surcharge on feeding in in the planning. It rises up to the full surcharge at 100 %. |
| import_surcharge_eur_per_kwh | `float` | `rw` | `0.05` | Full surcharge on power drawn from the grid [EUR/kWh]. Only the search for the plan uses it, the reported costs stay those of your tariff. |
| load_threshold_pct | `float` | `rw` | `80.0` | Load from which on it counts as high [% of the rated power]: for the verdict on the page Grid load, and for a surcharge on drawing power in the planning. It rises up to the full surcharge at 100 %. |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "gridload": {
           "planning": {
               "enabled": false,
               "load_threshold_pct": 80.0,
               "feedback_threshold_pct": 50.0,
               "import_surcharge_eur_per_kwh": 0.05,
               "export_surcharge_eur_per_kwh": 0.05
           }
       }
   }
```
<!-- pyml enable line-length -->
