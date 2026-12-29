The warnings `battery_soc_missing` and `vehicle_soc_missing` now name the cause: the age of the
latest measurement and the limit `optimization.measurement_max_age_seconds`, or a measured value
that is not a factor from 0 to 1, for example a percentage. Before, an outdated measurement was
reported as "No SoC record".
