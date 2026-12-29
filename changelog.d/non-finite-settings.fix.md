**Settings have to be finite numbers.** An infinite number or `NaN` is now refused when a setting is
changed or restored over the REST API, or changed from Home Assistant
(`adapter.homeassistant.config_entity_ids`) with an error in the log. The old value stays. Before, e.g.
`peakpower` accepted it: requests for the configuration then failed with 500, and the configuration file
lost the setting ([#1970](https://github.com/Akkudoktor-EOS/EOS/issues/1970)).
