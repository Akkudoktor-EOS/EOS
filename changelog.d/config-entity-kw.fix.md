**Unit of settings in kW and kWh from Home Assistant.** A setting in kW or kWh that comes from Home
Assistant (`adapter.homeassistant.config_entity_ids`), e.g. `peakpower`, is now converted from W, MW, Wh
or MWh, a PV power also from Wp or MWp. Before, 5500 W became 5500 kW. Another unit, e.g. VA, is reported
in the log. Check the unit of your entities: one that delivers 5.5 with the unit W now gives 0.0055 kW
([#1964](https://github.com/Akkudoktor-EOS/EOS/issues/1964)).
