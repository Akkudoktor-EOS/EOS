**Text in dataframes of the REST API.** `GET /v1/prediction/dataframe` no longer answers 500 for keys
with text, e.g. `weather_precip_type`. The answer, with the dtype `str`, can be imported again.
