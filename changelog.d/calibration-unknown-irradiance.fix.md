**Calibration of the local PV forecast with gaps in the weather data.** Past intervals for which
Open-Meteo lacks an irradiance value no longer take part in the calibration and the snow feedback
of `PVForecastAkkudoktor`. Before, the calibrated forecast could become up to 1.5 times too high
([#1873](https://github.com/Akkudoktor-EOS/EOS/issues/1873)). The filter for
outage days also finds days of which only a few hours are known.
