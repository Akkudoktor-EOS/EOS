**EOS in a directory with "dash" in its path.** EOS no longer takes its own `--host` and `--port`
for those of EOSdash, which kept EOSdash from starting. The options now set `server.host` and
`server.port` wherever EOS is installed.
