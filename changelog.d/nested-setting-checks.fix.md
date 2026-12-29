**A single value in a group of a device is checked with the whole device.** This affects
`PUT /v1/config/{path}`, the Config page of EOSdash and `adapter.homeassistant.config_entity_ids`. Before,
e.g. `reserve_soc_time_windows/windows/0/value` accepted a value above `max_soc_percentage`, and
`profile_adjustment/max_charge_power_w` one below `min_charge_power_w` (50 W by default). With such a value in its file, EOS
starts with the default configuration. It is now refused with 400 or an error in the log, and the old value
stays. If you change several values that depend on each other, they have to be valid after each step.
