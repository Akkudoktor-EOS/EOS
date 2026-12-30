**Measurement series.** `GET /v1/measurement/series` interpolates correctly when several sensors
report at different times. `resample_method=interval_mean` no longer needs memory for every
second since the last reading.
