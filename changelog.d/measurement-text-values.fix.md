**Measurements sent as text.** `PUT /v1/measurement/series`, `/dataframe` and `/data` now convert numbers
as text, e.g. `"10"`. They skip other text such as `"unavailable"` with a warning and store the other
values. Before, the text was stored and gave no load, or `/series` rejected all values. A request
with text and no usable value at all is answered with 400
([#1922](https://github.com/Akkudoktor-EOS/EOS/issues/1922)).
