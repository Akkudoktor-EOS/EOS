`GET /v1/measurement/samples` now returns the remaining readings after you clear a value
with `null` in `PUT /v1/measurement/series`. Previously, a range containing the cleared
reading returned HTTP 422. Explicitly recorded unavailable samples keep their quality.
