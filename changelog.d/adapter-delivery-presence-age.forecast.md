**Presence sensors read once per run.** The defaults of `presence.sample_max_age_seconds` and
`thermal.presence_max_age_seconds` are now 600 (before: 90, less than the time between two energy
management runs). With readings of the Home Assistant adapter EOS recognized no absence and always
planned the full comfort. Now it plans less heating in a zone with a presence area while nobody is
there, also with the readings stored before the update. By default the room can cool down to
14 °C. If the sensor stops, its last reading counts for 10 minutes instead of 90 seconds. A value
in your configuration file stays as it is. To restore the former limit, set both to 90.
