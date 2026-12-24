**Heat pumps with sensors read once per run.** The default of
`thermal.measurement_max_age_seconds` is now 600 (before: 180). With readings of the Home
Assistant adapter the room history never reached the required coverage, and the heat pump was
left out of every plan. The error now names the setting.
