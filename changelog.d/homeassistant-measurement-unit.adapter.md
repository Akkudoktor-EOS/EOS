**Home Assistant device measurements in the wrong unit are reported.** EOS now logs one warning if
a reading of `adapter.homeassistant.device_measurement_entity_ids` is not stored in the unit in which
EOS reads its measurement key, such as kW on a channel in W, or a key that ends in `-w` with a channel
in kW. The stored values do not change
([#1958](https://github.com/Akkudoktor-EOS/EOS/issues/1958)).
