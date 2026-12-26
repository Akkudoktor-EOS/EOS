**Snow model of the local PV forecast with gaps in the weather data.** For hours without irradiance
data `PVForecastAkkudoktor` assumes the usual sunshine at that time of day. Before, it calculated
them as night, so that snow stayed on the modules for too long.
