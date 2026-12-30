# Changelog

All notable changes to the akkudoktoreos project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## Unreleased

### Breaking changes

- **Python 3.13.5 or later is required.** If you installed EOS from source or from a release package
  using an older interpreter, upgrade Python before updating EOS. Debian 13's system Python meets
  the new minimum.

### Features

- **MQTT adapter.** `MQTT` in `adapter.provider` publishes the current solution values and device
  instructions to an MQTT broker, with Home Assistant MQTT discovery. In the add-on the broker
  comes from the Supervisor. Together with the Home Assistant adapter the entities get a unique
  ID and are restored right after a Home Assistant restart. The time of the last run is the
  entity `eos_last_update`; the other entities carry no time, so an unchanged plan does not
  trigger automations, and writes to the devices, again.
- **Battery reserve for unplanned consumption only.** With an adapter or flow that applies the
  import threshold of the instructions (`adapter_supports_peak_shaving`), the instructions of a
  battery inside its reserve windows now carry the grid import the plan expects as
  `peak_shaving_threshold_w` (not while the plan charges the battery from the grid), and hold the
  battery where the reserve limits the planned discharge. The battery then covers from the reserve
  what the house draws beyond the plan, and the planned consumption no longer uses the reserve up.
  The plan itself does not change. Without `adapter_supports_peak_shaving` nothing changes: a
  battery at its reserve is still sent as "discharge allowed".
  [#1761](https://github.com/Akkudoktor-EOS/EOS/pull/1761)
- **Battery reserve as a margin on the load forecast.** Set `reserve_mode` of a battery to
  `"load_margin"` to plan its reserve as consumption the forecast may miss: the energy between
  `min_soc_percentage` and the reserve is added to the load forecast of the reserve windows ahead,
  spread evenly over each window, so the plan charges for it before a window where that is cheaper
  than importing later. Inside a window the plan follows the forecast and the battery has no reserve
  floor, also with `adapter_supports_peak_shaving`: the reserve is used for planned and unplanned
  consumption alike. The default `"window"` keeps the reserve as before.
  [#1761](https://github.com/Akkudoktor-EOS/EOS/pull/1761)

### Forecasts and measurements

- **Forecasts with a changed time grid.** The planning took the smallest distance between any two
  stored values of a forecast, up to 48 hours back, as the validity of every value. A single
  closer pair made a complete hourly forecast look full of gaps, and every run failed with
  "Missing or invalid ... within the control horizon": for example after an import changed from
  15 minutes to one hour, or when another value of the same provider came every 15 minutes. The
  validity is now determined from the values around it; real gaps still stop the run.
- **Imported forecasts without `start_datetime` on a 15-minute grid.** Such an import starts at the
  current run, so each quarter of an hour left the values of the previous import between the new
  ones, and the run failed with missing values. An import now replaces the stored values within the
  intervals it provides.
- **Local PV forecast around UTC midnight.** With `pvforecast.akkudoktor.forecast_days` left empty,
  the local Akkudoktor PV forecast requests enough days to cover `prediction.hours` also with a
  response fetched shortly before UTC midnight and reused from the cache for up to an hour. Before,
  for example with `prediction.hours` 72, the energy management runs in the following hour could
  miss the end of the horizon (up to its last hour) and fail with "Missing or invalid PV within the
  control horizon" when `optimization.horizon_hours` equals `prediction.hours`. The adaptive
  provider (`pvforecast.adaptive.forecast_days`) is fixed as well
  ([#1763](https://github.com/Akkudoktor-EOS/EOS/issues/1763)).
- **Sensors of heat sources and zones without a channel.** The sensors of `devices.heat_sources`
  and `thermal.zones` need no `measurement.channels` entry any more: the setting that names a
  sensor says what it measures (temperatures in degC, presence 0 or 1, powers in W). Before, the
  heat pump was not planned and the warning said "No measurement channel definition for ...". A
  sensor that also has a `measurement.channels` entry keeps that entry and is listed once by
  `GET /v1/measurement/keys`, not twice ([#1745](https://github.com/Akkudoktor-EOS/EOS/issues/1745)).
- **Residual-load price forecast.** After the scikit-learn update, EOS retrains its cached
  monthly models in the background. Until the new models are ready, the provider can
  continue using its SMARD forecast.

### Adapters

- **Home Assistant adapter outside of the add-on.** With `adapter.homeassistant.base_url` and
  `adapter.homeassistant.token` the Home Assistant adapter reaches Home Assistant directly, for
  example next to Home Assistant Container, like `pvforecast.homeassistant` does. The setup
  checks ask for both outside of an add-on, and report them as not needed in an add-on, where
  EOS reaches Home Assistant through the Supervisor
  ([#1766](https://github.com/Akkudoktor-EOS/EOS/pull/1766)).

### REST API and EOSdash

- In **Setup → Location**, preview the Home Assistant location alongside the Open-Meteo
  search. Choose **Use this location** to apply both coordinates together. The new
  `GET /v1/homeassistant/location` endpoint works in the add-on and with a configured
  Home Assistant connection ([#1723](https://github.com/Akkudoktor-EOS/EOS/issues/1723)).
- **Overlapping interval energy readings answer 200.** Two readings of an `interval_energy`
  channel closer than its `interval_seconds` made `GET /v1/measurement/energy` and
  `GET /v1/measurement/household` answer 422 for the whole query, even when the pair lay outside
  the requested period but inside the read context. Both readings are now left out in full; the
  intervals they touch carry the flag `overlapping_samples` and are `invalid`, or `partial` with
  the remaining energy in `observed_energy_wh`. Other intervals are unchanged, and EOS logs one
  warning per channel and query. To find an overlap at the edge of the read context, the query
  reads up to two `interval_seconds` beyond the requested period; readings outside the context
  add no energy ([#1557](https://github.com/Akkudoktor-EOS/EOS/issues/1557)).
- The EOSdash footer shows the version of the running EOS server, and that of EOSdash if it
  differs, on every page ([#1767](https://github.com/Akkudoktor-EOS/EOS/issues/1767)).
- `GET /pvforecast` answers 503 with the problem `PV forecast prediction failed` when EOS has no
  PV forecast, for example on a fresh instance without PV planes. The answer names no cause. The log
  names it with one traceback.
- `GET /strompreis` answers 503 with the problem `Electricity price prediction failed` when EOS has
  no electricity prices. EOS has no prices, for example, when it cannot reach the price provider.
  Without prices, the route answered 500 before, or 200 with `null` values with `ElecFeeFixed` as
  the fee provider. The route now answers 500 for a `KeyError` of the price read, and no longer
  404. The answer names no cause. The log names it in the record of the failed update.
- `GET /v1/config/{path}` answers 404 with the problem `Error on config value retrieval` when the
  path names no setting, for example `no_such_key`. Before, the route answered 400. An index of a
  list with a value, but out of bounds or not a number, still answers 400.
- The `detail` of a 404 or 400 answer of `GET /v1/config/{path}` names the path first, as the
  `detail` of `PUT /v1/config/{path}` does. For example, with one PV plane,
  `GET /v1/config/pvforecast/planes/5` answers `pvforecast/planes/5: Invalid list index at
  'pvforecast/planes/5': 5; list index out of range`. An empty path gives the message alone, as
  with PUT. Before, the path stood in single quotes after the message, and the detail ended with
  a comma.

### Docker

- **Host network override for mDNS discovery.** On Linux,
  `docker compose -f docker-compose.yaml -f docker-compose.host.yaml up -d` runs EOS in the
  network of the host, so its mDNS announcement reaches the local network. EOS then listens
  directly on the host ports `EOS_SERVER__PORT` and `EOS_SERVER__EOSDASH_PORT` of `.env`, and
  other containers no longer reach it by the service name `eos`. The default setup is unchanged:
  `docker-compose.yaml` keeps the bridge network with port mapping. See
  [Network Discovery](docs/akkudoktoreos/integration.md).

### Fixes

- **Heat pump without an operating point for the outdoor temperature.** With a profile that has
  operating points, such as the preset `panasonic_vz12ske`, EOS planned no heat at all in slots
  whose temperature the profile does not cover, without naming the cause. The heat pump is now left
  out of the plan with the warning `thermal_not_planned`, as with a performance map. The warning
  names the slot, its temperatures and what the profile covers.
- **Map settings in EOSdash.** **Set** no longer saves an entry without key or value, for
  example in `adapter.homeassistant.device_measurement_entity_ids`. The browser asks for the
  missing field.
- **Location search in Home Assistant.** Searching for a town or postal code through
  Ingress keeps the setup assistant on the Location step and shows the Open-Meteo results.
  Previously the search could return to the Start step.
- **One update of the predictions per run.** A run of the energy management updated the
  predictions and the planning then updated them a second time. The planning now uses the
  update of the run; if that update failed, it tries once more. A planning request outside
  of the energy management still updates the predictions. From
  [#1658](https://github.com/Akkudoktor-EOS/EOS/pull/1658).
- **Repeated jobs run at the start.** A job without a startup delay, such as saving the
  configuration or the database, ran for the first time only once the host had been up longer
  than its interval. It now runs at the start. From
  [#1658](https://github.com/Akkudoktor-EOS/EOS/pull/1658).
- **Invalid value in the configuration file.** EOS no longer stops at the start. As with a syntax
  error, it names the setting in the log, runs with the default configuration and keeps the file. It
  does not plan until the file is corrected.
  `POST /v1/config/reset` and `PUT /v1/config/revert` answer 400 with the setting instead of 500,
  and 404 for an unknown backup.
- **Migration.** The default charge rates of a 0.1.0 configuration stay as they are instead of being
  divided by 100. Settings the new version refuses are named as warnings in the log.
- **Host names** in `server.host`, `server.eosdash_host` and `adapter.nodered.host` are no longer
  resolved when the configuration is checked, so an outage of the name service neither stops the
  start nor blocks other changes.
- **Logging.** A log level set with `PUT /v1/config`, a reset or a revert takes effect at once.
  `EOS_LOGGING__LEVEL` is no longer written to the configuration file. A failed migration no longer
  shows variable values, e.g. a token, in the log.
- **Command line and environment.** `--log-level` works as documented, `EOS_SERVER__RELOAD` has an
  effect, and EOS warns about unknown options such as `--eosdash-host`.
- **First start.** Without `EOS_DIR` and `EOS_CONFIG_DIR`, the new configuration file goes to the
  documented user directory instead of the working directory. An existing file is still found.
- **Automatic save.** A setting changed back after an explicit save is saved again.
- **Refused configuration changes.** A change that `PUT /v1/config` refused because of a wrong
  reference between devices, such as an unknown thermal zone, stayed in use and was saved, and EOS
  did not start again. A refused change now leaves the configuration as it was.
- **Error of a wrong list index.** The answer to a configuration path with an invalid list index
  names only the path. It repeated the surrounding settings, including masked credentials.
- **Configuration changes in the Docker Compose setup.** The container has a read-only file system,
  and EOS needed a temporary directory outside of `/data` to save the configuration, so changes
  were lost at the next restart. EOS now saves without one, and `docker-compose.yaml` provides
  `/tmp` in memory.
- **Configuration changes right before a stop.** EOS now also saves the configuration when it stops
  or restarts. Changes since the last automatic save, up to 60 seconds by default, were lost.

- **Feed-in tariff during an outage of the source.** `FeedInTariffAkkudoktor` and
  `FeedInTariffTibber` extrapolate up to the end of the forecast horizon however old the last
  known price is. Before, the planning failed with "Missing or invalid feed-in tariff within the
  control horizon" after about a day without an answer.
- **Fixed prices on the days of the clock change.** The examples for fixed prices and fees, and
  the settings migrated from an older version, define their windows by `end_time`. With `duration`
  the price was 0 for an hour on the day the clocks go back. `ElecPriceFixed` now warns about
  slots without a window. If your windows have a `duration`, replace it by an `end_time`.
- **Price source that does not answer.** `ElecPriceEnergyCharts`, `ElecPriceSMARD`,
  `ElecPriceResidualLoad` and `FeedInTariffEnergyCharts` wait 15 minutes after a timeout before
  they request again, and plan with the prices they have. Before, every run waited for minutes.
- **REST API during the price extrapolation.** The Akkudoktor and Tibber price providers no longer
  block other requests while they extrapolate, nor does `ElecPriceResidualLoad` on its first run.
- **Residual-load model during the monthly training.** The model of the previous month stays in use
  until the new one is complete.
- **Electricity prices with gaps from Energy-Charts.** Slots without a published price are left
  out, so one day without prices no longer stops the whole update and the planning. Seen for the
  bidding zone `HR`
  ([#1829](https://github.com/Akkudoktor-EOS/EOS/issues/1829)).

- **Imported times without an offset.** Times in the import files and in `import_json` of the
  import providers are local times of the location, as with the import endpoints. Before, they
  were local times of the host, usually UTC in a container.
- **Import without a known key.** Imported predictions and measurements of which no key is known are
  an error that names the allowed keys; the endpoints answer 400. Before, they were ignored without
  a message, as was the example for `feedintariff.feedintariffimport.import_json`, which had a
  misspelled key.
- **EOSdash, configuration.** Single values and JSON texts are saved only if they still have the value
  the page shows, so a page that is out of date no longer changes another plane or removes a new
  battery. The name of a device can no longer inject a script. New entries with a dot or a slash in the
  name are refused, because EOSdash cannot edit their fields.
- **EOSdash without EOS.** Plan, prediction and configuration show a message instead of nothing while
  EOS does not answer, also if it is unknown whether a change was saved.
- **EOSdash, plan.** The table shows the times of the location like the chart, not of the host.
- **EOSdash, profiles and import.** "Save as" no longer replaces an existing profile. The import of a
  configuration file tells that it keeps settings that are not in the file and has no passwords.

## 0.4.2

### Features

- **Forecast overview.** `GET /v1/prediction/overview` answers in one read-only call with what a
  forecast page needs: the forecasts of PV, load, price and weather, the measurements next to them,
  how far the forecasts were off on the past days, and the plan of the latest optimization for the
  batteries and heat sources. `past_days` (1 to 14, default 7) and `future_days` (1 to 7,
  default 3) set the window. All names come from the configuration. A section without data is
  `null`, and `notes` say why. The Forecasts page of the Home Assistant integration
  EOS Energiezentrale uses it. [#1746](https://github.com/Akkudoktor-EOS/EOS/pull/1746)
- **Setup checks in the server.** `GET /v1/config/readiness` reports what EOS still needs before
  it can predict and optimize, by area (location, horizons, PV, weather, prices, load, devices,
  measurements, Home Assistant); `ready` is true when no area has anything left to do. Advice
  for optional settings, such as a missing feed-in tariff, comes as `hints` and does not count
  against `ready`. The setup wizard of EOSdash shows this result instead of checking
  the configuration itself, so clients of the REST API and of the Home Assistant add-on get the
  same checks. Whether EOS runs as a Home Assistant add-on is now decided by the server, not by
  EOSdash.
- **Change configuration values only if unchanged since read.** `GET /v1/config/{path}` answers
  an `ETag`. `PUT /v1/config/{path}` with that tag as `If-Match` answers 412 and changes nothing
  if the value was changed since it was read. EOSdash uses it, so it no longer removes devices,
  PV planes, list items or time windows that were added elsewhere after the page was shown.
- **Network discovery.** EOS announces itself via mDNS/DNS-SD as `_akkudoktor-eos._tcp`, so
  Home Assistant and other clients find it without a configured address. The TXT record holds
  the EOS version, the API path, the EOSdash port and a random instance id that survives
  restarts. EOS follows address changes and retries until the network is up. A server that
  listens on a loopback address only is not announced. In Docker the announcement only reaches
  the local network with the host network. New settings
  `server.mdns_enabled` (default `true`) and `server.mdns_host`. New dependency `zeroconf`.
- **PV charge limit under an export limit.** With `adapter_supports_pv_charge_limit` the plan sets
  the power a battery takes from PV surplus per time slot (`pv_charge_limit_w` of the instructions).
  PV is fed in up to `export_limit_w` first and the battery stores the rest. Off by default.
  [OHMRAKEL42 documentation](docs/akkudoktoreos/optimohmrakel42.md),
  [#1636](https://github.com/Akkudoktor-EOS/EOS/issues/1636)

### Planning and control

- Without a feed-in tariff provider (`feedintariff.provider` is not set) the planning no longer
  stops with `Missing or invalid feed-in tariff within the control horizon`. It plans with a
  feed-in tariff of 0, like `FeedInTariffFixed` without time windows, and logs a warning once. A
  provider that is set and delivers no values still stops the planning.
- A single efficiency adjustment on `generic-lfp`, `generic-ev` or `generic-hybrid` now
  calibrates the curve at the configured maximum power. Part-load estimates may change.
  Set `scale_efficiency_curves` to false in a custom profile to keep a constant value.
- Electric vehicles without a selected battery profile use `generic-ev` instead of `generic-lfp`.
  Its AC charging curve includes the on-board charger and depends on input watts across battery
  sizes.
- The packaged `generic-hybrid` profile now counts 13 W during idle slots without PV.
  Set `standby_power_w` to zero in a custom profile if the load forecast includes it.

### Forecasts and measurements

- **Adapters.** The Home Assistant and Node-RED adapters wait for their requests in a worker
  thread, so the REST API and EOSdash keep answering while Home Assistant or Node-RED is slow. An
  unreachable Home Assistant, one that refuses or cannot be connected, is asked once per stage of
  a run instead of once per entity, with one error in the log; an entity that does not answer in
  time or whose connection breaks is still skipped on its own. The measurement file is written in
  a worker thread as well, one save at a time. The Home Assistant adapter registers its meter
  entities as measurement keys through the configuration, also while Home Assistant is not
  reachable, and the configuration reuses the list of Home Assistant entities for 60 seconds
  instead of requesting all states on every read. Node-RED may answer the data acquisition with
  any text.
- The local PV forecast converts the PV meter readings once for its calibration and its snow
  model instead of once for each.

### Configuration

- The migration of a configuration file no longer stops when a device or thermal zone is stored
  under another key than its `device_id` (`zone_id`), e.g. a battery `"Sungrow SBR096"` with the
  `device_id` `"battery1"`. Before, EOS kept the file and did not plan. The entry moves to the key
  of its id and the log names it, because other settings, e.g. `battery_id` of an inverter, refer
  to the id. Home Assistant config paths with the old key follow. Two entries with the same id
  still stop the migration, and the message names both.

### REST API and EOSdash

- EOSdash adds and deletes a device or PV plane without removing entries that were added
  elsewhere after the page was shown, e.g. in another tab, the wizard or by REST. A PV plane is
  deleted only if it is still the one shown at that position.
- The EOSdash list, map and time window forms change nothing if the value was changed elsewhere
  after the page was shown, and show it as it is instead of overwriting it.
- EOS no longer logs a traceback for a client error (4xx), for example an invalid parameter, an
  invalid JSON body or an unknown provider. It still logs one for an error of EOS (5xx).
- The routes under `/v1/admin/cache` and `/v1/admin/database` answer 500 instead of 400 when EOS
  fails, for example when the disk is full.
- `/v1/measurement/battery-capacity/{battery_id}`, `/v1/measurement/samples`,
  `/v1/measurement/energy`, `/v1/measurement/household`, `/v1/prediction/pv-adaptive/samples` and
  `/v1/resource/status` name the problem in the `title` of an error answer. Before, each of them
  answered an error that the route itself reported with the title `HTTP Error`.
- `PUT /v1/resource/status` and `GET /pvforecast` answer 500 when EOS fails. `PUT /v1/config` and
  `PUT /v1/config/{path}` answer 500 when an unexpected exception occurs. Before,
  `PUT /v1/resource/status` and the two configuration routes answered 400 for every exception.
  `GET /pvforecast` answered 404 when EOS could not read the forecast.
- `POST /gesamtlast` answers 400 when an item of `measured_data` has no `time` or no `Last`. Before,
  it answered 404.

### Upgrading

These changes of the behavior can need an adjustment of a configuration, a client or an
automation.

- **Planning.** Plans of existing installations change:
  - A vehicle without `battery_profile` uses `generic-ev` instead of `generic-lfp`. Select
    `generic-lfp` to keep the former curve.
  - An inverter with the packaged `generic-hybrid` profile counts 13 W in idle slots without PV.
    Set `standby_power_w` to zero in a custom profile if the load forecast already includes it.
    Inverters migrated from settings before profiles use `legacy-flat` and add no standby.
  - A single efficiency value on `generic-lfp`, `generic-ev` or `generic-hybrid` is calibrated at
    the configured maximum power. Set `scale_efficiency_curves` to false in a custom profile to
    keep a constant value.
- **Configuration.** A device or thermal zone stored under another key than its id moves to the
  key of its id. REST calls and automations that address it by the old key, e.g.
  `/v1/config/devices/batteries/<old key>`, have to use the id.
- **REST clients.** Some routes answer 500 instead of 400 when EOS fails, and `POST /gesamtlast`
  answers 400 instead of 404 for an item without `time` or `Last` (see "REST API and EOSdash").
  Check clients that react to the status code of these routes.
- **Network.** EOS announces itself on the local network via mDNS by default. Set
  `server.mdns_enabled` to false to turn this off.

## 0.4.1

- **Removed devices stay removed.** Devices left out of a group set with
  `PUT /v1/config/devices/<group>` no longer come back with the next configuration update. The same
  applies to other groups, e.g. `thermal/zones`, `measurement/channels` and
  `optimization/penalties`. EOS refuses to remove a zone or channel that other settings need.
  A former `max_grid_import_power_w` of a removed or replaced inverter stays as
  `devices.grid_connection.import_limit_w`.

### Planning and control

- **Battery limits.** Discharge limits still apply when only charging is inhibited, e.g. in
  frost. Charge levels below `min_charge_power_w` are not planned. Energy above the operating
  ceiling is used, and a battery below its minimum no longer lowers the value of the others. The
  mandatory hold of a full charge no longer stops the planning. The planning
  respects what a battery profile says about values outside its range and about interpolation.
- **Forecast tail.** The import limit, charge levels and discharge ceilings also apply after the
  control horizon. The tail ends before negative PV or load forecasts.
- **Appliances and vehicles.** The OFF instruction is sent at the actual end of a run, and the gap
  to the next cycle counts from there. `min_soc_max_duration_h` counts from the planning time.
  Cycles whose numbers have a gap keep their windows.
- **Heat.** Heat pumps without a minimum modulation map heat. Each source keeps its own shortfall
  prices, and thermal plans can have more than 384 slots.
- **Device ids.** Ids containing `@` keep their own Node-RED values. EOS stops the planning if the
  results of two devices would have the same name.

### Forecasts and measurements

- **Prices.** Quarter-hour fees apply to hourly market prices, so hourly sources now give four
  values per hour for `elecprice_marketprice_wh` and `feed_in_tariff_wh`. Forecasts start directly
  after the last published price. Prices of a former bidding zone or SMARD series are dropped,
  and `FeedInTariffSMARD` uses the SMARD settings of its zone. Mirrored feed-in prices and
  dvhub.online follow a change of the bidding zone at once. Intervals without a price at
  dvhub.online, also withdrawn ones, stay missing, and hourly Tibber feed-in prices are rejected.
- **Weather and PV.** The units of the Open-Meteo pressure and wind speed and of the PVLib wind
  speed are correct. A changed resolution replaces the former PV values, also for
  `PVForecastHomeAssistant`. A forced update of a single PV provider also works if another provider
  is configured.
- **Local PV forecast by default.** `PVForecastAkkudoktor` calculates the forecast inside EOS from
  Open-Meteo weather with pvlib (`pvforecast.akkudoktor.backend = "local"`). The online service
  api.akkudoktor.net/forecast is overloaded and rejects azimuth 0, so it is only used with the
  explicit setting `"remote"`, which logs a warning. Saved configuration files hold no `backend`
  entry for the default, so existing installations switch to the local forecast with the update.
- **Import.** `FeedInTariffImport` reads its import file. Clearing a fixed schedule ends the
  former price, tariff or fee.
- **Measurements and database.** Invalid device readings are ignored, and valid ones count for a
  full hour. The database keeps the whole retention period and values written during a vacuum.
  Failed saves are reported and keep the previous file. `date_time` cannot be deleted as a value.
- **Sensors of heat sources and zones.** The measurement keys of `devices.heat_sources` and
  `thermal.zones` are listed by `GET /v1/measurement/keys`, and `PUT /v1/measurement/value` accepts
  them instead of answering 404 ([#1690](https://github.com/Akkudoktor-EOS/EOS/issues/1690)).
- Provider requests no longer block the server and are cached independently of stored forecasts.

### Configuration

- Empty time windows, database jobs switched off with `null` and long durations survive saving. A
  failed save keeps the old file.
- Reverting to a backup also restores default values and removes devices the backup does not hold,
  also after the configuration file was saved or edited.
- **Local times.** Times without a UTC offset in REST requests for measurements, predictions and
  heat source blocks and in vehicle, appliance and heat source settings are local times of the configured location, not of the host. When a backup or an
  older configuration file is loaded, its own location counts. Without a time zone for the
  location, they are UTC. A heat source block must end after its start.
- **Durations.** A text that is not understood completely, e.g. `1 hour foo`, is refused instead of
  shortened, and `1 hour 30 min` is 90 minutes. Such a value in a configuration has to be corrected.
- A latitude or longitude of 0 is a valid location.
- `ems.startup_delay` is respected.
- A directory in `EOS_CONFIG_DIR` that does not exist is created for a new configuration file, if
  the path is absolute.

### REST API and EOSdash

- `POST /v1/prediction/update` answers with 503 if a provider fails. Updating one provider no
  longer updates the others and the adapters.
- `/strompreis`, `/pvforecast`, `/gesamtlast` and `/gesamtlast_simple` no longer change the
  configuration and always return 48 hourly values, also when the clock is changed. `/strompreis`
  includes the configured fees, a fixed schedule for all 48 hours. `/gesamtlast` stores measurements only if `gesamtlast_emr` is a
  configured measurement key.
- `POST /v1/admin/cache/load` loads the cache instead of saving it, and
  `POST /v1/admin/database/save` reports measurements that could not be saved.
- `GET /v1/logging/log` filters by `level`, `contains`, `from_time` and `to_time` instead of
  returning nothing, and `tail=true` returns the newest matching entries. The `regex` filter is
  removed: it never returned entries, and a user-supplied pattern could keep a server thread busy
  for minutes; use `contains` ([#1602](https://github.com/Akkudoktor-EOS/EOS/issues/1602)).
- `GET /v1/health` reports no last run (`null`) before the first one, instead of the current time.
- `GET /v1/energy-management/optimization/solution/GENETIC` and the answer of `POST /v1/optimize`
  set `start_solution_datetime` to the start of the plan, with the offset of the configured time
  zone. `start_hour` is the hour of that time, not of the UTC time stamps of `GET /v1/health`
  ([#1691](https://github.com/Akkudoktor-EOS/EOS/issues/1691)).
- `GET /v1/prediction/dataframe` answers 400 for an invalid time or interval.
- `GET /v1/logging/log` answers 404 if the log file is missing.
- The search of the EOSdash configuration page works.
- The cache actions **Clear all** and **Clear expired** on the EOSdash Admin page show their
  result.
- `POST /v1/admin/server/shutdown` and `/restart` no longer log "Task exception was never
  retrieved" with a traceback. EOS now ends on its own signal like on `SIGTERM`, running its
  normal shutdown. Started directly on Linux or macOS, the exit status is that of `SIGTERM`
  (143) instead of 0; in the Docker image and on Windows it stays 0.
- The Home Assistant templates for the state of charge become unavailable without a reading,
  instead of reporting 0% or 100%.
- The EOSdash plan shows both hours when daylight saving time ends and works without presence
  history.
- EOSdash shows the plan in UTC when no location is configured, like the backend, instead of
  Europe/Berlin.
- The EOSdash plan shows the charging icon for a battery that charges from the grid
  (`FORCED_CHARGE`); it waited for a mode `CHARGE` the optimizer never sends.
- The EOSdash plan page logs its requests at debug level instead of printing them to standard
  output.

### Security

- Logs and error messages no longer contain provider credentials.
- EOSdash no longer shows submitted secrets to other visitors, runs no actions for links, keeps
  ingress paths per visitor and exports only into its export directory.
- EOS and EOSdash do not start as root if they cannot switch to the configured user.

### Upgrading

These changes of the behavior can need an adjustment of a configuration, a client or an
automation.

- **Configuration.**
  - A duration EOS does not understand completely, e.g. `1 hour foo`, is refused instead of
    shortened. Correct such a value in the configuration before the upgrade, otherwise EOS
    refuses it.
  - `PUT` of a group, e.g. `/v1/config/devices/batteries`, `thermal/zones` or
    `measurement/channels`, replaces the whole group. Send all entries that should stay, not only
    the changed one. A zone or channel other settings need can no longer be removed.
- **Times without an offset** in REST requests and in vehicle, appliance and heat source settings
  are local times of the configured location, no longer of the EOS host (UTC without a time zone
  of the location). This changes instants where the time zone of the EOS host differs from the
  location's, e.g. EOS in a container in UTC for a location in Berlin. Send times with an offset,
  or check such settings after the upgrade.
- **REST clients.**
  - `GET /v1/logging/log` no longer knows `regex`. A request that still sends it gets the entries
    without this filter; use `contains`.
  - `GET /v1/health` returns `last_run_datetime: null` before the first energy management run.
    Clients have to accept `null`.
  - Hourly market price sources give four values per hour for `elecprice_marketprice_wh` and
    `feed_in_tariff_wh`, because quarter-hour fees apply (import providers keep their values).
    These are prices per Wh: a client that expects one value per hour should check the
    timestamps and average per hour, or read hourly means with `GET /v1/prediction/list`.
  - `/strompreis` includes the configured fees. `/gesamtlast` no longer sets the load provider,
    `loadakkudoktor_year_energy_kwh`, `load_emr_keys` or `prediction.hours`, and ignores `hours`.
    Configure the load provider and the measurement keys in the configuration.
- **Node-RED.** For a device id containing `@`, e.g. `battery@roof`, the keys contain the whole id
  (`battery@roof_op_mode`) instead of the part before `@` (`battery_op_mode`). Adjust flows that
  use such ids.
- **Planning.** The changes listed under "Planning and control" change plans: e.g. charge levels
  below `min_charge_power_w` are no longer planned, and energy above the operating ceiling is used.
  Automations that depend on a former plan should be checked.

## 0.4.0

**OHMRAKEL42 ran 37× and 7.7× faster in two planning benchmarks.**

| 24-hour optimization | GENETIC (0.4.0rc3) | OHMRAKEL42 | Speedup |
| --- | ---: | ---: | ---: |
| PV and home battery | 47.6 s | 1.29 s | 37× |
| PV, home battery and electric vehicle | 64.8 s | 8.46 s | 7.7× |

The benchmark measured the full `POST /v1/optimize` response in-process on the same
Intel Core i9-12900H core. Both versions received the same synthetic forecasts and used
96 quarter-hour slots. Times are medians of four runs after one warm-up run. GENETIC
used 300 individuals, 400 generations and one worker.

### Planning and control

- **New optimization algorithm for electricity and heat.** OHMRAKEL42 plans batteries,
  electric vehicles, appliances and heat pumps together. It improves the schedule one
  device at a time against the cost of the whole system. This supports nonlinear device
  behavior such as load-dependent inverter efficiency. Heat optimization uses a linear
  subproblem. [OHMRAKEL42 documentation](docs/akkudoktoreos/optimohmrakel42.md)
- **Quarter-hour prices and direct marketing.** EOS supports 15-minute planning, dynamic
  prices and feed-in tariffs, and scheduled battery exports when direct marketing is enabled.
- **More control over batteries and appliances.** An optional battery reserve keeps energy
  available for unplanned consumption. An external counter can confirm completion of a
  periodic full charge. Planned appliance cycles can start when their first slot is already
  in progress if the full cycle still fits.
  [#1630](https://github.com/Akkudoktor-EOS/EOS/pull/1630),
  [#1554](https://github.com/Akkudoktor-EOS/EOS/pull/1554),
  [#1639](https://github.com/Akkudoktor-EOS/EOS/pull/1639)

### Forecasts and setup

- **Local PV forecasts** adapt to measured production and can account for snow on the modules.
  Snow coverage confirmed by measurements persists through brief dips in modeled snow depth.
  The DE-LU electricity price forecast covers days D+2 to D+5 and can show uncertainty after
  enough forecast errors have been recorded. Model v3 uses the price level of normal hours
  to anchor forecasts for normal hours.
  [Forecast documentation](docs/akkudoktoreos/prediction.md),
  [#1657](https://github.com/Akkudoktor-EOS/EOS/pull/1657)
- **Optional heat-pump defrosting costs** account for the expected additional electricity in
  cold, humid weather. [#1615](https://github.com/Akkudoktor-EOS/EOS/pull/1615)
- **Device profiles and EOSdash setup** make limits and efficiencies configurable and add
  device timelines and a profile editor. Measurement APIs report data quality and coverage.
  Configuration API responses mask stored secrets.
  [#1628](https://github.com/Akkudoktor-EOS/EOS/pull/1628)
- **Home Assistant and EOSdash reliability.** The Home Assistant adapter skips unavailable
  measurements. EOS shuts down the EOSdash process it started when EOS stops or restarts.
  [#1650](https://github.com/Akkudoktor-EOS/EOS/pull/1650),
  [#1659](https://github.com/Akkudoktor-EOS/EOS/pull/1659)

### Upgrading

- EOS migrates supported GENETIC and GENETIC0 settings to `optimization`. The existing
  optimization endpoints remain available during their deprecation period.
  [Migration details](#ohmrakel42-cutover)
- Keep the `ElecFee` consumption fees at zero with Tibber. Its `total` electricity price
  already includes taxes and grid charges. Price history is refilled after the upgrade.
  Tibber requests seven days of quarter-hour prices and Akkudoktor requests 35 days.
  [#1619](https://github.com/Akkudoktor-EOS/EOS/pull/1619)
- The DE-LU electricity price forecast retrains saved monthly models once after the
  scikit-learn upgrade. [#1625](https://github.com/Akkudoktor-EOS/EOS/pull/1625)

## 0.4.0rc7

### Fixed

- The local PV forecast keeps snow coverage that measured production confirmed when the
  modelled ground snow depth dips below `snow_threshold_depth_cm` for a few hours. Before, one
  such row cleared the modules in the forecast until the next daylight measurement
  ([#1607](https://github.com/Akkudoktor-EOS/EOS/issues/1607)).
- The Home Assistant adapter skips a measurement entity that is `unavailable`, `unknown` or `none`
  instead of logging an error on every run. This applies to device measurements and the load, grid
  export, grid import and PV production energy meter readings. Other non-numeric states are still
  reported as errors.
  [#1650](https://github.com/Akkudoktor-EOS/EOS/pull/1650)
- EOS stops the EOSdash process it started when EOS shuts down or restarts. Before, EOSdash
  kept running without its parent on the dashboard port, and after a restart the new EOSdash
  waited up to 120 seconds for the port.
  [#1659](https://github.com/Akkudoktor-EOS/EOS/pull/1659)

## 0.4.0rc6

### Fixed

- OHMRAKEL42 lets a home appliance cycle start at the planning time within the first slot when
  its windows, earliest start and deadline allow the full run from then on. Before, a cycle
  planned for the next slot was moved to a later slot by every following run, which plans a
  little after its slot began, and the built-in adapters never dispatched it. A start within the
  first two minutes of the slot counts as a start at the slot start. A daily cycle that
  no longer fits today's open window is reported (`appliance_cycles_reduced`) also when the
  next day's run is planned; before, it was dropped without a warning.
  [#1639](https://github.com/Akkudoktor-EOS/EOS/pull/1639)

## 0.4.0rc5

### Added

- **Battery reserve for unplanned consumption.** A stationary battery can keep
  `reserve_soc_percentage` within `reserve_soc_time_windows` (default 06:00-22:00 local time;
  the reserve is off by default). OHMRAKEL42 reaches the reserve by each window start, charged
  from PV or in the cheapest grid slots, and stops planned discharge, export and peak shaving
  at the reserve. The battery still covers unplanned consumption down to its minimum SoC.
  `optimization.penalties.battery_reserve_miss` prices a missed reserve.
  [#1630](https://github.com/Akkudoktor-EOS/EOS/pull/1630)
- **External completion of the periodic full charge.** With `full_charge_completion:
  measurement`, a script that talks to the battery management system confirms the full charge
  by incrementing the measurement `<device_id>-full-charge-completed`. Until then EOS holds the
  battery full, at most `full_charge_max_hold_hours` (default 12 h). `full_charge_hold_hours`
  lets the plan place charging and holding in cheap hours or under PV.
  [#1554](https://github.com/Akkudoktor-EOS/EOS/pull/1554)

### Fixed

- Configuration responses of the REST API mask secrets such as tokens, API keys and passwords
  as `***`. A masked value written back leaves the stored secret unchanged.
  [#1628](https://github.com/Akkudoktor-EOS/EOS/pull/1628)
- ClearOutside forecasts are read in the location's time zone.
  [#1606](https://github.com/Akkudoktor-EOS/EOS/pull/1606)
- A battery that shaves peaks stays within the grid import limit when it charges with an
  efficiency curve, and appliance deadlines compare correctly across daylight saving time
  changes. [#1631](https://github.com/Akkudoktor-EOS/EOS/pull/1631)

### Dependencies

- python-fasthtml 0.15.2. EOSdash keeps htmx 2.
  [#1632](https://github.com/Akkudoktor-EOS/EOS/pull/1632)
- pandas 3.1.1, pydantic 2.14.4, pydantic-settings 2.16.3 (symlinks that lead out of a
  configured secrets directory are skipped), commitizen 4.19.4 and pytest 9.2.0.
  [#1633](https://github.com/Akkudoktor-EOS/EOS/pull/1633)
- scikit-learn 1.9.1 for the DE-LU electricity price forecast. The forecast changes slightly
  with equal accuracy. Saved monthly models of the previous version cannot be read and are
  retrained once after the upgrade. [#1625](https://github.com/Akkudoktor-EOS/EOS/pull/1625)
- babel 2.19.0, mdit-py-plugins 0.7.0 and platformdirs 4.14.9.

## 0.4.0rc4

**OHMRAKEL42 is up to 37 times as fast as GENETIC in the benchmark.**

| 24-hour optimization | GENETIC (0.4.0rc3) | OHMRAKEL42 | Speedup |
| --- | ---: | ---: | ---: |
| PV and home battery | 47.6 s | 1.29 s | 37× |
| PV, home battery and electric vehicle | 64.8 s | 8.46 s | 7.7× |

The benchmark measured the full `POST /v1/optimize` response in-process on the same Intel Core
i9-12900H core for both versions. Both received the same synthetic forecasts and calculated 96
quarter-hour control slots. Times are medians of four runs after one warm-up run. GENETIC used
300 individuals, 400 generations and one worker.

### Highlights since 0.3.0

- **A new optimization algorithm for electricity and heat.** OHMRAKEL42 optimizes batteries,
  electric vehicles, appliances and heat pumps together. More devices, deadlines, tariffs and
  power limits increase the number of possible schedules. The algorithm improves the schedule
  one device at a time and evaluates each change against the cost of the whole system. It can
  account for nonlinear characteristics such as load-dependent inverter efficiency. Heat
  optimization remains a linear subproblem. [OHMRAKEL42](docs/akkudoktoreos/optimohmrakel42.md)
- **Quarter-hour prices and direct marketing.** EOS supports 15-minute optimization, dynamic
  prices and feed-in tariffs, and scheduled battery exports when direct marketing is enabled.
- **More PV and electricity price forecasts.** EOS can calculate PV production locally and
  adapt forecasts to measured production. Its local Akkudoktor PV forecast can optionally
  account for snow on the modules. The weather-based DE-LU price forecast covers days D+2 to
  D+5 and can report uncertainty once enough forecast errors are available. Model v3 uses the
  price level of normal hours to anchor forecasts for normal hours.
  [Forecasts](docs/akkudoktoreos/prediction.md)
- **Optional heat-pump defrosting costs.** The heat optimization can account for the expected
  additional electricity for defrosting in cold, humid weather.
- **Profiles and a clearer dashboard.** Battery and inverter profiles describe limits and
  efficiencies. EOSdash offers a guided setup, a timeline by device and a profile editor.
  Measurement APIs report data quality and coverage.

### Electricity prices and fees after upgrading

- Configured `ElecFee` fees now apply to Tibber electricity prices and the Tibber,
  Akkudoktor and dvhub.online feed-in tariffs. Tibber's `total` price already includes taxes
  and grid charges. Keep all `ElecFee` consumption fees at zero when using Tibber.
- The price providers refill the history used for forecasting after the upgrade. Tibber
  retrieves seven days of quarter-hour prices and Akkudoktor requests 35 days.
  [#1619](https://github.com/Akkudoktor-EOS/EOS/pull/1619)

### OHMRAKEL42 cutover

- OHMRAKEL42 is the sole planner for batteries, vehicles, appliances and heat pumps.
  Periodic runs and existing optimization endpoints use it. Startup migrates planning
  settings from the selected GENETIC or GENETIC0 section into `optimization`.
- The migration keeps all device settings of 0.4.0rc3: the efficiencies, the efficiency
  curve and `ac_charge_limits_total_charge` move to `profile_adjustment`. An AC to DC
  efficiency of 0 still locks AC charging, whatever `max_ac_charge_power_w` is. Batteries
  use the profile `legacy-flat`, which has no limits of its own. The lowest
  `max_grid_import_power_w` of PR #1531 becomes `devices/grid_connection/import_limit_w`.
- If a device can not be migrated, e.g. because of an import limit of 0, nothing is
  migrated and the file is kept. EOS then starts, but it does not plan and saves nothing
  until the file is corrected. If only the migrated file can not be written, EOS uses its
  settings.
- The REST API and the environment variables accept the device fields of 0.4.0rc3 and the
  planning fields of `optimization/genetic`. A value that can not be converted
  unambiguously is refused, e.g. with status 400, and changes nothing. This includes a
  device with its own profile or limits, which the former fields can not express, and an
  import limit above the current one.
- `grid_export_rates: []`, which disables the grid export of a battery, is saved.
- POST /v1/optimize keeps its configured-device interface. POST /optimize continues
  to accept hourly requests during its deprecation period.
- The GENETIC and GENETIC0 solution URLs return stored OHMRAKEL42 results in their
  historical response formats. GENETIC0 also serves the latest hourly `POST /optimize`
  result until a newer configuration-based plan is published. A plan that the requested
  format cannot represent returns HTTP 409. The native solution retains device-level controls.
- The historical PDF URLs serve OHMRAKEL42 summaries during their deprecation
  period. Their removal version is pending.
- Battery adapters use binary discharge by default. A capable adapter can opt in to
  staged discharge per battery.
- The compiled optimizer functions cached on disk are no longer reused after a change in
  another source file. Before, EOS could plan with outdated code after an update if the
  cache was kept, e.g. with `NUMBA_CACHE_DIR` on a persistent volume.
- A home appliance whose cycles do not fit its windows, deadline and the horizon no longer
  cancels the whole plan. EOS plans as many of its cycles as fit or leaves it out, and keeps a
  run in progress. The warnings `appliance_not_planned` and `appliance_cycles_reduced` of the
  solution name it. `POST /v1/optimize` still answers with 503 and the cause, as its response
  has no warnings.
- EOS repeats fewer cycles of home appliances: a cycle that the completed runs may already
  have served is not planned, as far as the reports and windows tell. Repeated runs are
  still possible, see the known limits in the documentation of the home appliance. Above
  8 cycles per appliance or 10 home appliances, a stricter rule applies and the warning
  `appliance_rule_strict` names the appliance.
- An invalid count of completed cycles no longer counts as 0. EOS uses the last valid count
  of the day, or takes all cycles as completed if the count is too high. Without a valid
  count, only a run in progress of this appliance is planned. The warning
  `appliance_count_invalid` names the appliance. The other devices are still planned, except by
  `POST /v1/optimize`, which answers with 503. 0.4.0rc3 makes no new plan in this case and answers
  `POST /v1/optimize` with 503 as well; the development version counted such a value as 0. The
  deprecated `POST /optimize` does not read the count.
- If several starts of a home appliance are reported since the last `0`, the newest start is
  the run in progress, for DAILY appliances as well. Before, it was the start reported last.
  Ambiguous overlapping runs of a ONCE appliance all count, so a cycle is left out rather than
  repeated. The same applies to a completed run without a reported start that may have begun on
  the day before. A run of a ONCE appliance that ends exactly at midnight counts for the new
  day. Reporting a count of `0` each morning avoids most of these left out cycles.
- Time windows, the planning of home appliances and their completed cycles use the right day
  in time zones that skip midnight at a time change, e.g. America/Santiago and America/Havana.
  A window could open on the wrong day, and a cycle could run twice. Time zones that do not
  change the clock at midnight are not affected.
- Optimization works in the Docker image again. It failed on every run because the cache of
  the compiled functions was not writable after EOS switched to the user `eos`. The server
  now keeps it in the folder `numba` of its cache folder; `NUMBA_CACHE_DIR` still takes
  precedence. If no folder is writable or a cache file is damaged, EOS logs a warning and
  compiles the functions again.
- Electric vehicles have an optional earliest charge start (`charge_start_datetime`),
  e.g. for a vehicle that is not plugged in yet.
- Electric vehicles have optional value steps (`soc_value_steps`): energy above
  `min_soc_percentage` gets a value, so the vehicle also charges beyond its target where
  that is cheap, up to `max_soc_percentage`.
- Batteries have an optional peak shaving (`adapter_supports_peak_shaving`). With a grid
  import limit, a battery the plan holds still covers the import above the limit, and its
  grid charging is cut to the limit. Its instructions then carry the limit in the new optional
  `peak_shaving_threshold_w`, also for Home Assistant and Node-RED. Without it nothing
  changes.
- Batteries and electric vehicles have an optional `charge_power_step_w`. With a grid import
  limit, the plan can then charge with every multiple of it that fits the limit, between the
  smallest and the largest positive charge rate. Without it nothing changes.
- An empty SoC range of a battery is an error now. It was replaced by the technical bounds
  of the battery profile, so the plan could discharge the battery below its configured
  minimum. Now the run ends without a new plan and names the battery and the conflict.
  The plan and solution of the last successful run stay available and the adapters send no
  new command for the failed run. Clients can check `generated_at` for freshness. The last
  plan expires at `valid_until`, its exclusive horizon end.
- Electric vehicles are never charged above their maximum SoC. A minimum above the maximum
  or a range below the technical bounds of the profile is an error now, and the run ends
  without a new plan.
- A value that is refused with 400 for a single configuration path is not used any more.
- The former search settings and the algorithm are accepted and checked in all sources as
  in 0.4.0rc3, but have no effect. EOS logs once per setting that it is ignored.
- Reading the algorithm returns `OHMRAKEL42`. Old single-field paths for planning and
  device settings with a current equivalent return the active value. Old search settings
  such as `genetic/seed` have no current value and return HTTP 400 when read.
- An inverter that its profile derates to zero power is planned with 0 W and the warning
  `inverter_no_power`. It was planned with its power at 45 °C.
- The solution column `genetic_battery_grid_export_allowed_factor` holds the planned export
  level, e.g. 0.5, instead of 1. A Home Assistant entity that publishes it shows the level.
- `POST /v1/optimize` builds and checks its response before the plan is published. If that
  fails, it answers with 503, and the last plan stays. The plan was published before.

### Before upgrading

Back up the configuration and stored data. EOS now uses device IDs in configuration paths.
Check those IDs in Home Assistant automations, Node-RED flows and custom scripts, then verify
the profile adjustments, tariff units, battery measurements and device instructions in a
completed plan. See the [upgrade guide](docs/akkudoktoreos/upgrade-ohmrakel42.md).

### Added

#### Energy planning

- Planning at 15- or 60-minute intervals, timestamp-aligned reuse of
  previous plans, explicitly enabled battery export, EV deadlines and flexible consumers.
- Forecast continuation and AUTO/FIXED valuation of energy left in the battery, separate
  from battery wear costs. Continuation helps choose the plan; it does not add commands
  beyond the configured control horizon.
- Optional `ems.notify_url`: EOS sends an HTTP POST with a small JSON event after every
  completed optimization, so a client can fetch the new plan right away instead of polling.
- Configuration-driven `POST /v1/optimize` and a PDF report of the latest stored plan.
- Optional periodic full charge of a stationary battery, e.g. to recalibrate an LFP
  battery: `full_charge_soc_percentage` and `full_charge_allow_grid` of the battery, and the
  interval and detection threshold from the battery profile or its `profile_adjustment`
  (`full_charge_interval_days`, unset = off; `full_charge_detect_percentage`). The last full
  charge is taken from the measured state of charge.
- Time windows (e.g. for flexible loads and fixed prices) accept `month` (1–12) and an explicit
  `end_time`. A wall-clock `end_time` stays correct across DST changes, unlike a fixed `duration`,
  which becomes optional.

#### Devices

- Battery profiles: a profile describes a battery model, with charge and discharge limit maps
  over temperature and state of charge, efficiency curves over the C-rate, technical SoC bounds,
  hard temperature cutoffs and, for a model, its nominal capacity and power limits. A battery or
  electric vehicle selects it by `battery_profile` (default: the packaged `generic-lfp`) and
  sets the differences of the installed unit in `profile_adjustment` (capacity, power limits of
  the installation, periodic full charge). The effective values are resolved at the measured
  temperature, SoC and power and shown as `effective_*` fields. OHMRAKEL42 simulates the battery
  with the limits and efficiencies of the profile over the SoC.
- Inverter profiles: nominal AC power, DC→AC and AC→DC efficiency curves over the load, the AC
  charge power limit of the model and an optional power derating over the ambient temperature
  (measurement key `<device_id>-temperature-degc`). An inverter selects it by `inverter_profile`
  (default: the packaged `generic-hybrid`) and sets `nominal_power_w`, `max_power_w` and
  `max_ac_charge_power_w` in `profile_adjustment`; an AC charge limit of 0 disables AC charging.
  The simulation uses the load-dependent efficiency of the profile.
- User profiles are stored in the user data directory and override packaged profiles of the
  same name. The REST API `/v1/profile` lists, reads (document and JSON schema), saves and
  deletes profiles; saved profiles apply at once.
- A missing, unreadable or invalid profile never cancels an optimization run: the packaged
  generic profile, and the former defaults if that is not usable either, are used and an error
  is logged.

#### Predictions and providers

- Electricity price provider `ElecPriceTibber`.
- Feed-in tariff providers: `FeedInTariffEnergyCharts` (day-ahead market price, extended by an
  ETS forecast beyond the published period), `FeedInTariffSMARD`, `FeedInTariffAkkudoktor`,
  `FeedInTariffTibber` and `FeedInTariffDvhubOnline`.
- Electricity fee framework (`elecfee`) with the providers `ElecFeeFixed` and `ElecFeeImport`:
  fees per Wh and percentage surcharges (e.g. grid fees, VAT) on consumed energy, and deductions
  from the feed-in tariff. It replaces the former `elecprice.charges_kwh` / `vat_rate` fields.
- PV forecast providers giving operators more forecast sources to choose from in addition to
  Akkudoktor, VRM and Import:
  - `PVForecastPVLib` — forecast from a pvlib system model and the EOS weather forecast, with
    module and inverter model databases (from pvlib and SAM) offered by new endpoints.
  - `PVForecastPVNode` — native 15-minute forecasts from the pvnode.com API.
  - `PVForecastForecastSolar` — forecasts from the free Forecast.Solar API.
  - `PVForecastSolcast` — forecasts from the Solcast rooftop-site API.
  - `PVForecastHomeAssistant` — reads a forecast from a Home Assistant entity attribute, as
    provided by common Home Assistant PV forecast integrations.
  - `PVForecastAdaptiveAkkudoktor` (opt-in) — learns per plane from measured PV power: daily
    energy and shape calibration, weather-model weighting and corrections relative to
    reference arrays, with the fitted parameters and errors in the status API.
- Optional local, calibratable forecasting within `PVForecastAkkudoktor`; the remote
  backend remains the default. It can model snow on the modules
  (`pvforecast.akkudoktor.snow_enabled`), corrected by the measured PV production.
- Measurement sample, energy, household-balance and battery-capacity APIs with data-quality
  and coverage information. A capacity estimate does not overwrite configured capacity.

#### Server and EOSdash

- Optional `general.timezone_override`: an IANA timezone name used as `general.timezone`
  instead of the lookup from latitude/longitude. Unset (default), the lookup is unchanged.
- `GET /v1/health` reports `started_at`, the start time of the server process, so a client
  notices a restart also in a container (where the pid is always 1).
- EOSdash can be reached through an external reverse proxy (`server.eosdash_public_url`).
- EOSdash **Plan** page: the energy management plan as a timeline per device, the plan table,
  and a reworked solution chart (KPI row, totals, units menu, value axes for the displayed
  columns); the page settings are kept in the configuration.
- EOSdash **Setup** page: a setup assistant explains the basic settings step by step,
  gives examples, reports what is still missing and shows the configuration cards of the
  current step: location, horizons and energy management, PV system, weather, prices and fees,
  load, devices, measurements, Home Assistant (what EOS reads and writes, with a template sensor
  and an automation as example), save the configuration.
- EOSdash **Profiles** page: lists the user and packaged battery and inverter profiles, edits
  them as JSON (preview without saving, save, save as, delete, revert to the packaged profile)
  and shows the limit maps as heat maps and the efficiency and derating curves.
- A guide for running EOS on small devices (memory and CPU settings).

### Changed / compatibility

- Device collections are maps keyed by device ID. Old list-based configuration migrates,
  but integrations using paths such as `devices.batteries.0` must use the actual device ID.
- Battery and inverter settings migrate to the device profiles: `capacity_wh` becomes
  `profile_adjustment.nominal_capacity_wh`, the battery power limits and the full charge interval
  and threshold move into `profile_adjustment`, an inverter's `max_power_w` becomes
  `profile_adjustment.nominal_power_w` and `max_ac_charge_power_w` moves into
  `profile_adjustment`. The RC3 migration keeps charging and discharging efficiencies,
  the inverter efficiency curve and the AC charge lock. Home Assistant configuration paths
  follow the device IDs.
- Incomplete forecasts for the control horizon and inconsistent battery links fail validation.
  The planner uses an explicit state of charge from the request first, then the latest fresh
  measurement. If both are unavailable, it assumes 0% for that battery or EV and logs a warning.
  The default measurement age limit is five minutes, or 24 hours for migrated GENETIC0 systems.
- Imported sale prices, including zero and negative prices, are preserved. Corrected
  battery/inverter limits, losses and wear costs can change the chosen plan and its costs.
- The electricity-fee framework replaces old `elecprice.charges_kwh` / `vat_rate` fields.
  Those old fields are dropped during migration: configure and verify fees explicitly.
- The configuration is saved to the configuration file automatically by default.
- Quarter-hour clients must use the returned timestamps and interval, not assume 24 hourly
  values. Runtime forecast energy is Wh per slot and prices are currency per Wh.
- The optimization API uses English field names, e.g. `pv_battery` (`pv_akku`), `ev` (`eauto`),
  `ev_charge_hours_float` (`eautocharge_hours_float`). The German names are still accepted on
  input and returned as deprecated fields. The legacy endpoints `/strompreis`, `/gesamtlast` and
  `/gesamtlast_simple` are deprecated.
- Configuration source priority: command line, environment variables, dotenv, configuration
  file, defaults. Runtime configuration changes take priority over environment and file values
  for explicitly updated keys; command-line settings retain higher priority.
- Time windows: date, weekday and month restrictions apply to the start of a window, so an
  overnight window (e.g. Friday 22:00 to Saturday 06:00) belongs to the day it starts.
- The Docker image is built in stages with uv; EOSdash binds to `0.0.0.0` in the image, so the
  Home Assistant ingress reaches it.
- Lower idle memory through lazy imports for PDF reports, price forecasts, PV models,
  and timezone lookup.
- Data management (predictions, measurements, database) runs asynchronously.
- A gap longer than `measurement.emr_max_gap_seconds` (default 3 hours) between two readings of
  a `*_emr_keys` meter has no energy value instead of being spread evenly over the gap: PV
  calibration, the PV snow feedback and the load adjustment skip it, and `/v1/measurement/energy`
  and `/v1/measurement/household` report it as missing. Set it to `null` for the former behaviour, e.g.
  for a feeder that only sends a reading when the meter value changes.

### Fixed

- Failed optimization requests no longer return a previous successful result as if it
  belonged to the failed run; successful results and plans are published together.
- The optimization no longer fails after a server restart.
- The device IDs in the solution follow the configuration.
- Restored JSON measurements retain their timestamps and values.
- Configuration updates made at runtime, e.g. by `PUT /v1/config`, are no longer discarded when the
  same configuration key is set in the EOS configuration file or in the environment
  ([#1303](https://github.com/Akkudoktor-EOS/EOS/issues/1303)).
- Environment variables are applied to the configuration on server startup instead of taking effect
  only after the first configuration change, and are no longer overridden by default server
  settings.
- Updating a read-only computed configuration field, e.g. `adapter.homeassistant.eos_solution_entity_ids`
  via `PUT /v1/config/{path}`, now reports a read-only error instead of claiming the field does
  not exist ([#913](https://github.com/Akkudoktor-EOS/EOS/issues/913)).
- Configuration migration keeps map entries with `/` in their keys; prediction providers are
  validated before the prediction exists.
- Planning: the AC setpoint caps the total charge where the inverter does; EVs can finish
  charging within the final slot; full SoC targets are accepted; energy below the minimum state
  of charge is preserved. The battery's discharge power limit is applied in each slot.
- Time windows and appliance scheduling honor DST boundaries. Tibber prices with mixed
  UTC offsets around a DST change are read correctly. Naive date/time strings use local time.
- Energy-Charts prices and feed-in tariffs honor the interval coverage and cadence of the source.
- Price interpolation, Akkudoktor API requests and Forecast.Solar power resampling.
- `PVForecastPVLib` applies the inverter AC limit (`inverter_paco`) and the system loss.
- The adaptive PV model accepts stored ISO timestamps with and without fractional seconds in
  the same history ([#1617](https://github.com/Akkudoktor-EOS/EOS/pull/1617)).
- DVhub feed-in tariff update failures are reported instead of being silent.
- A failed prediction update no longer crashes the server.
- Database: records persist and reload, compaction runs, `delete_by_datetime(None, None)` wipes
  all data, and NaN values are dropped when reading series.
- The file cache (`cache_in_file`) keys stay the same across restarts, so the cache keeps hitting.
- Cached provider requests (weather, PV forecast, electricity price, feed-in tariff) follow the
  settings they are built from: after a change of e.g. the location, the PV planes, a token or the
  past days of the local PV forecast, the next update requests new data instead of reusing the
  response for the previous settings for up to an hour. Other settings changes don't cause
  requests, and settings changes cause at most one extra request per provider and hour.
- Home Assistant adapter: config entities with the state `0` or `off` are applied, unknown
  configuration paths are reported instead of adding a device, legacy measurement keys are
  resolved, and device states are stamped with the run time.
- EOSdash: shows the Home Assistant add-on version, links the API docs with a reachable host,
  renders predictions without provider-specific load statistics, keeps the scroll position after
  actions and shows no horizontal scrollbar.
- Dropping root privileges no longer fails on non-Unix systems.
- The date-time keys of data frames and series in API responses and requests (e.g. the
  `prediction` and `solution` of an optimization solution, the prediction and measurement series)
  follow their `tz`, or UTC without one, instead of the timezone of the EOS host. A series takes
  the timezone of its data. The keys name the same instants as before; only their UTC offsets
  can differ ([#1592](https://github.com/Akkudoktor-EOS/EOS/issues/1592)).

### Security

- Unexpected errors no longer expose exception details in API problem responses.
- A URL redirection from a remote source was removed (code scanning alert 6).

### Development

- Filename linter and coding guidelines for AI agents (`AGENTS.md`, `ai/skills/`), an AI
  development sandbox, and agent self-review with a CI check for agent-assisted pull requests.
- Browser tests of EOSdash in headless Chromium (`pytest --browser-test`).
- Tests and documentation generators no longer touch the developer's configuration files.
- Development setup with uv.

## 0.3.0 (2026-03-17)

Akkudoktor-EOS can now be run as Home Assistant add-on and standalone.
As Home Assistant add-on EOS uses ingress to fully integrate the EOSdash dashboard
in Home Assistant.

Adapters for Home Assistant and NodeRed integration are added. These adapters
provide a simplified interface to these HEMS besides the standard REST interface.

The prediction and measurement data can now be backed by a database. The database allows
to keep historic prediction data and measurement data for long time without keeping
it in memory. The database supports backend selection, compression, incremental data load,
automatic data saving to storage, automatic vacuum and compaction. Two database backends
are integrated and can be configured, LMDB and SQLight3.

New prediction providers allow to access OpenMeteo weather data and to define fixed
electricity prices for configurable time windows.

An anoying bug in the genetic algorithm that created unfeasable battery charge and
discharge amounts is now hopefully fixed.

In addition, bugs were fixed and new features were added.

### Feat

- add inverter AC/DC efficiency and break-even penalty
- add database support for measurements and historic prediction data.
  The prediction and measurement data can now be backed by a database. The database allows
  to keep historic prediction data and measurement data for long time without keeping
  it in memory. Two database backends are integrated and can be configured, LMDB and SQLight3.
- add adapters for integrations
  Adapters for Home Assistant and NodeRED integration are added.
  Akkudoktor-EOS can now be run as Home Assistant add-on and standalone.
  As Home Assistant add-on EOS uses ingress to fully integrate the EOSdash dashboard
  in Home Assistant.
- add make repeated task function
  make_repeated_task allows to wrap a function to be repeated cyclically.
- allow eos to be started with root permissions and drop priviledges
  Home assistant starts all add-ons with root permissions. Eos now drops
  root permissions if an applicable user is defined by paramter --run_as_user.
  The docker image defines the user eos to be used.
- make home assistant add-on run optimization by default
  When running as Home Assistant add-on the only viable usage is running with
  cyclic optimization. Make this the default to als propvide a better experience
  for first time users. The optimization will start with demo data, which also
  helps to configure Akkudoktor-EOS to the personal usage.
- make eos supervise and monitor EOSdash
  Eos now not only starts EOSdash but also monitors EOSdash during runtime
  and restarts EOSdash on fault. EOSdash logging is captured by EOS
  and forwarded to the EOS log to provide better visibility.
- add openmeteo weather provider
- add fixed electricity prediction with time window support
- add duration to string conversion
  Make to_duration to also return the duration as string on request.

### Fixed

- genetic optimizer charge rates and soc accuracy
- energy charts bidding zone in request
- prevent exception when load prediction data is missing
- eosdash startup
  Ensure that EOSdash is only started after EOS configuration is available.
- config eos test setup
  Make the config_eos fixture generate a new instance of the config_eos singleton.
  Use correct env names to setup data folder path.
- startup with no config
  Make cache and measurements complain about missing data path configuration but
  do not bail out.
- soc data preparation and usage for genetic optimization.
  Search for soc measurments 48 hours around the optimization start time.
  Only clamp soc to maximum in battery device simulation.
- dashboard bailout on zero value solution display
  Do not use zero values to calculate the chart values adjustment for display.
- openapi generation script
  Make the script also replace data_folder_path and data_output_path to hide
  real (test) environment pathes.
- development version scheme
  The development versioning scheme is adaptet to fit to docker and
  home assistant expectations. The new scheme is x.y.z and x.y.z.dev'date''hash'.
  Hash is only digits as expected by home assistant. Development version
  is appended by .dev as expected by docker.
- use mean value in interval on resampling for array
  When downsampling data use the mean value of all values within the new
  sampling interval.
- default battery ev soc and appliance wh
  Make the genetic simulation return default values for the
  battery SoC, electric vehicle SoC and appliance load if these
  assets are not used.
- import json string
  Strip outer quotes from JSON strings on import to be compliant to json.loads()
  expectation.
- default interval definition for import data
  Default interval must be defined in lowercase human definition to
  be accepted by pendulum.
- clearoutside schema change

### Chore

- removed index based data sequence access
  Index based data sequence access does not make sense as the sequence can be backed
  by the database. The sequence is now purely time series data.
- refactor eos startup to avoid module import startup
  Avoid module import initialisation expecially of the EOS configuration.
  Config mutation, singleton initialization, logging setup, argparse parsing,
  background task definitions depending on config and environment-dependent behavior
  is now done at function startup.
- introduce retention manager
  A single long-running background task that owns the scheduling of all periodic
  server-maintenance jobs (cache cleanup, DB autosave, …)
- guard against visualization errors in genetic optimization
- improve provider update error handling and add VRM provider settings validation
- canonicalize timezone name for UTC
  Timezone names that are semantically identical to UTC are canonicalized to UTC.
- extend config file migration for default value handling
- extend datetime util test cases
- make version test check for untracked files
  Check for files that are not tracked by git. Version calculation will be
  wrong if these files will not be commited.
- bump pandas to 3.0.0
  Pandas 3.0 now performs inference on the appropriate resolution (a.k.a. unit)
  for the output dtype which may become datetime64[us] (before it was ns). Also
  numeric dtype detection is now more strict which needs a different detection for
  numerics.
- bump pydantic-settings to 2.12.0
  pydantic-settings 2.12.0 under pytest creates a different behaviour. The tests
  were adapted and a workaround was introduced. Also ConfigEOS was adapted
  to allow for fine grain initialization control to be able to switch
  off certain settings such as file settings during test.
- remove sci learn kit from dependencies
  The sci learn kit is not strictly necessary as long as we have scipy.
- add documentation mode guarding for sphinx autosummary
  Sphinx autosummary excecutes functions. Prevent exceptions in case of pure doc
  mode.
- adapt docker-build CI workflow to stricter GitHub handling
- add CodeQL analysis workflow to CI
- Use info logging to report missing optimization parameters
  In parameter preparation for automatic optimization an error was logged for missing paramters.
  Log is now down using the info level.
- make EOSdash use the EOS data directory for file import/ export
  EOSdash use the EOS data directory for file import/ export by default.
  This allows to use the configuration import/ export function also
  within docker images.
- improve EOSdash config tab display
  Improve display of JSON code and add more forms for config value update.
- make docker image file system layout similar to home assistant
  Only use /data directory for persistent data. This is handled as a
  docker volume. The /data volume is mapped to ~/.local/share/net.akkudoktor.eos
  if using docker compose.
- add home assistant add-on development environment
  Add VSCode devcontainer and task definition for home assistant add-on
  development.
- Use uv to manage the virtual environment for development.
  This enormously increases dependency updates.
- improve documentation

## 0.2.0 (2025-11-09)

The most important new feature is **automatic optimization**.
EOS can now independently perform optimization at regular intervals.
This is based on the configured system parameters and forecasts, and also uses supplied
measurement data, such as the current battery SoC.
The result is an energy-management plan as well as the optimization output.
The existing optimization interface using `POST /optimize` remains available and can still
be used as before.

In addition, bugs were fixed and new features were added:

- Automatic optimization creates a **default configuration** if none is provided.
  This is intended to make it easier to create a custom configuration by adapting the default.
- The parameters of the genetic optimization algorithm (number of generations, etc.) are now
  configurable.
- For home appliances, start windows can now be specified (experimental).
- Configuration files from previous versions are converted to the current format on first launch.
- There are now measurement keys that are permanently assigned to a specific device simulation.
  This simplifies providing measurement values for device simulations (e.g. battery SoC).
- The infrastructure and first applications for **feed-in tariff forecasting**
  (currently only fixed tariffs) are now integrated.
- EOSdash has been expanded with new tabs for displaying the **energy-management plan**
  and **predictions**.
- The documentation has been updated and expanded in many places.

### Feat

- Energy-management plan generation based on S2 standard instructions
- Feed-in-tariff prediction support (incl. tests & docs)
- `LoadAkkudoktorAdjusted` load prediction variant
- Standardized measurement keys for battery/EV SoC
- Measurement keys configurable via EOS configuration
- Setup default device configuration for automatic optimization
- Health endpoints show version + last optimization timestamps
- Configuration of genetic algorithm parameters
- Configuration options for home-appliance time windows
- Mitigation of legacy configuration
- Config backup enhancements:

  - Timestamp-based backup IDs
  - API to list backups
  - API to revert to a specific backup
  - EOSdash Admin tab integration
- Pendulum date types via `pydantic_extra_types.pendulum_dt`
- `Time`, `TimeWindow`, `TimeWindowSequence`, and `to_time` helpers in `datetimeutil`
- Extended `DataRecord` with configurable field-like semantics
- EOSdash: Solution view now displays genetic optimization results and aggregated totals
- EOSdash UI:

  - Plan tab
  - Predictions tab
  - Cache management in Admin tab
  - About tab
- Pydantic merge model tests
- Developer profiling entry in Makefile
- Changelog & docs updated for commitizen release flow
- Developer documentation updated
- Improved install & development documentation

### Changed

- Battery simulation

  - Performance improvements
  - Charge + start times now reflect realistic simulation
- Appliance simulation:

  - Time windows may roll over to next day
- Revised load prediction by splitting original `LoadAkkudoktor` into:

  - `LoadAkkudoktor`
  - `LoadAkkudoktorAdjusted`

### Fixed

- Correct URL/path for Akkudoktor forum in README
- Automatic optimization:

  - Reuses previous start solution
  - Interval execution + locking + new endpoints
  - Properly loads required data
  - EV charge-rate migration for proper availability
- Genetic common settings consistently available
- Config markdown generation
- Recognize environment variables on EOS server startup
- Remove `0.0.0.0 → localhost` translation on Windows
- Allow hostnames as well as IPs
- Access Pydantic model fields via class instead of instance
- Down-sampling in `key_to_array`
- `/v1/admin/cache/clear` clears all cache files; added `/clear-expired`
- Use `tzfpy` instead of timezonefinder for more accurate EU timezones
- Explicit provider settings in config instead of union
- ClearOutside weather prediction irradiance calculation
- Test config file priority without `config_eos` fixture
- Complete optimization sample-request documentation
- Replace gitlint with commitizen
- Synchronize pre-commit config with real dependencies
- Add missing `babel` to requirements
- Fix documentation, tests, and implementation around optimization + predictions

### Chore

- Use memory cache for inverter interpolation
- Refactor genetic modules (split config, remove device singleton)
- Rename memory cache to `CacheEnergyManagementStore`
- Use class properties for config/EMS/prediction mixins
- Skip matplotlib debug logs
- Auto-sync Bokeh JS CDN version
- Rename `hello.py` → `about.py` in EOSdash
- Remove EOSdash demo page
- Split server test from system test
- Move doc utils to `generate_config_md.py`
- Improve documentation for pydantic merge models
- Remove pendulum warning from README
- Drop GitHub Discussions from contributing docs
- Rename or reorganize files / classes during refactors

### BREAKING CHANGES

EOS configuration + v1 API have changed:

- `available_charge_rates_percent` removed → replaced by `charge_rate`
- Optimization parameter `hours` → renamed to `horizon_hours`
- Device config must explicitly list devices + properties
- Prediction providers now explicit (instead of union)
- Measurement keys provided as lists
- Feed-in-tariff providers must be explicitly configured
- `/v1/measurement/loadxxx` endpoints removed → use generic measurement endpoints
- `/v1/admin/cache/clear` now clears **all*- cache files;
  `/v1/admin/cache/clear-expired` only clears expired entries

## v0.1.0 (2025-09-30)

### Feat

- added Changelog for 0.0.0 and 0.1.0

## v0.0.0 (2025-09-30)

This version represents one year of development of EOS (Energy Optimization System). From this point forward, release management will be introduced.

### Feat

#### Core Features
- energy Management System (EMS) with battery optimization
- PV (Photovoltaic) forecast integration with multiple providers
- load prediction and forecasting capabilities
- electricity price integration
- VRM API integration for load and PV forecasting
- battery State of Charge (SoC) prediction and optimization
- inverter class with AC/DC charging logic
- electric vehicle (EV) charging optimization with configurable currents
- home appliance scheduling optimization
- horizon validation for shading calculations

#### API & Server
- migration from Flask to FastAPI
- RESTful API with comprehensive endpoints
- EOSdash web interface for configuration and visualization
- Docker support with multi-architecture builds
- web-based visualization with interactive charts
- OpenAPI/Swagger documentation
- configurable server settings (port, host)

#### Configuration & Data Management
- JSON-based configuration system with nested support
- configuration validation with Pydantic
- device registry for managing multiple devices
- persistent caching for predictions and prices
- manual prediction updates
- timezone support with automatic detection
- configurable VAT rates for electricity prices

#### Optimization
- DEAP-based genetic algorithm optimization
- multi-objective optimization (cost, battery usage, self-consumption)
- 48-hour prediction and optimization window
- AC/DC charging decision optimization
- discharge hour optimization
- start solution enforcement
- fitness visualization with violin plots
- self-consumption probability interpolator

#### Testing & Quality
- comprehensive test suite with pytest
- unit tests for major components (EMS, battery, inverter, load, optimization)
- integration tests for server endpoints
- pre-commit hooks for code quality
- type checking with mypy
- code formatting with ruff and isort
- markdown linting

#### Documentation
- conceptual documentation
- API documentation with Sphinx
- ReadTheDocs integration
- Docker setup instructions
- contributing guidelines
- English README translation

#### Providers & Integrations
- PVForecast.Akkudoktor provider
- BrightSky weather provider
- ClearOutside weather provider
- electricity price provider

### Refactor

- optimized Inverter class for improved SCR calculation performance
- improved caching mechanisms for better performance
- enhanced visualization with proper timestamp handling
- updated dependency management with automatic Dependabot updates
- restructured code into logical submodules
- package directory structure reorganization
- improved error handling and logging
- Windows compatibility improvements

### Fix

- cross-site scripting (XSS) vulnerabilities
- ReDoS vulnerability in duration parsing
- timezone and daylight saving time handling
- BrightSky provider with None humidity data
- negative values in load mean adjusted calculations
- SoC calculation bugs
- AC charge efficiency in price calculations
- optimization timing bugs
- Docker BuildKit compatibility
- float value handling in user horizon configuration
- circular runtime import issues
- load simulation data return issues
- multiple optimization-related bugs

### Build

- Python version requirement updated to 3.10+
- added Bandit security checks
- improved credential management with environment variables

#### Dependencies
Major dependencies included in this release:
- FastAPI 0.115.14
- Pydantic 2.11.9
- NumPy 2.3.3
- Pandas 2.3.2
- Scikit-learn 1.7.2
- Uvicorn 0.36.0
- Bokeh 3.8.0
- Matplotlib 3.10.6
- PVLib 0.13.1
- Python-FastHTML 0.12.29

### Notes

#### Development Notes
This version encompasses all development from the initial commit (February 16, 2024) through September 29, 2025. The project evolved from a basic energy optimization concept to a comprehensive energy management system with:
- 698+ commits
- multiple contributor involvement
- continuous integration/deployment setup
- automated dependency updates
- comprehensive testing infrastructure

#### Migration Notes
As this is the initial versioned release, no migration is required. Future releases will include migration guides as needed.
