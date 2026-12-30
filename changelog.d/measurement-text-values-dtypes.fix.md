**Measurements with a `dtype`.** `PUT /v1/measurement/series` and `/dataframe` now store the numbers as
sent, also with a supported `dtype` such as `bool`. Before, `bool` stored every reading as `true`, and
`int64` could reject a whole series.
