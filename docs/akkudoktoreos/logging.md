% SPDX-License-Identifier: Apache-2.0
(logging-page)=

# Logging

EOS automatically records important events and messages to help you understand what’s happening and
to troubleshoot problems.

## How Logging Works

- By default, logs are shown in your terminal (console).
- You can also save logs to a file for later review.
- Log files are rotated automatically to avoid becoming too large.

## Reviewing a failed energy-management run

In EOSdash, open **Admin → EMS diagnostic reports** to find a failed scheduled run.
Reports appear newest first with the time at the configured location (UTC if unset).
Select **View** to review the JSON or **Download** to save it. Review the entire
report before sharing it. If `ems.mode` is `OPTIMIZATION` and EOS has not finished a plan
since its start, the **Plan** page links to the latest report created since then. It names the
missing forecasts if the report contains them.

You can also use `GET /v1/energy-management/reports` to list each retained report's
`report_id` and UTC `timestamp`. Anyone with access to the API or the dashboard can
now find and read all retained reports. The list is empty when no reports are available.

To find a specific run in the log, look for `EMS diagnostic report`.
The next value is the report ID. The API returns the same ID as `report_id` in the
error response (HTTP 422, 500 or 503). EOS normally records input rejections in the log
only, including `ValueError` raised while building the planning task from configuration,
measurements and forecasts. Scheduled optimization runs also create a report when unusable
forecasts prevent planning over the control horizon. A gap limited to the optional forecast
tail can shorten the tail while the run continues.

Failures after the task is built, in the solver or while building the response, create a
report unless EOS rejects the input, for example unknown `changed_devices` or a non-finite
objective. Standalone prediction update failures and errors that let the run continue
leave only log entries.

Open `ems-reports/<report_id>.json` under the EOS output directory, or use
`GET /v1/energy-management/reports/{report_id}` on your EOS server. Anyone with API access
and the ID can read the report. Add `?download=true` to save a copy. The API returns
404 for an unavailable report and 500 for storage errors such as denied read access.
The report list skips unreadable files and logs a warning with each affected report ID.
It returns 500 if EOS cannot list the report directory or the directory is a symbolic link.

The report contains the report ID, UTC timestamp, EOS and Python versions, operating
system and release, the failed operation and stage, the exception type, and selected
run events. Optimization reports also include the algorithm and the configured planning
horizon and interval at the time of failure.

`traceback` lists the raised exception first, followed by its explicit causes or
unsuppressed exception contexts. Each entry records the exception type and the file,
line number and function for each frame. File paths are relative to the EOS package,
site-packages or the Python standard library. Frames outside those roots retain only
their line number and function. Exception messages, raw log lines, source lines and
local variables are excluded. Reports contain no runtime forecast values or provider payloads.

For a scheduled run rejected on forecasts, `forecast_coverage` gives the `requested_slots`
and the number of valid slots for `pv`, `load`, `import_price` and `feed_in_tariff` in each
window (`control` and `tail`). For example, `"requested_slots": 4, "pv": 3` in `control`
means one of the four required PV slots was unusable. The counts include valid slots
after a gap and reflect the feed-in tariff fallback when it applies. A count of zero
with a positive request means that series had no usable slots in the window. A window
with zero requested slots requires no coverage. Only the first in a series of consecutive
scheduled rejections for the same affected control-horizon forecasts writes a report.

`config` is a snapshot of the effective EOS settings at failure. EOS masks passwords,
tokens and API keys with the same redaction used by the configuration API. The masked
fields are `adapter.homeassistant.token`, `adapter.mqtt.password`,
`elecprice.tibber.access_token`, `load.vrm.token`, `pvforecast.homeassistant.token`,
`pvforecast.vrm.token`, and `api_key` under `pvforecast.forecastsolar`,
`pvforecast.pvnode` and `pvforecast.solcast`.

The boolean `adapter.homeassistant.publish_plan_status` is included in the snapshot; it records
whether the optional plan status output is enabled, without identifying any entities.

The snapshot omits the following settings.

- `general.latitude`, `general.longitude`, `general.timezone_override`,
  `general.data_folder_path`, `general.data_output_subpath`, `general.home_assistant_addon`
  and `cache.subpath`.
- `ems.notify_url` and the `server` fields `host`, `port`, `eos_public_url`, `eosdash_host`,
  `eosdash_port`, `eosdash_public_url`, `mdns_host`, `run_as_user`,
  `trusted_hosts` and `frame_ancestors`.
- Under `adapter.homeassistant`, `base_url`, `config_entity_ids`, `load_emr_entity_ids`,
  `grid_export_emr_entity_ids`, `grid_import_emr_entity_ids`, `pv_production_emr_entity_ids`,
  `device_measurement_entity_ids`, `device_instruction_entity_ids` and `solution_entity_ids`.
  Under `adapter.mqtt`, `host`, `port`, `username`, `base_topic` and `discovery_prefix`.
  Under `adapter.nodered`, `host` and `port`.
- `elecprice.energycharts.bidding_zone`, `elecprice.smard.region`, `elecprice.tibber.home_id`,
  `feedintariff.energycharts.bidding_zone`, `feedintariff.dvhubonline.base_url` and
  `feedintariff.dvhubonline.zone`.
- `load.vrm.site_id`, `pvforecast.vrm.site_id`, `pvforecast.pvnode.site_id`,
  `pvforecast.solcast.site_id`, `pvforecast.homeassistant.base_url`,
  `pvforecast.homeassistant.entity_id` and each `pvforecast.planes` entry's `name` and
  `userhorizon`.
- `presence.absences` (reported absence times, areas and labels).
- `eosdash.plan.alias` and `eosdash.plan.device_alias`.
- `import_file_path` and `import_json` under `elecfee.elecfeeimport`, `elecprice.elecpriceimport`,
  `feedintariff.feedintariffimport`, `load.loadimport`, `pvforecast.pvforecastimport` and
  `weather.weatherimport`.
- For each `devices.heat_sources` entry's `heat_pump.custom_profile`, the
  `provenance.source`, `provenance.source_sha256`, `provenance.assumptions` and
  each `operating_points` entry's `source`.
- `capacity_estimate` for each entry in `devices.batteries` and `devices.electric_vehicles`.
- `locale` in schedule windows for fixed electricity fees, prices and feed-in tariffs,
  reserve schedules for batteries and electric vehicles, and shared and per-cycle
  home appliance schedules.

Absolute scheduling times are reported in UTC. This applies to
`min_soc_deadline_datetime` and `charge_start_datetime` in batteries and electric
vehicles, and `earliest_start_datetime` and `deadline_datetime` in home appliances.

The snapshot excludes all computed settings, including `general.timezone`,
`general.data_output_path`, `general.config_folder_path`, `general.config_file_path`,
`logging.file_path` and computed Home Assistant entity mappings. Device IDs and
EOS measurement keys remain visible so maintainers can follow configuration references.
The snapshot also retains the stationary battery's `reserve_mode` (`window` or
`load_margin`) to show how the reserve was planned.

EOS keeps the ten newest reports locally and never uploads them. **Read the entire
file before deciding whether to share it.**

## Controlling Log Details

### 1. Command-Line Option

Set the amount of log detail shown on the console by using `--log-level` when starting EOS.

Example:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run python src/akkudoktoreos/server/eos.py --log-level DEBUG

  .. tab:: Linux

     .. code-block:: bash

        uv run python src/akkudoktoreos/server/eos.py --log-level DEBUG

```

Common levels:

- DEBUG (most detail)
- INFO (default)
- WARNING
- ERROR
- CRITICAL (least detail)

### 2. Configuration File

You can also set logging options in your EOS configuration file (EOS.config.json).

```Json
{
  "logging": {
    "console_level": "INFO",
    "file_level": "DEBUG"
  }
}
```

### 3. Environment Variable

You can also control the log level by setting the `EOS_LOGGING__CONSOLE_LEVEL` and the
`EOS_LOGGING__FILE_LEVEL` environment variables.

```bash
  EOS_LOGGING__CONSOLE_LEVEL="INFO"
  EOS_LOGGING__FILE_LEVEL="DEBUG"
```

## File Logging

If the `file_level` configuration is set, log records are written to a rotating log file. The log
file is in the data output directory and named `eos.log`. You may directly read the file or use
the `/v1/logging/log` endpoint to access the file log.

The endpoint returns the matching entries as written to the file, one JSON object per entry with
the formatted `text` and the loguru `record` (level, message, time and more):

- `level` returns only the entries of exactly this level, `contains` matches the message
  (ignoring case).
- `from_time` and `to_time` take ISO 8601 times. A time without a UTC offset is in the
  location's time zone (`general.timezone`), or in UTC when no location is set.
- `limit` caps the number of entries. Without `tail` the oldest matching entries are returned,
  with `tail=true` the newest, both in file order.
- Only the current `eos.log` is read, not the files left by log rotation.

```bash
# the newest warning
curl "http://localhost:8503/v1/logging/log?tail=true&limit=1&level=WARNING"
```

:::{admonition} Note
:class: note
The `/v1/logging/log` endpoint needs file logging to be enabled. Otherwise old or no logging
information is provided.
:::
