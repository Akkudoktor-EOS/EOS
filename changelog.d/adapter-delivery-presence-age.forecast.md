The guide of the Home Assistant adapter now shows how EOS lowers the heating while nobody is at
home, with a presence sensor read once per run: it needs higher values of
`presence.sample_max_age_seconds` and `thermal.presence_max_age_seconds`, and a sensor that stays on
for longer than the time between two runs. The defaults stay as they are.
