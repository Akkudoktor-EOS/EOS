**Faster answers with long time series.** Endpoints that return a time series, such as
`GET /v1/measurement/series` and `PUT /v1/measurement/value`, converted every timestamp several
times to read the values and to build the answer. These repeated conversions are gone. The answer
stays the same ([#1833](https://github.com/Akkudoktor-EOS/EOS/issues/1833)).
