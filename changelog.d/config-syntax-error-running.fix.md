**Syntax error in the configuration file.** If the file gets a JSON syntax error while EOS is
running, `PUT /v1/config` and `POST /v1/config/reset` now answer 400 and keep the running
configuration, like for an invalid value, instead of answering 200 with the default configuration.
Correcting the file and resetting loads it again
([#1872](https://github.com/Akkudoktor-EOS/EOS/issues/1872)).
