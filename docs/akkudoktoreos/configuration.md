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
runtime. Values that only come from command line arguments or environment variables, e.g. tokens
passed to a container, are not saved to it; for those keys the file keeps its own value. A
configuration migration does not add them either.

### Load Configuration File

Use endpoint `POST /v1/config/reset` to reset the configuration to the values in the
`EOS configuration file`.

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
