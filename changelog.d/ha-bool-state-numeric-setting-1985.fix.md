**Settings from a switch in Home Assistant.** A state such as `on`, `off`, `open` or `idle` of an entity in
`adapter.homeassistant.config_entity_ids` is now only applied to a setting that is on or off. For any other
setting EOS reports an error in the log and keeps the old value. Before, a number became 1 or 0 and a date
1 January 1970. To set a number to 0 or 1, use an entity with a number as its state
([#1985](https://github.com/Akkudoktor-EOS/EOS/issues/1985)).
