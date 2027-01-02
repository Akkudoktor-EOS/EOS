`PVForecastPVLib` uses `pvforecast.planes[].userhorizon`. While the sun is below this horizon, the plane gets the
diffuse light only. Until now this provider ignored the setting with a warning. If you have set it, the forecast can
change, and the yield of a day is usually lower. Check the values, or remove them to get the former forecast.
