% SPDX-License-Identifier: Apache-2.0
(configuration-page)=

# Configuration Guide

The configuration controls all aspects of EOS: optimization, prediction, measurement, and energy
management.

## Storing Configuration

EOS stores configuration data in a `nested structure`.

Some `configuration keys` are read-only and cannot be altered. These keys are either set up by other
means, such as environment variables, or determined from other information.

Several endpoints of the EOS REST server allow for the management and retrieval of configuration
data.

:::{admonition} Note
:class: note
Configuration changes inside EOS are updated in memory, meaning all changes will be lost upon
restarting the EOS REST server unless the configuration is saved to the `EOS configuration file`.
This can be done manually or is done automatically by default.
:::

### Save Configuration File

Configure EOS for `AUTOMATIC` (vs. `MANUAL`) configuration file update in case of configuration
changes.

Use endpoint `PUT /v1/config/file` to save the current configuration to the
`EOS configuration file`.

The `EOS configuration file` keeps its own content and receives the configuration changed at
runtime. Values that only come from command line arguments, environment variables or [secret
files](#secret-files), e.g. tokens passed to a container, are not saved to it; for those keys the
file keeps its own value. A configuration migration does not add them either.

### Load Configuration File

Use endpoint `POST /v1/config/reset` to reset the configuration to the values in the
`EOS configuration file`.

### Back Up and Restore

EOSdash downloads the configuration to your computer and restores it from there on the page
*Admin*, section *configuration*. The REST server has an endpoint for each step:

| EOSdash | Endpoint | Purpose |
|---|---|---|
| Share configuration | `GET /v1/config/export` | To ask for help: passwords, tokens and logins in URLs are masked |
| Full backup (off by default) | `GET /v1/config/export/secrets` | Readable passwords, to move to a new system |
| Full backup with a password (off by default) | `POST /v1/config/export/secrets` | The same, encrypted |
| Restore from upload | `PUT /v1/config/restore` | Replace the configuration by a file |

Both files have the content of the `EOS configuration file`. Values that only come from command line
arguments or environment variables are not included: a new system needs its own.

The shared configuration still contains your location, addresses, user names and entity IDs. Read it
before you publish it. Of a URL, the user, the password and the query are masked, and of
`ems.notify_url` everything. For a bug report about a failed optimization, use a diagnostic report of the
page *Admin* instead: it leaves them out.

A restore replaces the whole configuration. Settings the file does not hold get their default, and
devices it does not hold are removed. Values from environment variables stay. A file of an older EOS
version is migrated. If the file holds an invalid value, nothing changes. A masked password keeps
its current value. Without one, or if the file names another address for it (`host` or `base_url`),
EOSdash names it and you have to enter it again: a saved password is not sent to an unknown address.
A password from an environment variable stays in use, also with the address of the file: check `host`
and `base_url` before you restore the file of somebody else. A file without any
setting of EOS is refused. EOSdash names the settings that this version of EOS does not know, e.g. of
a newer one, but not those within a device: check the devices after such a restore. If the directory
of `general.data_folder_path` can not be created on this system, e.g. `/data` of the Home Assistant
add-on or a Windows path on Linux, the restore leaves the setting out and EOSdash names it. It does the
same with a `server.run_as_user` or the `import_file_path` of a provider that this system does not
have, and in the add-on with other ports than `8503` and `8504`: the add-on can not change them.

If EOS could not load the `EOS configuration file`, a restore replaces it at once and keeps a copy as
`EOS.config.unreadable.<time>`. Otherwise it saves the configuration only if
`general.config_save_mode` is `AUTOMATIC`. If you edited the file while EOS runs and EOS has not loaded
it yet, the restore replaces your edit, and the backup does not hold it.

Enter a password for the full backup to encrypt the file, e.g. to keep it in a cloud folder. EOS does
not keep the password: without it, you can not restore the backup. To restore it with the REST server,
add the password to the content of the file:

```bash
curl -X POST http://<host>:8503/v1/config/export/secrets \
  -H 'Content-Type: application/json' \
  -d '{"password": "<password>"}' -o backup.json

jq '.password = "<password>"' backup.json | \
  curl -X PUT http://<host>:8503/v1/config/restore \
  -H 'Content-Type: application/json' -d @-
```

The full backup is off unless the environment variable `EOS_CONFIG_EXPORT_SECRETS` is `true`. Without
it, the shared configuration works as a backup, too: on the same system the current passwords stay,
and on a new one you enter the ones that EOSdash names. The Home Assistant add-on can not set the
variable. Use a backup of Home Assistant there: it holds the `EOS configuration file` with your
passwords. You can still restore a full backup of another system in the add-on.

EOS keeps the configuration before the restore as a backup next to the `EOS configuration file`. To
undo the restore, revert to this backup. EOSdash names it after the restore, and the answer of the
REST server holds its ID as `backup_id`.

To add only some settings, use *Merge settings from file* or `PUT /v1/config`. They keep everything
the file does not hold.

:::{admonition} Warning
:class: warning
The REST server has no authentication. With `EOS_CONFIG_EXPORT_SECRETS=true`, everyone who can reach
EOS or EOSdash can download your passwords. An encrypted backup does not prevent that: who requests it
chooses its password. Without HTTPS, the passwords are also sent unencrypted over the network. Set the
variable only for the backup, or if nobody else can reach EOS.
:::

## Configuration Sources and Priorities

The configuration sources and their priorities are as follows:

1. `Command Line Arguments`: Provided at startup of the REST server
2. `Settings`: Provided during runtime by the REST interface
3. `Environment Variables`: Defined at startup of the REST server and during runtime
4. `EOS Configuration File`: Read at startup of the REST server and on request
5. `Default Values`

Runtime settings are kept until they are reset by `POST /v1/config/reset`. All other sources are
re-evaluated on every configuration change, which keeps environment variable changes effective for
all configuration keys that were not set during runtime.

Setting a whole group, e.g. `PUT /v1/config/devices/home_appliances`, replaces it. Members that the
new value does not contain, e.g. devices, stay removed until the reset, even if the configuration
file or an environment variable still defines them. Once the configuration is saved, they are no
longer in the file either. EOS refuses to remove a thermal zone, presence
zone or measurement channel that a heat source, thermal zone or presence forecast needs.

As a group is replaced as a whole, a client that sends a group it read earlier also removes what
others added since. `GET /v1/config/{path}` answers an `ETag` header for the value. Send it back as
`If-Match` with `PUT /v1/config/{path}`: if the value was changed since, EOS answers
`412 Precondition Failed` and changes nothing. Read the value again and repeat the change. A tag
changes with every change of the value, also of a masked secret, and is valid only while EOS
runs. For example:

1. A client reads `GET /v1/config/devices/batteries` with `ETag: "1a2b…"`.
2. Another client adds a battery.
3. The first client sends `PUT /v1/config/devices/batteries` with `If-Match: "1a2b…"` and gets 412;
   the battery added by the other client stays.

EOSdash adds and deletes devices and PV planes this way: it changes only the one entry in the
group as it is at that moment. A PV plane is deleted only if it is still the one shown at that
position. Its list, map and time window forms set the whole value only if it is still the one
shown; otherwise they change nothing and show the value as it is.

The tag of a value depends on its path, too: the same value at two paths has two tags.

The former `max_grid_import_power_w` of an inverter limits the whole grid connection. If the
inverter is replaced or removed, the limit stays as `devices.grid_connection.import_limit_w` until
another limit is set there. Clearing it does not lift the former limit.

### Runtime Config Updates

The EOS configuration can be updated at runtime.

Use the following endpoints to change the current runtime configuration:

- `PUT /v1/config`: Update the entire or parts of the configuration.

:::{admonition} Note
:class: note
EOS uses an update right away. By default (`general.config_save_mode` is `AUTOMATIC`) it also saves
the update to the `EOS configuration file` within `general.config_save_interval_sec` (60 seconds).
With `MANUAL`, the update is lost on a restart unless you save it. See
[Save Configuration File](#save-configuration-file) above.
:::

### Environment Variables

All `configuration keys` can be set by environment variables prefixed with `EOS_` and separated by
`__` for nested structures. Environment variables are case insensitive.

EOS recognizes the following special environment variables (case sensitive):

- `EOS_CONFIG_DIR`: The directory to search for an EOS configuration file.
- `EOS_DIR`: The directory used by EOS for data, which will also be searched for an EOS
             configuration file.
- `EOS_CONFIG_EXPORT_SECRETS`: `true` switches on the full backup with readable passwords, see
             [Back Up and Restore](#back-up-and-restore). It is off by default.
- `EOS_SECRETS_DIR`: The directory with [secret files](#secret-files), `/run/secrets` by default.

(secret-files)=

### Secret Files

Every `configuration key`, e.g. a token or a password, can also be provided by a file. The file is
in the directory `/run/secrets`, or in the one set by `EOS_SECRETS_DIR`, and has the name of the
environment variable, e.g. `EOS_ELECPRICE__TIBBER__ACCESS_TOKEN`. It holds only the value; spaces
and line breaks around it are removed. EOS ignores a secret with more than one line, and other
files in the directory.

This is where Docker provides secrets. With Docker Compose:

```yaml
services:
  eos:
    secrets:
      - EOS_ELECPRICE__TIBBER__ACCESS_TOKEN
secrets:
  EOS_ELECPRICE__TIBBER__ACCESS_TOKEN:
    file: ./secrets/tibber_token.txt
```

EOS reads the files once at the start of the REST server and treats the values like environment
variables: they have the same priority and are not saved to the `EOS configuration file`. A file
overrides the environment variable with the same name. Restart the container after changing a file.
The files may be readable by root only if EOS is started as root, as in the Docker image.

If the `EOS configuration file` still holds a value for a secret that is provided this way, EOS
logs a warning with the name of the setting at the start. To remove the value, enter `""` (two
quotes) for the setting in EOSdash, save the configuration and restart EOS. Copies and backups made
before still hold it: replace the token at its provider to be safe.

In the Home Assistant add-on, use the [add-on option `env`](#addon-secrets) instead.

(addon-secrets)=

### Secrets in the Home Assistant Add-on

Settings made in EOSdash are saved to `EOS.config.json` in plain text, also tokens, API keys and
passwords. To keep them out of this file, provide them with the option `env` in the `Configuration`
tab of the add-on:

```yaml
env:
  - name: EOS_ELECPRICE__TIBBER__ACCESS_TOKEN
    value: "!secret tibber_token"
  - name: EOS_ADAPTER__MQTT__PASSWORD
    value: "!secret mqtt_password"
```

- `name` is the [environment variable](#environment-variables) of the setting, in upper case. Every
  setting works, but use the option for secrets: Home Assistant treats each value as a password. It
  can report a simple one, e.g. `true`, as insecure and suggest to stop the add-on.
- `value` is the value in quotes, or a reference to an entry in the `secrets.yaml` of Home
  Assistant, e.g. `tibber_token: "your token"`. Spaces around it are removed.
- Restart the add-on after a change.

A value set in EOSdash has priority over the option until the next restart, and is saved to
`EOS.config.json`.

To move an existing token:

1. Add it to the option `env` and restart the add-on. The log then names the secrets that
   `EOS.config.json` still holds.
2. In EOSdash, enter `""` (two quotes) for the setting and save the configuration.
3. Restart the add-on. It now uses the token from the option.

A backup of the add-on contains its options. With `!secret`, it contains only the reference if the
Supervisor has version 2026.10.0 or later. A value entered directly, or an older Supervisor, puts
the token into the backup in plain text. A backup of Home Assistant itself contains `secrets.yaml`.

EOS keeps planning while Home Assistant backs up the add-on, but does not write to its database, so
that the copy of the database is not damaged. EOS keeps the changes in memory and the next automatic
save after the backup stores them. They are lost if the power fails or EOS crashes before that save.
The backup does not contain changes that were not saved before it.
EOS only skips new entries of the weather archive of the adaptive PV forecast, which it does not use
for the forecast.

If EOS restarts during the backup, it writes again and the database in the backup can be damaged. The
log of EOS then tells you to create a new backup.

If you back up the database of another installation while EOS runs, do the same: call
`POST /v1/admin/database/pause` before you copy the files and `POST /v1/admin/database/resume`
afterwards. If the second call answers `"resumed": false`, EOS wrote during the backup: repeat it.
Without the second call EOS writes again after one hour.

### EOS Configuration File

The EOS configuration file provides persistent storage for configuration data. It can be modified
directly or through the REST interface.

If you do not have a configuration file, it will be automatically created on the first startup of
the REST server in a system-dependent location.

To determine the location of the configuration file used by EOS, ask the REST server. The endpoint
`GET /v1/config` provides the `general.config_file_path` configuration key.

EOS searches for the configuration file in the following order:

1. The directory specified by the `EOS_CONFIG_DIR` environment variable
2. The directory specified by the `EOS_DIR` environment variable
3. A platform-specific default directory for EOS, which EOS creates if necessary
4. The current working directory

The first configuration file available in these directories is loaded. If no configuration file is
found, a default configuration file is created, and the default settings are written to it. The
location of the created configuration file follows the same order in which EOS searches for
configuration files, and it depends on whether the relevant environment variables are set. If
`EOS_CONFIG_DIR` is an absolute path to a directory that does not exist, EOS creates it.

A configuration file of an older EOS version is migrated to the current version. The old file is
kept as a backup next to it (`EOS.config.<timestamp>`). If the migration fails, the file is left
as it is.

If the configuration file cannot be loaded at the start, e.g. because of a JSON syntax error, an
invalid value or a failed migration, EOS logs an error and runs with the default configuration. It
then does not save the configuration automatically, so the defaults never replace the file. Fix the
file and reload it with `POST /v1/config/reset` or a restart of EOS.

After a syntax error, `PUT /v1/config/file` saves the current configuration anyway; it keeps a copy
of the file that could not be loaded as `EOS.config.unreadable.<timestamp>`. After an invalid value
or a failed migration, EOS neither plans nor saves until the file is corrected.

If the file can no longer be read or migrated while EOS is running with it, EOS keeps the running
configuration. `PUT /v1/config` and `POST /v1/config/reset` answer 400 until the file is corrected.
Restoring a backup with `PUT /v1/config/revert` still works; EOS then runs without the file, as if it
could not be loaded at the start.

If you edit the configuration file while EOS runs, EOS keeps your edit: it does not save the
configuration automatically until the file is loaded, and logs a warning if a setting is not saved
because of that. `POST /v1/config/reset` or a restart of EOS loads the file and drops the settings
that are not saved. `PUT /v1/config` loads the file, too, but keeps all settings changed through
the REST interface or EOSdash since the last start or reset: they replace your edit of the same
setting or group, e.g. of all batteries. To be sure that your edit is used, call `POST
/v1/config/reset` first. `PUT /v1/config/file` replaces the file by the current configuration, and
`PUT /v1/config/revert` uses the settings of the backup instead of your edit.

Use the following endpoints to interact with the configuration file:

- `PUT /v1/config/file`: Save the current configuration to the configuration file.
- `POST /v1/config/reset`: Reload the configuration file, all unsaved runtime configuration is
  reset. If the file holds an invalid value, the answer names it and nothing changes.

### Default Values

Some of the `configuration keys` have default values by definition. For most of the
`configuration keys` the default value is just `None`, which means no default value.

```{include} /_generated/config.md
:heading-offset: 1
:relative-docs: ..
:relative-images:
```
