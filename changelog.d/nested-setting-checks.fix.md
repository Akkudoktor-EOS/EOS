**A single value is checked together with the settings above it.** This affects devices, thermal zones and
household measurements, set over `PUT /v1/config/{path}`, the Config page of EOSdash or
`adapter.homeassistant.config_entity_ids`. Before, e.g. `reserve_soc_time_windows/windows/0/value` accepted a
value above `max_soc_percentage`, and `profile_adjustment/max_charge_power_w` one below `min_charge_power_w`
(50 W by default). With such a value in its file, EOS starts with the default configuration. It is now refused
with 400 or an error in the log, and the old value stays. If you change several values that depend on each
other, they have to be valid after each step. To add an input of the household, set
`measurement/household` as a whole. A device or zone that is added by setting one of its values gets its key as
ID ([#1977](https://github.com/Akkudoktor-EOS/EOS/issues/1977)).
