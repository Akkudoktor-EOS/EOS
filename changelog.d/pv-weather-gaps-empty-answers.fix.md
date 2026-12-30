**Forecasts without values are errors.** PVNode, Solcast and Forecast.Solar report an answer
without values and request again with the next update. Before, the empty answer was kept in the
cache for up to its whole validity. A ClearOutside page that cannot be read no longer deletes
the stored weather forecast.
