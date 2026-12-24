**One entry of a group set by its path.** `PUT /v1/config/optimization/penalties/ev_soc_miss` or a
Home Assistant entity in `config_entity_ids` now checks the value like a change of the whole group:
an invalid one is refused, and the former value stays. This also applies to the settings of the plan
page (`eosdash.plan`). There, an invalid color was accepted and then blocked every later change of
the configuration. What the whole group accepts is accepted here, too: a price without decimals, a
number as text, and a device as an object at `devices/batteries/<device_id>`.
