**Import with a negative interval or fractions of a second.** `PUT /v1/measurement/data` and
`PUT /v1/prediction/import/{provider_id}` answer 400, and `import_json` or an import file is reported as an
error. The values were stored at wrong times: backwards with a negative interval, and too early with
fractions, e.g. in steps of 22 instead of 22.5 seconds
([#1938](https://github.com/Akkudoktor-EOS/EOS/issues/1938)).
