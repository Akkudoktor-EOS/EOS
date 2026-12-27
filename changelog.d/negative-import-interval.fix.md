**Import with a negative interval.** `PUT /v1/measurement/data` and
`PUT /v1/prediction/import/{provider_id}` answer 400, and `import_json` or an import file is reported as an
error. The values were stored backwards in time and overwrote older ones
([#1938](https://github.com/Akkudoktor-EOS/EOS/issues/1938)).
