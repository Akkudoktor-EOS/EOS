**Address of changes.** EOS and EOSdash accept POST, PUT and DELETE requests of a browser only from
their own address, and otherwise answer with the status 403. Home Assistant Ingress, integrations and
scripts need no change. A reverse proxy has to pass on the requested host, for nginx with
`proxy_set_header Host $http_host;`. Otherwise set `server.eosdash_public_url` and
`server.eos_public_url`.
