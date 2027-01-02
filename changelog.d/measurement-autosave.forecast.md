EOS skips periodic writes of an unchanged `measurement.json` file. This reduces disk writes
and keeps the API responsive when the measurement history is large.
