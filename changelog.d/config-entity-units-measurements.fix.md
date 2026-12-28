**Unit of measurements from Home Assistant.** A reading of `device_measurement_entity_ids` is now
converted to the unit in `measurement.channels`. Before, the unit of the entity was ignored for most
keys: 1.2 kW on a channel in W counted as 1.2 W, and on a channel in kW with a key ending in `-w` as
1200 kW. Batteries and electric vehicles keep the unit in the name of the key. Sensors of heat sources
and thermal zones are converted, too, e.g. °F to °C. A unit that does not fit, also another spelling
like `Watt`, is reported and the reading is not stored. The heat plan and the prediction overview now
read a power channel in kW of a heat source as kW, before as W: send readings without a unit and over
the REST API in kW. Readings stored before are not changed:
if the unit of a key changes, delete its old readings with `DELETE /v1/measurement/range`. Otherwise
the heat plan and the forecasts that learn from the key can be wrong as long as they use old readings,
e.g. a week for the load, and a meter jumps once, e.g. from 12 to 12000. After deleting a room
temperature, there is no heat plan until `minimum_state_history_hours` are measured. The adaptive PV
forecast keeps its own copy, it needs up to `learning_days` in any case
([#1954](https://github.com/Akkudoktor-EOS/EOS/issues/1954)).
