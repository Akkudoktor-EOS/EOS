**Back up and restore the configuration as a file.** EOSdash downloads the configuration to your
computer, with masked passwords to share it or as a full backup with readable passwords, and restores
it from an uploaded file. A restore replaces the whole configuration and keeps the one before as a
backup. The new endpoints are
`GET /v1/config/export`, `GET /v1/config/export/secrets` and `PUT /v1/config/restore`. Everyone who
can reach EOS can download the full backup: `EOS_CONFIG_EXPORT_SECRETS=false` in the environment
switches it off. The Home Assistant add-on does not offer it, use a backup of Home Assistant there.
"Import from file" is now called "Merge settings from file" and no longer offers
`measurement.json`.
