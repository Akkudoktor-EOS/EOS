**Optional protection against DNS rebinding.** With `server.trusted_hosts`, EOS and EOSdash refuse
requests to host names that are not in the list. IP addresses, `localhost`, the name of the computer or
container and the hosts of the other server settings are always allowed. Without the setting, nothing
changes.
