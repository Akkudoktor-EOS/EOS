**Checks of planning settings.** EOS now rejects values that turned the plan around or let every
run fail without naming the setting: a price in `optimization.penalties` that is negative, not
finite or no number (a number as text is converted, an unknown name is logged once), a negative or
not finite `levelized_cost_of_storage_amt_kwh`, a not finite `min_charge_power_w`, and
a list of `charge_rates` that is nested or not finite. A configuration with such a value has to be
corrected. A `min_charge_power_w` above the power of the highest charge level leaves no level to
charge with and is logged.
