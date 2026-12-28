**Numbers in the text fields of the weather.** Compaction of the database no longer deletes weather
values if `weather_frost_chance` or `weather_precip_type` contains only numbers, e.g. from an import.
Resampled values of these two fields stay text, also in the answers of the REST API
([#1918](https://github.com/Akkudoktor-EOS/EOS/issues/1918)).
