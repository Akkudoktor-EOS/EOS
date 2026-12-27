The Home Assistant adapter writes `sensor.eos_date_time`, and `unknown` for a solution value that
does not exist in the current interval, for example a PV charge limit that no longer applies.
Before, both failed and Home Assistant kept the last value. A warning names an entity whose value no
solution contained since the start of EOS, for example because of a typing error.
The MQTT adapter sends `None` once for a value that the solution no longer contains. A value that
disappears while EOS restarts keeps its last state on the broker.
