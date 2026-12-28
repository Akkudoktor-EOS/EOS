**Unit of settings from Home Assistant.** A setting in W or Wh that comes from Home Assistant
(`adapter.homeassistant.config_entity_ids`) is now converted from kW, MW, kWh or MWh. Before, 6 kW
became 6 W and 10 kWh became 10 Wh. Entities without a unit are stored unchanged. Check the unit of
your entities: one that delivers 6000 with the unit kW now gives 6000 kW, and a unit that does not
fit, e.g. VA, is reported and the configured value stays
([#1954](https://github.com/Akkudoktor-EOS/EOS/issues/1954)).
