**A single missed state of charge no longer means an empty battery.** The default of
`optimization.measurement_max_age_seconds` is now 900 (before: 300, less than the time between
two energy management runs), so the last reading still counts if one run cannot read the state of
charge. A longer gap is planned with 0 % and a warning as before. To restore the former limit, set
`optimization.measurement_max_age_seconds` to 300.
