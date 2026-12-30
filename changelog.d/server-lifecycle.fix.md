**Restart in a container.** `POST /v1/admin/server/restart` ended the container instead of
restarting EOS. EOS now restarts in the same process if it is the main process. A stop of the
container during the restart cancels it.
