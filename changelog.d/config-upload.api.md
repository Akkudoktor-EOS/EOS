**Back up and restore the configuration as a file.** EOSdash downloads the configuration to your
computer, with masked passwords to share it or as a full backup with readable passwords, and restores
it from an uploaded file. A restore replaces the whole configuration and keeps the one before as a
backup. The new endpoints are `GET /v1/config/export`, `GET` and `POST /v1/config/export/secrets` and
`PUT /v1/config/restore`. The full backup is off by default, because everyone who can reach EOS could
download it: `EOS_CONFIG_EXPORT_SECRETS=true` in the environment switches it on. You can encrypt it
with a password. "Import from file" is now called "Merge settings from file" and no longer offers
`measurement.json`.
