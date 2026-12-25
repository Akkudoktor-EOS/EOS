The Home Assistant adapter writes `sensor.eos_date_time`, and `unknown` for a solution value that
does not exist in the current interval, for example a PV charge limit that no longer applies.
Before, both failed and Home Assistant kept the last value.
The MQTT adapter sends `None` for a value that the solution no longer contains.
