**Infinite measurements are not stored any more.** `PUT /v1/measurement/value` answers them with 400, and
`/series`, `/dataframe` and `/data` skip them like text, so the other values are stored. An infinite
value from Home Assistant is logged as an error. Before, `GET /v1/measurement/samples` answered 422 for
every range with such a value. Remove a value that an earlier version stored with
`DELETE /v1/measurement/range` ([#1980](https://github.com/Akkudoktor-EOS/EOS/issues/1980)).
