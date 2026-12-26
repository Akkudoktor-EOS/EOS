**Configuration file edited while EOS runs.** The automatic save no longer replaces a file that was
changed since EOS last read or saved it. It logs a warning and keeps the file until it is loaded,
e.g. with `POST /v1/config/reset` or a restart, or replaced with `PUT /v1/config/file`
([#1909](https://github.com/Akkudoktor-EOS/EOS/issues/1909)).
