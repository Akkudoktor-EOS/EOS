# Akkudoktor-EOS

**Version**: `v0.5.2.dev2701012363623541`

<!-- pyml disable line-length -->
**Description**: This project provides a comprehensive solution for simulating and optimizing an energy system based on renewable energy sources. With a focus on photovoltaic (PV) systems, battery storage (batteries), load management (consumer requirements), heat pumps, electric vehicles, and consideration of electricity price data, this system enables forecasting and optimization of energy flow and costs over a specified period.

## Currency Information

All monetary values in this API are expressed in the locally configured currency of the EOS installation. The system is designed to work with any currency (e.g., EUR, SEK, CHF, USD, GBP, etc.). Each installation uses a single, consistent currency throughout all endpoints and responses.

Values are given in whole currency units, not in hundredth subunits: a value of `0.0003` in an installation configured for Euro means 0.0003 EUR/Wh (i.e. 0.30 EUR/kWh), never cents. The same applies to all totals (e.g. `total_costs` of `1.5` = 1.50 EUR).

Field names containing cost, price, revenue, tariff, or similar monetary terms (e.g., `total_costs`, `electricity_price_per_wh`, `revenue_per_hour`) represent amounts in the configured currency, without explicit currency designation in the field name to maintain currency-neutrality.

## Deprecated Field Names

The compatibility optimization API accepts both English and historically German fields. For backward compatibility the old German field names (e.g. `gesamtlast`, `pv_prognose_wh`, `Gesamtbilanz_Euro`) are still accepted on input and are emitted in responses alongside the English names, marked as deprecated in the schema. They will be removed in a future release — new clients should use the English field names only.

<!-- pyml enable line-length -->

**Base URL**: `No base URL provided.`

**Endpoints**:

## POST /gesamtlast

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_gesamtlast_gesamtlast_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_gesamtlast_gesamtlast_post)
<!-- pyml enable line-length -->

Fastapi Gesamtlast

<!-- pyml disable line-length -->
```python
"""
Deprecated: Total Load Prediction with adjustment.

Endpoint to handle total load prediction adjusted by latest measured data.

Total load prediction starts at 00.00.00 today and is provided for 48 hours
in 1-hour intervals. If no prediction values are available the missing ones
at the start of the series are filled with the first available prediction value.

The forecast is calculated from the request alone. It does not change the configuration or
the load forecast EOS plans with. `hours` is accepted, but not used.

Note:
    Use '/v1/prediction/list?key=loadforecast_power_w' instead.
    Load energy meter readings to be added to EOS measurement by:
    '/v1/measurement/value' or
    '/v1/measurement/series' or
    '/v1/measurement/dataframe' or
    '/v1/measurement/data'
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/GesamtlastRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /gesamtlast_simple

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_gesamtlast_simple_gesamtlast_simple_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_gesamtlast_simple_gesamtlast_simple_get)
<!-- pyml enable line-length -->

Fastapi Gesamtlast Simple

<!-- pyml disable line-length -->
```python
"""
Deprecated: Total Load Prediction.

Endpoint to handle total load prediction.

Total load prediction starts at 00.00.00 today and is provided for 48 hours
in 1-hour intervals. If no prediction values are available the missing ones
at the start of the series are filled with the first available prediction value.

Args:
    year_energy (float): Yearly energy consumption in Wh.

Note:
    Set LoadAkkudoktor as provider, then update data with
    '/v1/prediction/update'
    and then request data with
    '/v1/prediction/list?key=loadforecast_power_w' instead.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `year_energy` (query, required): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /optimize

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_optimize_optimize_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_optimize_optimize_post)
<!-- pyml enable line-length -->

Fastapi Optimize

<!-- pyml disable line-length -->
```python
"""
Plan with hourly forecasts and devices for this request only.

For new integrations use /v1/energy-management/run with devices in the configuration.
The historical genome, number of generations and display temperatures have no effect.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `start_hour` (query, optional): Defaults to the current local hour.

- `ngen` (query, optional): Accepted for compatibility.

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/HourlyOptimizationRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /pvforecast

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_pvforecast_pvforecast_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_pvforecast_pvforecast_get)
<!-- pyml enable line-length -->

Fastapi Pvforecast

<!-- pyml disable line-length -->
```python
"""
Deprecated: PV Forecast Prediction.

Endpoint to handle PV forecast prediction.

PVForecast starts at 00.00.00 today and is provided for 48 hours
in 1-hour intervals. If no forecast values are available the missing ones
at the start of the series are filled with the first available forecast value.

The status is 503 if EOS has no PV forecast for today and tomorrow.

Note:
    Set PVForecastAkkudoktor as provider, then update data with
    '/v1/prediction/update'
    and then request data with
    '/v1/prediction/list?key=pvforecast_ac_power' and
    '/v1/prediction/list?key=pvforecastakkudoktor_temp_air' instead.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /strompreis

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_strompreis_strompreis_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_strompreis_strompreis_get)
<!-- pyml enable line-length -->

Fastapi Strompreis

<!-- pyml disable line-length -->
```python
"""
Deprecated: Electricity Market Price Prediction per Wh [amount/Wh].

Electricity prices start at 00.00.00 today and are provided for 48 hours
in 1-hour intervals. If no prices are available the missing ones at the
start of the series are filled with the first available price.

The status is 503 if EOS has no electricity price for today and tomorrow.

Note:
    Electricity price charges are added.

Note:
    Set ElecPriceAkkudoktor as provider, then update data with
    '/v1/prediction/update'
    and then request data with
    '/v1/prediction/list?key=elecprice_marketprice_wh' or
    '/v1/prediction/list?key=elecprice_marketprice_kwh' instead.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/admin/cache

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_cache_get_v1_admin_cache_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_cache_get_v1_admin_cache_get)
<!-- pyml enable line-length -->

Fastapi Admin Cache Get

<!-- pyml disable line-length -->
```python
"""
Current cache management data.

Returns:
    data (dict): The management data.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/cache/clear

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_cache_clear_post_v1_admin_cache_clear_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_cache_clear_post_v1_admin_cache_clear_post)
<!-- pyml enable line-length -->

Fastapi Admin Cache Clear Post

<!-- pyml disable line-length -->
```python
"""
Clear the cache.

Deletes all cache files.

Returns:
    data (dict): The management data after cleanup.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/cache/clear-expired

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_cache_clear_expired_post_v1_admin_cache_clear-expired_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_cache_clear_expired_post_v1_admin_cache_clear-expired_post)
<!-- pyml enable line-length -->

Fastapi Admin Cache Clear Expired Post

<!-- pyml disable line-length -->
```python
"""
Clear the cache from expired data.

Deletes expired cache files.

Returns:
    data (dict): The management data after cleanup.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/cache/load

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_cache_load_post_v1_admin_cache_load_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_cache_load_post_v1_admin_cache_load_post)
<!-- pyml enable line-length -->

Fastapi Admin Cache Load Post

<!-- pyml disable line-length -->
```python
"""
Load cache management data.

Returns:
    data (dict): The management data that was loaded.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/cache/save

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_cache_save_post_v1_admin_cache_save_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_cache_save_post_v1_admin_cache_save_post)
<!-- pyml enable line-length -->

Fastapi Admin Cache Save Post

<!-- pyml disable line-length -->
```python
"""
Save the current cache management data.

Returns:
    data (dict): The management data that was saved.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/database/pause

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_database_pause_post_v1_admin_database_pause_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_database_pause_post_v1_admin_database_pause_post)
<!-- pyml enable line-length -->

Fastapi Admin Database Pause Post

<!-- pyml disable line-length -->
```python
"""
Pause the writes to the database, so that its files can be copied for a backup.

EOS goes on planning and answering. It keeps changes in memory and saves them after the end of
the pause: `POST /v1/admin/database/resume`, or by itself after one hour.

Returns:
    data (dict): `paused` is true. All running writes have ended.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/database/resume

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_database_resume_post_v1_admin_database_resume_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_database_resume_post_v1_admin_database_resume_post)
<!-- pyml enable line-length -->

Fastapi Admin Database Resume Post

<!-- pyml disable line-length -->
```python
"""
End the pause of the writes to the database.

Returns:
    data (dict): `paused` is false. `resumed` is false if there was no pause, e.g. because it
        ended after one hour. A backup that ran at that time can contain a damaged database.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/database/save

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_database_save_post_v1_admin_database_save_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_database_save_post_v1_admin_database_save_post)
<!-- pyml enable line-length -->

Fastapi Admin Database Save Post

<!-- pyml disable line-length -->
```python
"""
Save in memory data to database.

Returns:
    data (dict): The database stats after saving the records.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/admin/database/stats

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_database_stats_get_v1_admin_database_stats_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_database_stats_get_v1_admin_database_stats_get)
<!-- pyml enable line-length -->

Fastapi Admin Database Stats Get

<!-- pyml disable line-length -->
```python
"""
Get statistics from database.

Returns:
    data (dict): The database statistics
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/database/vacuum

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_database_vacuum_post_v1_admin_database_vacuum_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_database_vacuum_post_v1_admin_database_vacuum_post)
<!-- pyml enable line-length -->

Fastapi Admin Database Vacuum Post

<!-- pyml disable line-length -->
```python
"""
Remove old records from database.

Returns:
    data (dict): The database stats after removal of old records.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/server/restart

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_server_restart_post_v1_admin_server_restart_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_server_restart_post_v1_admin_server_restart_post)
<!-- pyml enable line-length -->

Fastapi Admin Server Restart Post

<!-- pyml disable line-length -->
```python
"""
Restart the server.

Restart EOS properly by starting a new instance before exiting the old one. As the main process
of a container (PID 1) EOS restarts in the same process instead, so the container goes on.

A container with an init process (`docker run --init`, `init: true` in Compose) ends at a
restart: there EOS is not the main process. It needs a restart policy to start again.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/admin/server/shutdown

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_admin_server_shutdown_post_v1_admin_server_shutdown_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_admin_server_shutdown_post_v1_admin_server_shutdown_post)
<!-- pyml enable line-length -->

Fastapi Admin Server Shutdown Post

<!-- pyml disable line-length -->
```python
"""
Shutdown the server.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/config

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_get_v1_config_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_get_v1_config_get)
<!-- pyml enable line-length -->

Fastapi Config Get

<!-- pyml disable line-length -->
```python
"""
Get the current configuration with credentials masked as ``***``.

Returns:
    configuration (ConfigEOS): The current configuration.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## PUT /v1/config

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_put_v1_config_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_put_v1_config_put)
<!-- pyml enable line-length -->

Fastapi Config Put

<!-- pyml disable line-length -->
```python
"""
Update the current config with the provided settings.

Note that for any setting value that is None or unset, the configuration will fall back to
values from other sources such as environment variables, the EOS configuration file, or default
values. Writing back a masked credential preserves its current value and source.

Args:
    settings (SettingsEOS): The settings to write into the current settings.

Returns:
    configuration (ConfigEOS): The current configuration after the write.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/SettingsEOS-Input"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/config/backup

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_backup_get_v1_config_backup_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_backup_get_v1_config_backup_get)
<!-- pyml enable line-length -->

Fastapi Config Backup Get

<!-- pyml disable line-length -->
```python
"""
Get the EOS configuration backup identifiers and backup metadata.

Returns:
    dict[str, dict[str, Any]]: Mapping of backup identifiers to metadata.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/config/export

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_export_get_v1_config_export_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_export_get_v1_config_export_get)
<!-- pyml enable line-length -->

Fastapi Config Export Get

<!-- pyml disable line-length -->
```python
"""
Download the current configuration with passwords and tokens masked as ``***``.

``ems.notify_url`` is masked, too. The file still names the location, addresses, user names and
entity IDs: read it before publishing it. It has the content of the EOS configuration file,
without default values and without values that only come from the environment or the command
line.

Returns:
    configuration (SettingsEOS): The configuration, for ``PUT /v1/config/restore``.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/config/export/secrets

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_export_secrets_get_v1_config_export_secrets_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_export_secrets_get_v1_config_export_secrets_get)
<!-- pyml enable line-length -->

Fastapi Config Export Secrets Get

<!-- pyml disable line-length -->
```python
"""
Download a full backup of the current configuration, with readable passwords and tokens.

Like ``GET /v1/config/export``, but the secrets are not masked. The answer is 403
unless the environment variable ``EOS_CONFIG_EXPORT_SECRETS`` is ``true``.

Returns:
    configuration (SettingsEOS): The configuration, for ``PUT /v1/config/restore``.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/config/export/secrets

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_export_secrets_post_v1_config_export_secrets_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_export_secrets_post_v1_config_export_secrets_post)
<!-- pyml enable line-length -->

Fastapi Config Export Secrets Post

<!-- pyml disable line-length -->
```python
"""
Download a full backup of the current configuration, encrypted with a password.

Like ``GET /v1/config/export/secrets``, but the content is encrypted. This protects the file, not
the endpoint: who requests the backup chooses the password. The answer is therefore 403 under the
same condition.

Returns:
    backup: The encrypted configuration, for ``PUT /v1/config/restore``.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/ConfigEncryptRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/config/file

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_file_put_v1_config_file_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_file_put_v1_config_file_put)
<!-- pyml enable line-length -->

Fastapi Config File Put

<!-- pyml disable line-length -->
```python
"""
Save the current configuration to the EOS configuration file.

Returns:
    configuration (ConfigEOS): The current configuration that was saved.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/config/readiness

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_readiness_get_v1_config_readiness_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_readiness_get_v1_config_readiness_get)
<!-- pyml enable line-length -->

Fastapi Config Readiness Get

<!-- pyml disable line-length -->
```python
"""
Report what EOS still needs before it can predict and optimize.

The setup wizard of EOSdash shows the same result. Each area (location, horizon, pv,
weather, prices, load, devices, measurements, homeassistant) lists what is still to do,
one sentence each; an empty list means the area is done.

Returns:
    readiness (ConfigReadiness): What is still to do, by area.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/config/reset

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_reset_post_v1_config_reset_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_reset_post_v1_config_reset_post)
<!-- pyml enable line-length -->

Fastapi Config Reset Post

<!-- pyml disable line-length -->
```python
"""
Reset the configuration to the EOS configuration file.

If the file holds an invalid value, the answer is 400 and the configuration stays as it is.

Returns:
    configuration (ConfigEOS): The current configuration after update.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## PUT /v1/config/restore

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_restore_put_v1_config_restore_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_restore_put_v1_config_restore_put)
<!-- pyml enable line-length -->

Fastapi Config Restore Put

<!-- pyml disable line-length -->
```python
"""
Replace the configuration by the one of an exported file.

Settings the file does not hold get their default, and devices it does not hold are removed.
Values that only come from the environment stay. A file of an older EOS version is migrated. A
masked password or token keeps its current value. The configuration before is kept as a backup
for ``PUT /v1/config/revert``. A configuration file that could not be loaded is replaced at once,
and a copy of it is kept.

For an encrypted backup, add its password to the content of the file as the field ``password``.

The answer is 400 if the password is missing or wrong, or if the file holds no setting of EOS or
an invalid value. The configuration then stays as it is.

Returns:
    result (ConfigRestoreResult): The values that have to be entered again, and the backup.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "additionalProperties": true,
  "type": "object",
  "title": "Data",
  "description": "Content of an exported configuration or its file."
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/config/revert

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_revert_put_v1_config_revert_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_revert_put_v1_config_revert_put)
<!-- pyml enable line-length -->

Fastapi Config Revert Put

<!-- pyml disable line-length -->
```python
"""
Revert the configuration to a EOS configuration backup.

The answer is 404 for an unknown backup, and 400 if the backup holds an invalid value.

Returns:
    configuration (ConfigEOS): The current configuration after revert.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `backup_id` (query, required): EOS configuration backup ID.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/config/{path}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_get_key_v1_config__path__get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_get_key_v1_config__path__get)
<!-- pyml enable line-length -->

Fastapi Config Get Key

<!-- pyml disable line-length -->
```python
"""
Get the value of a nested key or index with credentials masked as ``***``.

Args:
    path (str): The nested path to the key (e.g., "general/latitude" or "optimize/nested_list/0").

Returns:
    value (Any): The value of the selected nested key. Its ``ETag`` header is the precondition
        for changing it only if nobody else did meanwhile, see ``PUT /v1/config/{path}``.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `path` (path, required): The nested path to the configuration key (e.g., general/latitude).

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/config/{path}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_config_put_key_v1_config__path__put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_config_put_key_v1_config__path__put)
<!-- pyml enable line-length -->

Fastapi Config Put Key

<!-- pyml disable line-length -->
```python
"""
Update a nested key or index in the config model.

Args:
    path (str): The nested path to the key (e.g., "general/latitude" or "optimize/nested_list/0").
    value (Any): The new value to assign to the key or index at path.
    if_match (Optional[str]): Entity tag of the value as read, see ``GET /v1/config/{path}``.

Returns:
    configuration (ConfigEOS): The current configuration after the update.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `path` (path, required): The nested path to the configuration key (e.g., general/latitude).

- `if-match` (header, optional): ETag of GET /v1/config/{path}: 412 if the value changed since.

**Request Body**:

- `application/json`: {
  "anyOf": [
    {},
    {
      "type": "null"
    }
  ],
  "description": "The value to assign to the specified configuration path (can be None).",
  "title": "Value"
}

**Responses**:

- **200**: Successful Response

- **412**: The value was changed since it was read: nothing was changed.

- **422**: Validation Error

---

## GET /v1/energy-management/optimization/solution

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_optimization_solution_get_v1_energy-management_optimization_solution_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_optimization_solution_get_v1_energy-management_optimization_solution_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Optimization Solution Get

<!-- pyml disable line-length -->
```python
"""
Get the latest solution of the optimization.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/optimization/solution/GENETIC

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_optimization_solution_genetic_get_v1_energy-management_optimization_solution_genetic_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_optimization_solution_genetic_get_v1_energy-management_optimization_solution_genetic_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Optimization Solution Genetic Get

<!-- pyml disable line-length -->
```python
"""
Read the published plan using GENETIC's slot-based wire format.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/optimization/solution/GENETIC/pdf

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_optimization_solution_genetic_pdf_get_v1_energy-management_optimization_solution_genetic_pdf_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_optimization_solution_genetic_pdf_get_v1_energy-management_optimization_solution_genetic_pdf_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Optimization Solution Genetic Pdf Get

<!-- pyml disable line-length -->
```python
"""
Get the latest configuration-based OHMRAKEL42 report at the historical PDF URL.

Fetch the plan at GET /v1/energy-management/plan and the result series at
GET /v1/energy-management/optimization/solution when migrating.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/optimization/solution/GENETIC0

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_optimization_solution_genetic0_get_v1_energy-management_optimization_solution_genetic0_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_optimization_solution_genetic0_get_v1_energy-management_optimization_solution_genetic0_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Optimization Solution Genetic0 Get

<!-- pyml disable line-length -->
```python
"""
Read the latest successful run using GENETIC0's hourly wire format.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/optimization/solution/OHMRAKEL42

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_optimization_solution_algorithm_get_v1_energy-management_optimization_solution_ohmrakel42_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_optimization_solution_algorithm_get_v1_energy-management_optimization_solution_ohmrakel42_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Optimization Solution Algorithm Get

<!-- pyml disable line-length -->
```python
"""
Get the latest native OHMRAKEL42 solution.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/plan

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_plan_get_v1_energy-management_plan_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_plan_get_v1_energy-management_plan_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Plan Get

<!-- pyml disable line-length -->
```python
"""
Get the latest energy management plan.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/reports

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_reports_get_v1_energy-management_reports_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_reports_get_v1_energy-management_reports_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Reports Get

<!-- pyml disable line-length -->
```python
"""
List retained EMS failure reports by UTC timestamp, newest first.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/energy-management/reports/{report_id}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_report_get_v1_energy-management_reports__report_id__get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_report_get_v1_energy-management_reports__report_id__get)
<!-- pyml enable line-length -->

Fastapi Energy Management Report Get

<!-- pyml disable line-length -->
```python
"""
Review a local EMS failure report or download it for manual sharing.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `report_id` (path, required): No description provided.

- `download` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/energy-management/run

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_run_post_v1_energy-management_run_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_run_post_v1_energy-management_run_post)
<!-- pyml enable line-length -->

Fastapi Energy Management Run Post

<!-- pyml disable line-length -->
```python
"""
Run the energy management with the stored configuration and return the plan.

The body may carry runtime values (state of charge, forecast series, vehicle plug-in
times, blocks of heat sources, reported absences) and changed_devices. Those devices
are planned first, starting from the last plan. Everything else comes from the
configuration. Query parameters are rejected.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/EnergyManagementRunRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/energy-management/thermal-plan

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_energy_management_thermal_plan_get_v1_energy-management_thermal-plan_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_energy_management_thermal_plan_get_v1_energy-management_thermal-plan_get)
<!-- pyml enable line-length -->

Fastapi Energy Management Thermal Plan Get

<!-- pyml disable line-length -->
```python
"""
Get the latest thermal plans, one per heat source with a zone.

Each plan holds the room temperature target and limits per slot. The planned heat and
electric power are forecast columns of the optimization solution
(`<source id>_planned_heat_w`, `<source id>_planned_electric_w`), not set points.
The list is empty when the latest run planned no heat source.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/gridload/forecast

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_gridload_forecast_v1_gridload_forecast_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_gridload_forecast_v1_gridload_forecast_get)
<!-- pyml enable line-length -->

Get Gridload Forecast

<!-- pyml disable line-length -->
```python
"""
Expected transformer load per quarter hour of the next two days, or of the planning horizon.

The list is empty without a reliable model learned from a measurement at the transformer.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/gridload/history

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_gridload_history_v1_gridload_history_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_gridload_history_v1_gridload_history_get)
<!-- pyml enable line-length -->

Get Gridload History

<!-- pyml disable line-length -->
```python
"""
Range of the transformer load per quarter hour of the last hours.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `hours` (query, optional): Hours back from the last evaluation.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/gridload/rebuild

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/post_gridload_rebuild_v1_gridload_rebuild_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/post_gridload_rebuild_v1_gridload_rebuild_post)
<!-- pyml enable line-length -->

Post Gridload Rebuild

<!-- pyml disable line-length -->
```python
"""
Evaluate all stored measurements again, for example after a later import of readings.

The work starts after the answer. With more than two weeks of measurements the next periodic
runs go on with it.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **202**: Successful Response

---

## GET /v1/gridload/status

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_gridload_status_v1_gridload_status_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_gridload_status_v1_gridload_status_get)
<!-- pyml enable line-length -->

Get Gridload Status

<!-- pyml disable line-length -->
```python
"""
Diagnosis of each grid connection and the present load of the transformer as a range.

Loads are in percent of the rated power, positive towards the houses and negative for
feedback. ``basis`` tells whether the range was ``learned`` from a measurement at the
transformer or is ``assumed`` from your settings. Only a learned range gives an
``assessment``.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/health

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_health_get_v1_health_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_health_get_v1_health_get)
<!-- pyml enable line-length -->

Fastapi Health Get

<!-- pyml disable line-length -->
```python
"""
Health check endpoint to verify that the EOS server is alive.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/homeassistant/location

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/preview_the_home_assistant_location_v1_homeassistant_location_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/preview_the_home_assistant_location_v1_homeassistant_location_get)
<!-- pyml enable line-length -->

Preview the Home Assistant location

<!-- pyml disable line-length -->
```python
"""
Preview the home coordinates from Home Assistant without changing EOS.

Uses the configured Home Assistant access or the add-on Supervisor, even when
the measurement adapter is inactive. Only the two coordinates are returned.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

- **502**: Home Assistant did not provide valid coordinates

- **503**: Home Assistant access is not configured

---

## GET /v1/logging/log

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_logging_get_log_v1_logging_log_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_logging_get_log_v1_logging_log_get)
<!-- pyml enable line-length -->

Fastapi Logging Get Log

<!-- pyml disable line-length -->
```python
"""
Get structured log entries from the EOS log file.

Filters and returns log entries based on the specified query parameters. The log
file is expected to contain newline-delimited JSON entries.

Args:
    limit (int): Maximum number of entries to return.
    level (Optional[str]): Filter logs by severity level (e.g., DEBUG, INFO).
    contains (Optional[str]): Return only logs that include this string in the message.
    from_time (Optional[str]): ISO 8601 timestamp to filter logs not older than this.
        Without a UTC offset, the time is in the location's time zone (UTC without location).
    to_time (Optional[str]): ISO 8601 timestamp to filter logs not newer than this.
        Without a UTC offset, the time is in the location's time zone (UTC without location).
    tail (bool): If True, fetch the most recent matching entries (like `tail`).

Returns:
    JSONResponse: A JSON list of log entries.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `limit` (query, optional): Maximum number of log entries to return.

- `level` (query, optional): Filter by log level (e.g., INFO, ERROR).

- `contains` (query, optional): Filter logs containing this substring.

- `from_time` (query, optional): Start time (ISO 8601). Without UTC offset: location's time zone.

- `to_time` (query, optional): End time (ISO 8601). Without UTC offset: location's time zone.

- `tail` (query, optional): If True, returns the most recent matching entries (tail mode).

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/measurement/battery-capacity/{battery_id}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/post_battery_capacity_v1_measurement_battery-capacity__battery_id__post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/post_battery_capacity_v1_measurement_battery-capacity__battery_id__post)
<!-- pyml enable line-length -->

Post Battery Capacity

<!-- pyml disable line-length -->
```python
"""
Estimate capacity from independent SoC anchors and configured DC power.

store_estimate writes the separate capacity_estimate config field in memory.
Persistence follows the regular EOS configuration save mechanism.
The active capacity_wh and raw measurements are never changed here.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `battery_id` (path, required): No description provided.

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/BatteryCapacityRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/measurement/data

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_data_put_v1_measurement_data_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_data_put_v1_measurement_data_put)
<!-- pyml enable line-length -->

Fastapi Measurement Data Put

<!-- pyml disable line-length -->
```python
"""
Merge the measurement data given as datetime data into EOS measurements.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/PydanticDateTimeData"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/measurement/dataframe

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_dataframe_put_v1_measurement_dataframe_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_dataframe_put_v1_measurement_dataframe_put)
<!-- pyml enable line-length -->

Fastapi Measurement Dataframe Put

<!-- pyml disable line-length -->
```python
"""
Merge the measurement data given as dataframe into EOS measurements.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/PydanticDateTimeDataFrame"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/measurement/energy

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_energy_v1_measurement_energy_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_energy_v1_measurement_energy_get)
<!-- pyml enable line-length -->

Get Energy

<!-- pyml disable line-length -->
```python
"""
Energy in Wh, with temporal coverage and quality; no missing-to-zero filling.

Overlapping interval energy readings are left out; the intervals they touch carry
the flag `overlapping_samples`.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): No description provided.

- `start` (query, required): No description provided.

- `end` (query, required): No description provided.

- `interval_seconds` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/measurement/household

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_household_v1_measurement_household_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_household_v1_measurement_household_get)
<!-- pyml enable line-length -->

Get Household

<!-- pyml disable line-length -->
```python
"""
Site, household without EV, and base without separately measured devices.

Overlapping interval energy readings are left out; the intervals they touch carry
the flag `overlapping_samples`.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `start` (query, required): No description provided.

- `end` (query, required): No description provided.

- `interval_seconds` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/measurement/keys

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_keys_get_v1_measurement_keys_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_keys_get_v1_measurement_keys_get)
<!-- pyml enable line-length -->

Fastapi Measurement Keys Get

<!-- pyml disable line-length -->
```python
"""
Get a list of available measurement keys.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## DELETE /v1/measurement/range

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_range_delete_v1_measurement_range_delete), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_range_delete_v1_measurement_range_delete)
<!-- pyml enable line-length -->

Fastapi Measurement Range Delete

<!-- pyml disable line-length -->
```python
"""
Delete measurement values for a key within a datetime range.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Measurement key.

- `start_datetime` (query, optional): Start datetime.

- `end_datetime` (query, optional): End datetime.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/measurement/samples

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_samples_v1_measurement_samples_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_samples_v1_measurement_samples_get)
<!-- pyml enable line-length -->

Get Samples

<!-- pyml disable line-length -->
```python
"""
Read raw samples including quality, in a bounded half-open range.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): No description provided.

- `start` (query, required): No description provided.

- `end` (query, required): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/measurement/samples

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/put_samples_v1_measurement_samples_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/put_samples_v1_measurement_samples_put)
<!-- pyml enable line-length -->

Put Samples

<!-- pyml disable line-length -->
```python
"""
Upsert raw values and their quality; legacy value/series payloads remain valid.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "type": "array",
  "items": {
    "$ref": "#/components/schemas/MeasurementSample"
  },
  "maxItems": 10000,
  "title": "Samples"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/measurement/series

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_series_get_v1_measurement_series_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_series_get_v1_measurement_series_get)
<!-- pyml enable line-length -->

Fastapi Measurement Series Get

<!-- pyml disable line-length -->
```python
"""
Get measurements for given key within given date range as series.

Args:
    key (str): Measurement key
    start_datetime (Optional[str]): Starting datetime (inclusive).
        Defaults to datetime of first measurement.
    end_datetime (Optional[str]: Ending datetime (exclusive).
        Defaults to datetime after latest measurement.
    interval (Optional[str]): Time duration for each interval.
        Defaults to 1 hour.
    fill_method (str): Method to handle missing values during resampling.

        - 'linear': Linearly interpolate missing values (for numeric data only).
        - 'time': Interpolate missing values (for numeric data only).
        - 'ffill': Forward fill missing values.
        - 'bfill': Backward fill missing values.
        - Defaults to 'linear' for numeric values, otherwise 'ffill'.

    resample_method (str):
        Method used to aggregate values within a resampling interval.

        - "first": Use the first value in each interval.
        - "mean": Compute the arithmetic mean of all samples in each interval.
        - "interval_mean": Compute the time-weighted mean assuming each
            value remains valid until the next timestamp (piecewise-constant
            signal).

    dropna: (bool): Whether to drop NAN/ None values before processing.
        Defaults to True.
    boundary (Literal["strict", "context"]): resampling boundary
        "strict"  → only values inside [start, end)
        "context" → include one value before and after for proper resampling
    align_to_interval (bool): When True, snap the resample origin to the nearest
        UTC epoch-aligned boundary of ``interval`` before resampling.  This ensures
        that bucket timestamps always fall on wall-clock-round times regardless of
        when ``start_datetime`` falls:

        - 15-minute interval → buckets on :00, :15, :30, :45
        - 1-hour interval    → buckets on the hour

        When False (default), the origin is ``query_start`` (or ``"start_day"`` when
        no start is given), preserving the existing behaviour where buckets are
        aligned to the query window rather than the clock.

        Set to True when storing compacted records back to the database so that the
        resulting timestamps are predictable and human-readable.  Leave False for
        forecast or reporting queries where alignment to the exact query window is
        more important than clock-round boundaries.
    processing (SeriesProcessing):
        Processing mode for the returned series.

        - ``SeriesProcessing.RESAMPLED``: Return a processed series.
            Measurements are first filtered by ``start_datetime``,
            ``end_datetime``, and ``dropna``, then resampled according to
            ``interval`` and ``resample_method``, and finally missing values
            are filled using ``fill_method``.
        - ``SeriesProcessing.RAW``: Return the original measurement series.
            Measurements are filtered by ``start_datetime``,
            ``end_datetime``, and ``dropna`` only. No resampling or filling is
            performed, and ``interval``, ``fill_method``,
            ``resample_method``, ``boundary``, and
            ``align_to_interval`` are ignored.

        Defaults to ``SeriesProcessing.RAW``.

Returns:
    Series
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Measurement key.

- `start_datetime` (query, optional): Starting datetime (inclusive).

- `end_datetime` (query, optional): Ending datetime (exclusive).

- `interval` (query, optional): Time duration for each interval. Defaults to 1 hour.

- `fill_method` (query, optional): Method to handle missing values during resampling.

- `resample_method` (query, optional): Method used to aggregate values within a resampling interval.

- `dropna` (query, optional): Drop NAN/ None values before processing.

- `boundary` (query, optional): Resampling boundary mode.

- `align_to_interval` (query, optional): Snap resample origin to the nearest UTC epoch-aligned boundary of interval.

- `processing` (query, optional): Processing mode. 'raw' returns original measurement data without resampling or filling.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/measurement/series

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_series_put_v1_measurement_series_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_series_put_v1_measurement_series_put)
<!-- pyml enable line-length -->

Fastapi Measurement Series Put

<!-- pyml disable line-length -->
```python
"""
Merge measurement given as series into given key.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Measurement key.

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/PydanticDateTimeSeries"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/measurement/value

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_measurement_value_put_v1_measurement_value_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_measurement_value_put_v1_measurement_value_put)
<!-- pyml enable line-length -->

Fastapi Measurement Value Put

<!-- pyml disable line-length -->
```python
"""
Merge the measurement of given key and value into EOS measurements at given datetime.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `datetime` (query, required): Datetime.

- `key` (query, required): Measurement key.

- `value` (query, required): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/optimize

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_optimize_config_v1_optimize_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_optimize_config_v1_optimize_post)
<!-- pyml enable line-length -->

Fastapi Optimize Config

<!-- pyml disable line-length -->
```python
"""
Optimize with OHMRAKEL42 using configured devices and optional observations.

Forecast arrays start at local midnight and contain Wh per configured slot. Prices
are currency per Wh. Query overrides are rejected. The compatibility response keeps the
historical on/off discharge contract, so this run plans only on/off discharge.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/ConfigOptimizationRequest"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/dataframe

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_dataframe_get_v1_prediction_dataframe_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_dataframe_get_v1_prediction_dataframe_get)
<!-- pyml enable line-length -->

Fastapi Prediction Dataframe Get

<!-- pyml disable line-length -->
```python
"""
Get prediction for given keys within given date range as dataframe.

Args:
    key (list[str]): Prediction keys
    start_datetime (Optional[str]): Starting datetime (inclusive).
        Defaults to start datetime of latest prediction.
    end_datetime (Optional[str]: Ending datetime (exclusive).
        Defaults to end datetime of latest prediction.
    interval (Optional[str]): Time duration for each interval.
        Defaults to 1 hour.
    fill_method (str): Method to handle missing values during resampling.

        - 'linear': Linearly interpolate missing values (for numeric data only).
        - 'time': Interpolate missing values (for numeric data only).
        - 'ffill': Forward fill missing values.
        - 'bfill': Backward fill missing values.
        - Defaults to 'linear' for numeric values, otherwise 'ffill'.

    resample_method (str):
        Method used to aggregate values within a resampling interval.

        - "first": Use the first value in each interval.
        - "mean": Compute the arithmetic mean of all samples in each interval.
        - "interval_mean": Compute the time-weighted mean assuming each
            value remains valid until the next timestamp (piecewise-constant
            signal).

    dropna: (bool): Whether to drop NAN/ None values before processing.
        Defaults to True.
    boundary (Literal["strict", "context"]): resampling boundary
        "strict"  → only values inside [start, end)
        "context" → include one value before and after for proper resampling
    align_to_interval (bool): When True, snap the resample origin to the nearest
        UTC epoch-aligned boundary of ``interval`` before resampling.  This ensures
        that bucket timestamps always fall on wall-clock-round times regardless of
        when ``start_datetime`` falls:

        - 15-minute interval → buckets on :00, :15, :30, :45
        - 1-hour interval    → buckets on the hour

        When False (default), the origin is ``query_start`` (or ``"start_day"`` when
        no start is given), preserving the existing behaviour where buckets are
        aligned to the query window rather than the clock.

        Set to True when storing compacted records back to the database so that the
        resulting timestamps are predictable and human-readable.  Leave False for
        forecast or reporting queries where alignment to the exact query window is
        more important than clock-round boundaries.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `keys` (query, required): Prediction keys.

- `start_datetime` (query, optional): Starting datetime (inclusive).

- `end_datetime` (query, optional): Ending datetime (exclusive).

- `interval` (query, optional): Time duration for each interval. Defaults to 1 hour.

- `fill_method` (query, optional): Method to handle missing values during resampling.

- `resample_method` (query, optional): Method used to aggregate values within a resampling interval.

- `dropna` (query, optional): Drop NAN/ None values before processing.

- `boundary` (query, optional): Resampling boundary mode.

- `align_to_interval` (query, optional): Snap resample origin to the nearest UTC epoch-aligned boundary of interval.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/prediction/import/{provider_id}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_import_provider_v1_prediction_import__provider_id__put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_import_provider_v1_prediction_import__provider_id__put)
<!-- pyml enable line-length -->

Fastapi Prediction Import Provider

<!-- pyml disable line-length -->
```python
"""
Import prediction for given provider ID.

Args:
    provider_id: ID of provider to update.
    data: Prediction data.
    force_enable: Update data even if provider is disabled.
        Defaults to False.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `provider_id` (path, required): Provider ID.

- `force_enable` (query, optional): No description provided.

**Request Body**:

- `application/json`: {
  "anyOf": [
    {
      "$ref": "#/components/schemas/PydanticDateTimeDataFrame"
    },
    {
      "$ref": "#/components/schemas/PydanticDateTimeData"
    },
    {
      "type": "object",
      "additionalProperties": true
    },
    {
      "type": "null"
    }
  ],
  "title": "Data"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/keys

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_keys_get_v1_prediction_keys_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_keys_get_v1_prediction_keys_get)
<!-- pyml enable line-length -->

Fastapi Prediction Keys Get

<!-- pyml disable line-length -->
```python
"""
Get a list of available prediction keys.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/prediction/list

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_list_get_v1_prediction_list_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_list_get_v1_prediction_list_get)
<!-- pyml enable line-length -->

Fastapi Prediction List Get

<!-- pyml disable line-length -->
```python
"""
Get prediction for given key within given date range as value list.

Args:
    key (str): Prediction key
    start_datetime (Optional[str]): Starting datetime (inclusive).
        Defaults to start datetime of latest prediction.
    end_datetime (Optional[str]: Ending datetime (exclusive).
        Defaults to end datetime of latest prediction.
    interval (Optional[str]): Time duration for each interval.
        Defaults to 1 hour.
    fill_method (str): Method to handle missing values during resampling.

        - 'linear': Linearly interpolate missing values (for numeric data only).
        - 'time': Interpolate missing values (for numeric data only).
        - 'ffill': Forward fill missing values.
        - 'bfill': Backward fill missing values.
        - Defaults to 'linear' for numeric values, otherwise 'ffill'.

    resample_method (str):
        Method used to aggregate values within a resampling interval.

        - "first": Use the first value in each interval.
        - "mean": Compute the arithmetic mean of all samples in each interval.
        - "interval_mean": Compute the time-weighted mean assuming each
            value remains valid until the next timestamp (piecewise-constant
            signal).

    dropna: (bool): Whether to drop NAN/ None values before processing.
        Defaults to True.
    boundary (Literal["strict", "context"]): resampling boundary
        "strict"  → only values inside [start, end)
        "context" → include one value before and after for proper resampling
    align_to_interval (bool): When True, snap the resample origin to the nearest
        UTC epoch-aligned boundary of ``interval`` before resampling.  This ensures
        that bucket timestamps always fall on wall-clock-round times regardless of
        when ``start_datetime`` falls:

        - 15-minute interval → buckets on :00, :15, :30, :45
        - 1-hour interval    → buckets on the hour

        When False (default), the origin is ``query_start`` (or ``"start_day"`` when
        no start is given), preserving the existing behaviour where buckets are
        aligned to the query window rather than the clock.

        Set to True when storing compacted records back to the database so that the
        resulting timestamps are predictable and human-readable.  Leave False for
        forecast or reporting queries where alignment to the exact query window is
        more important than clock-round boundaries.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Prediction key.

- `start_datetime` (query, optional): Starting datetime (inclusive).

- `end_datetime` (query, optional): Ending datetime (exclusive).

- `interval` (query, optional): Time duration for each interval. Defaults to 1 hour.

- `fill_method` (query, optional): Method to handle missing values during resampling.

- `resample_method` (query, optional): Method used to aggregate values within a resampling interval.

- `dropna` (query, optional): Drop NAN/ None values before processing.

- `boundary` (query, optional): Resampling boundary mode.

- `align_to_interval` (query, optional): Snap resample origin to the nearest UTC epoch-aligned boundary of interval.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/overview

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_overview_get_v1_prediction_overview_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_overview_get_v1_prediction_overview_get)
<!-- pyml enable line-length -->

Fastapi Prediction Overview Get

<!-- pyml disable line-length -->
```python
"""
Get forecasts, measurements and the plan, prepared for an overview of the coming days.

One read-only answer for a forecast page: the forecasts of PV, load, price and weather with
the measurements next to them, how far the forecasts were off on the past days, and the plan
of the latest optimization for the batteries and heat sources. Series are lists of
``[unix time in milliseconds, value]``; a time is the start of its interval.

Every name comes from the configuration: the meters from ``measurement.*_emr_keys``, the
batteries and heat sources from ``devices``, the zones from ``thermal``. A section without
data is ``null``: no heat section without a heat source, no learning without adaptive PV, no
price band without quantiles, no accuracy without measurements. The list ``notes`` says why a
section is missing or incomplete (``not_configured``, ``no_data``, ``no_plan``,
``measurement_not_configured``, ``no_measurements``, and the heat plan warnings of the last
run). The heat section carries the running and the next stored absence while the presence
forecast is in use.

Args:
    past_days (int): Local days before today. Defaults to 7.
    future_days (int): Local days after today. Defaults to 3.

Returns:
    PredictionOverview: The sections that have data.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `past_days` (query, optional): Local days before today that are shown and compared.

- `future_days` (query, optional): Local days after today that are shown.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/providers

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_providers_get_v1_prediction_providers_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_providers_get_v1_prediction_providers_get)
<!-- pyml enable line-length -->

Fastapi Prediction Providers Get

<!-- pyml disable line-length -->
```python
"""
Get a list of available prediction providers.

Args:
    enabled (bool): Return enabled/disabled providers. If unset, return all providers.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `enabled` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/pv-adaptive/comparisons

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/comparisons_v1_prediction_pv-adaptive_comparisons_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/comparisons_v1_prediction_pv-adaptive_comparisons_get)
<!-- pyml enable line-length -->

Comparisons

<!-- pyml disable line-length -->
```python
"""
Export genuinely issued forecasts with later measured truth, issuance and lead.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `days` (query, optional): No description provided.

- `limit` (query, optional): No description provided.

- `since_ms` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/pv-adaptive/latest

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/latest_v1_prediction_pv-adaptive_latest_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/latest_v1_prediction_pv-adaptive_latest_get)
<!-- pyml enable line-length -->

Latest

<!-- pyml disable line-length -->
```python
"""
Latest complete output curve; validation uses the separate immutable archive.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## PUT /v1/prediction/pv-adaptive/samples

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/samples_v1_prediction_pv-adaptive_samples_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/samples_v1_prediction_pv-adaptive_samples_put)
<!-- pyml enable line-length -->

Samples

<!-- pyml disable line-length -->
```python
"""
Store original power readings in the bounded adaptive archive, without zero filling.
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "items": {
    "$ref": "#/components/schemas/MeasurementSample"
  },
  "type": "array",
  "maxItems": 10000,
  "title": "Values"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/pv-adaptive/status

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/status_v1_prediction_pv-adaptive_status_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/status_v1_prediction_pv-adaptive_status_get)
<!-- pyml enable line-length -->

Status

<!-- pyml disable line-length -->
```python
"""
Status contains honest cold-start counts and matched per-lead error metrics.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/prediction/pvforecast/pvlib/inverters

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_pvforecast_inverters_get_v1_prediction_pvforecast_pvlib_inverters_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_pvforecast_inverters_get_v1_prediction_pvforecast_pvlib_inverters_get)
<!-- pyml enable line-length -->

Fastapi Prediction Pvforecast Inverters Get

<!-- pyml disable line-length -->
```python
"""
Get inverter names supported by PVForecast PVLib provider.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/prediction/pvforecast/pvlib/modules

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_pvforecast_modules_get_v1_prediction_pvforecast_pvlib_modules_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_pvforecast_modules_get_v1_prediction_pvforecast_pvlib_modules_get)
<!-- pyml enable line-length -->

Fastapi Prediction Pvforecast Modules Get

<!-- pyml disable line-length -->
```python
"""
Get module names supported by PVForecast PVLib provider.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## DELETE /v1/prediction/range

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_range_delete_v1_prediction_range_delete), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_range_delete_v1_prediction_range_delete)
<!-- pyml enable line-length -->

Fastapi Prediction Range Delete

<!-- pyml disable line-length -->
```python
"""
Delete prediction values for a key within a datetime range.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Prediction key.

- `start_datetime` (query, optional): Start datetime.

- `end_datetime` (query, optional): End datetime.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/prediction/series

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_series_get_v1_prediction_series_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_series_get_v1_prediction_series_get)
<!-- pyml enable line-length -->

Fastapi Prediction Series Get

<!-- pyml disable line-length -->
```python
"""
Get prediction for given key within given date range as series.

Args:
    key (str): Prediction key
    start_datetime (Optional[str]): Starting datetime (inclusive).
        Defaults to start datetime of latest prediction.
    end_datetime (Optional[str]: Ending datetime (exclusive).
        Defaults to end datetime of latest prediction.
    interval (Optional[str]): Time duration for each interval.
        Defaults to 1 hour.
    fill_method (str): Method to handle missing values during resampling.

        - 'linear': Linearly interpolate missing values (for numeric data only).
        - 'time': Interpolate missing values (for numeric data only).
        - 'ffill': Forward fill missing values.
        - 'bfill': Backward fill missing values.
        - Defaults to 'linear' for numeric values, otherwise 'ffill'.

    resample_method (str):
        Method used to aggregate values within a resampling interval.

        - "first": Use the first value in each interval.
        - "mean": Compute the arithmetic mean of all samples in each interval.
        - "interval_mean": Compute the time-weighted mean assuming each
            value remains valid until the next timestamp (piecewise-constant
            signal).

    dropna: (bool): Whether to drop NAN/ None values before processing.
        Defaults to True.
    boundary (Literal["strict", "context"]): resampling boundary
        "strict"  → only values inside [start, end)
        "context" → include one value before and after for proper resampling
    align_to_interval (bool): When True, snap the resample origin to the nearest
        UTC epoch-aligned boundary of ``interval`` before resampling.  This ensures
        that bucket timestamps always fall on wall-clock-round times regardless of
        when ``start_datetime`` falls:

        - 15-minute interval → buckets on :00, :15, :30, :45
        - 1-hour interval    → buckets on the hour

        When False (default), the origin is ``query_start`` (or ``"start_day"`` when
        no start is given), preserving the existing behaviour where buckets are
        aligned to the query window rather than the clock.

        Set to True when storing compacted records back to the database so that the
        resulting timestamps are predictable and human-readable.  Leave False for
        forecast or reporting queries where alignment to the exact query window is
        more important than clock-round boundaries.
    processing (SeriesProcessing):
        Processing mode for the returned series.

        - ``SeriesProcessing.RESAMPLED``: Return a processed series.
            Measurements are first filtered by ``start_datetime``,
            ``end_datetime``, and ``dropna``, then resampled according to
            ``interval`` and ``resample_method``, and finally missing values
            are filled using ``fill_method``.
        - ``SeriesProcessing.RAW``: Return the original measurement series.
            Measurements are filtered by ``start_datetime``,
            ``end_datetime``, and ``dropna`` only. No resampling or filling is
            performed, and ``interval``, ``fill_method``,
            ``resample_method``, ``boundary``, and
            ``align_to_interval`` are ignored.

        Defaults to ``SeriesProcessing.RAW``.

Returns:
    Array
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `key` (query, required): Prediction key.

- `start_datetime` (query, optional): Starting datetime (inclusive).

- `end_datetime` (query, optional): Ending datetime (exclusive).

- `interval` (query, optional): Time duration for each interval. Defaults to 1 hour.

- `fill_method` (query, optional): Method to handle missing values during resampling.

- `resample_method` (query, optional): Method used to aggregate values within a resampling interval.

- `dropna` (query, optional): Drop NAN/ None values before processing.

- `boundary` (query, optional): Resampling boundary mode.

- `align_to_interval` (query, optional): Snap resample origin to the nearest UTC epoch-aligned boundary of interval.

- `processing` (query, optional): Processing mode. 'raw' returns original measurement data without resampling or filling.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/prediction/update

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_update_v1_prediction_update_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_update_v1_prediction_update_post)
<!-- pyml enable line-length -->

Fastapi Prediction Update

<!-- pyml disable line-length -->
```python
"""
Update predictions for all providers.

Args:
    force_update: Update data even if it is already cached.
        Defaults to False.
    force_enable: Update data even if provider is disabled.
        Defaults to False.

All providers are updated. The status is 503 if an enabled one failed.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `force_update` (query, optional): No description provided.

- `force_enable` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/prediction/update/{provider_id}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_prediction_update_provider_v1_prediction_update__provider_id__post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_prediction_update_provider_v1_prediction_update__provider_id__post)
<!-- pyml enable line-length -->

Fastapi Prediction Update Provider

<!-- pyml disable line-length -->
```python
"""
Update predictions for given provider ID.

Args:
    provider_id: ID of provider to update.
    force_update: Update data even if it is already cached.
        Defaults to False.
    force_enable: Update data even if provider is disabled.
        Defaults to False.

Other providers and the adapters are not updated. The status is 503 if the provider failed.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `provider_id` (path, required): No description provided.

- `force_update` (query, optional): No description provided.

- `force_enable` (query, optional): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/profile

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_profile_kinds_v1_profile_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_profile_kinds_v1_profile_get)
<!-- pyml enable line-length -->

Get Profile Kinds

<!-- pyml disable line-length -->
```python
"""
Return the registered profile kinds.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## GET /v1/profile/{kind}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_profiles_v1_profile__kind__get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_profiles_v1_profile__kind__get)
<!-- pyml enable line-length -->

Get Profiles

<!-- pyml disable line-length -->
```python
"""
Return the profiles of a kind, from the user and the packaged data directory.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `kind` (path, required): Profile kind, e.g. 'battery'.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/profile/{kind}/schema

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_profile_schema_v1_profile__kind__schema_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_profile_schema_v1_profile__kind__schema_get)
<!-- pyml enable line-length -->

Get Profile Schema

<!-- pyml disable line-length -->
```python
"""
Return the JSON schema of the profile documents of a kind.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `kind` (path, required): Profile kind, e.g. 'battery'.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## DELETE /v1/profile/{kind}/{name}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/delete_profile_v1_profile__kind___name__delete), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/delete_profile_v1_profile__kind___name__delete)
<!-- pyml enable line-length -->

Delete Profile

<!-- pyml disable line-length -->
```python
"""
Delete a user profile.

Returns the profile that applies now (the packaged one of the same name),
or null if there is none. A profile that a configured device uses can only
be deleted if a packaged profile of the same name applies afterwards.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `kind` (path, required): Profile kind, e.g. 'battery'.

- `name` (path, required): Profile name without '.json', e.g. 'generic-lfp' (letters, digits, '.', '_', '-').

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/profile/{kind}/{name}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_profile_v1_profile__kind___name__get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_profile_v1_profile__kind___name__get)
<!-- pyml enable line-length -->

Get Profile

<!-- pyml disable line-length -->
```python
"""
Return the document of a profile (user profile first, then packaged).
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `kind` (path, required): Profile kind, e.g. 'battery'.

- `name` (path, required): Profile name without '.json', e.g. 'generic-lfp' (letters, digits, '.', '_', '-').

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/profile/{kind}/{name}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/put_profile_v1_profile__kind___name__put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/put_profile_v1_profile__kind___name__put)
<!-- pyml enable line-length -->

Put Profile

<!-- pyml disable line-length -->
```python
"""
Validate a profile document and save it to the user data directory.

Returns the saved (validated, defaults filled in) document.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `kind` (path, required): Profile kind, e.g. 'battery'.

- `name` (path, required): Profile name without '.json', e.g. 'generic-lfp' (letters, digits, '.', '_', '-').

**Request Body**:

- `application/json`: {
  "type": "object",
  "additionalProperties": true,
  "description": "The profile document.",
  "title": "Document"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/resource/status

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_devices_status_get_v1_resource_status_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_devices_status_get_v1_resource_status_get)
<!-- pyml enable line-length -->

Fastapi Devices Status Get

<!-- pyml disable line-length -->
```python
"""
Get the latest status of a resource/ device.

Return:
    latest_status: The latest status of a resource/ device.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `resource_id` (query, required): Resource ID.

- `actuator_id` (query, optional): Actuator ID.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/resource/status

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/fastapi_devices_status_put_v1_resource_status_put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/fastapi_devices_status_put_v1_resource_status_put)
<!-- pyml enable line-length -->

Fastapi Devices Status Put

<!-- pyml disable line-length -->
```python
"""
Update the status of a resource/ device.

Return:
    latest_status: The latest status of a resource/ device.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `resource_id` (query, required): Resource ID.

- `actuator_id` (query, optional): Actuator ID.

**Request Body**:

- `application/json`: {
  "oneOf": [
    {
      "$ref": "#/components/schemas/PowerMeasurement"
    },
    {
      "$ref": "#/components/schemas/EnergyMeasurement"
    },
    {
      "$ref": "#/components/schemas/PPBCPowerProfileStatus"
    },
    {
      "$ref": "#/components/schemas/OMBCStatus"
    },
    {
      "$ref": "#/components/schemas/FRBCActuatorStatus"
    },
    {
      "$ref": "#/components/schemas/FRBCEnergyStatus"
    },
    {
      "$ref": "#/components/schemas/FRBCStorageStatus"
    },
    {
      "$ref": "#/components/schemas/FRBCTimerStatus"
    },
    {
      "$ref": "#/components/schemas/DDBCActuatorStatus"
    }
  ],
  "discriminator": {
    "propertyName": "type",
    "mapping": {
      "PowerMeasurement": "#/components/schemas/PowerMeasurement",
      "EnergyMeasurement": "#/components/schemas/EnergyMeasurement",
      "PPBCPowerProfileStatus": "#/components/schemas/PPBCPowerProfileStatus",
      "OMBCStatus": "#/components/schemas/OMBCStatus",
      "FRBCActuatorStatus": "#/components/schemas/FRBCActuatorStatus",
      "FRBCEnergyStatus": "#/components/schemas/FRBCEnergyStatus",
      "FRBCStorageStatus": "#/components/schemas/FRBCStorageStatus",
      "FRBCTimerStatus": "#/components/schemas/FRBCTimerStatus",
      "DDBCActuatorStatus": "#/components/schemas/DDBCActuatorStatus"
    }
  },
  "description": "Resource Status.",
  "title": "Status"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /v1/thermal/absences

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_absences_v1_thermal_absences_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_absences_v1_thermal_absences_get)
<!-- pyml enable line-length -->

Get Absences

<!-- pyml disable line-length -->
```python
"""
Stored absences with the running and the next one.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## POST /v1/thermal/absences

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/post_absence_v1_thermal_absences_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/post_absence_v1_thermal_absences_post)
<!-- pyml enable line-length -->

Post Absence

<!-- pyml disable line-length -->
```python
"""
Report a new absence (``start`` defaults to now, ``end`` None = until back home).
"""
```
<!-- pyml enable line-length -->

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/AbsenceInput"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## POST /v1/thermal/absences/back

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/post_back_v1_thermal_absences_back_post), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/post_back_v1_thermal_absences_back_post)
<!-- pyml enable line-length -->

Post Back

<!-- pyml disable line-length -->
```python
"""
Back home: end every running absence now (kept for learning).
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

## DELETE /v1/thermal/absences/{ident}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/delete_absence_v1_thermal_absences__ident__delete), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/delete_absence_v1_thermal_absences__ident__delete)
<!-- pyml enable line-length -->

Delete Absence

<!-- pyml disable line-length -->
```python
"""
Revoke an absence (a running one ends now, a future one is removed).
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `ident` (path, required): No description provided.

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## PUT /v1/thermal/absences/{ident}

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/put_absence_v1_thermal_absences__ident__put), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/put_absence_v1_thermal_absences__ident__put)
<!-- pyml enable line-length -->

Put Absence

<!-- pyml disable line-length -->
```python
"""
Create or replace the absence with this id.
"""
```
<!-- pyml enable line-length -->

**Parameters**:

- `ident` (path, required): No description provided.

**Request Body**:

- `application/json`: {
  "$ref": "#/components/schemas/AbsenceInput"
}

**Responses**:

- **200**: Successful Response

- **422**: Validation Error

---

## GET /visualization_results.pdf

<!-- pyml disable line-length -->
**Links**: [local](http://localhost:8503/docs#/default/get_pdf_visualization_results_pdf_get), [eos](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json#/default/get_pdf_visualization_results_pdf_get)
<!-- pyml enable line-length -->

Get Pdf

<!-- pyml disable line-length -->
```python
"""
Get the report for the latest hourly compatibility request.

The POST /optimize response includes the controls and series. For ongoing operation,
use the energy-management run, plan and optimization solution APIs.
"""
```
<!-- pyml enable line-length -->

**Responses**:

- **200**: Successful Response

---

Auto generated from openapi.json.
