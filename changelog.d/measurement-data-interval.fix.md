**Import with an interval that does not fit into an hour.** `PUT /v1/measurement/data` answers 400 with
the reason instead of 500, e.g. for `50 minutes`. An interval of 0 is answered the same way, also by
`PUT /v1/prediction/import/{provider_id}`
([#1932](https://github.com/Akkudoktor-EOS/EOS/issues/1932)).
