**Tokens outside of the configuration file.** The Home Assistant add-on has a new option `env` for
tokens, passwords and other settings, also with `!secret`. In Docker and other installations, files in
`/run/secrets` (or `EOS_SECRETS_DIR`), e.g. Docker secrets, can provide them. EOS does not save
these values to `EOS.config.json`, and warns at the start if the file still holds one of them
([#1967](https://github.com/Akkudoktor-EOS/EOS/issues/1967)).
