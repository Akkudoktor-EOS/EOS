**A reading removed with `null` no longer blocks the energy of its interval.** After a `null` in
`PUT /v1/measurement/series`, EOS calculates the energy from the remaining readings, like after
`DELETE /v1/measurement/range`. Before, `GET /v1/measurement/energy` answered `invalid_sample` without an
energy. The value `nan` in
`PUT /v1/measurement/value` is treated like `null`. The battery capacity estimate skips such readings, too,
and no longer refuses the request. Samples that are explicitly sent as unavailable are still invalid
([#1979](https://github.com/Akkudoktor-EOS/EOS/issues/1979)).
