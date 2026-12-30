**The last item of a list setting can be set with the index -1.** `PUT /v1/config/{path}` accepted it, but
afterwards every `PUT /v1/config` could fail with 400 until the configuration was reset
([#1976](https://github.com/Akkudoktor-EOS/EOS/issues/1976)).
