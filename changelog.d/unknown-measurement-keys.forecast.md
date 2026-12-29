**Warning about unknown measurement keys.** `PUT /v1/measurement/data` and `PUT /v1/measurement/dataframe`
dropped the values of a misspelled key without a message if another key was valid. The log now names each
unknown key once, together with the allowed keys
([#1939](https://github.com/Akkudoktor-EOS/EOS/issues/1939)).
