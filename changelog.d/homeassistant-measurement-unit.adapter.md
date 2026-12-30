**Home Assistant device measurements in the wrong unit are reported.** A reading of
`adapter.homeassistant.device_measurement_entity_ids` for a key without a `-w`, `-degc` or
`-soc-factor` suffix is stored unchanged. When the entity reports a unit whose scale differs from
the measurement channel's unit (such as kW on a channel in W), EOS now logs one warning instead of
silently storing the wrong value ([#1958](https://github.com/Akkudoktor-EOS/EOS/issues/1958)).
