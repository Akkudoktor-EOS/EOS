**PV forecast without weather data.** `PVForecastPVLib` ends its forecast with the weather data
and warns. `PVForecastAkkudoktorLocal` keeps the former forecast where Open-Meteo has no
irradiance, and interpolates gaps of up to an hour. Before, both planned such times with 0 W or
with the last weather value.
