**One entry of a group set by its path.** `PUT /v1/config/optimization/penalties/ev_soc_miss` or a
Home Assistant entity in `config_entity_ids` now checks the value like a change of the whole group:
an invalid one is refused, and the former value stays. This also applies to the settings of the plan
page (`eosdash.plan`). There, an invalid color was accepted and then blocked every later change of
the configuration. A price without decimals or as text is accepted here, too, as in the group.
