**Calibrated PV forecast for days with incomplete weather data.** If Open-Meteo has irradiance for
only a part of a day, the calibration of `PVForecastAkkudoktor` no longer applies the factor of the
whole day to the known hours. Before, they were too high or too low if the plant performs
differently in the morning and in the afternoon
([#1895](https://github.com/Akkudoktor-EOS/EOS/issues/1895)).
