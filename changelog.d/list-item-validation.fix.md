**Items of list settings are checked.** An item of a list that is set by its path, over
`PUT /v1/config/{path}` or by `adapter.homeassistant.config_entity_ids`, is now checked together with
the whole list. An invalid one is refused, with 400 or an error in the log, and the old value stays.
Before, e.g. `load_profile_power_w/1` accepted -1000, and with this value in its file EOS starts with the
default configuration. Whole numbers like 300 are accepted now, before only 300.0. If you change several
items one after the other, the list has to be valid after each of them, also from Home Assistant
([#1959](https://github.com/Akkudoktor-EOS/EOS/issues/1959)).
