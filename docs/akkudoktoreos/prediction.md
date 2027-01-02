% SPDX-License-Identifier: Apache-2.0
(prediction-page)=

# Predictions

Predictions, along with simulations and measurements, form the foundation upon which energy
optimization is executed. In EOS, a standard set of predictions is managed, including:

- Household Load Prediction
- Electricity Price Prediction
- Feed In Tariff Prediction
- PV Power Prediction
- Weather Prediction

## Storing Predictions

EOS stores predictions in a **key-value store**, where the term `prediction key` refers to the
unique key used to retrieve specific prediction data.

## Prediction Providers

Most predictions can be sourced from various providers. The specific provider to use is configured
in the EOS configuration and can be set by prediction type. For example:

```json
{
  "weather": {
    "provider": "ClearOutside"
  }
}
```

Some providers offer multiple prediction keys. For instance, a weather provider might provide data
to prediction keys like:

- `weather_temp_air` (air temperature)
- `weather_wind_speed` (wind speed)

### Prediction Import Providers

Prediction import providers allow you to import prediction data from:

- A file or a JSON string (primarily for initialization), or
- The **PUT** `/v1/prediction/import/{provider_id}` endpoint (recommended for dynamic updates).

An external entity may update the file or JSON string whenever new prediction data becomes
available. However, for production use or regular updates, you should prefer the **PUT** endpoint
over file or JSON string based imports.

:::{admonition} Warning
:class: warning
Be aware that providing dynamic values via a file and/or JSON string **alongside other value
sources** can lead to unintended data overwrites. Moreover, after a restart, even outdated values
from the configuration may be reloaded. To avoid these issues, use the **PUT** endpoint for live
data and rely on file/JSON imports only for initial setup.
:::

The prediction data must be provided in one of the following formats. The **PUT** endpoint needs the header
`Content-Type: application/json`.

#### 1. DateTimeData

A dictionary with the following structure:

```json
    {
        "start_datetime": "2024-01-01 00:00:00",
        "interval": "1 hour",
        "<prediction key 1>": [value, value, ...],
        "<prediction key 2>": [value, value, ...],
        ...
    }
```

A `start_datetime` without an offset is a local time of the configured location
(`general.timezone`). If `start_datetime` is not provided EOS defaults to the `start_datetime` of the current energy
management run. If `interval` is not provided EOS defaults to one hour. `interval` must be
positive, in whole seconds, and divide an hour evenly, e.g. `15 minutes` or `20 seconds`, but not
`22.5 seconds`. Data without any known prediction key of the provider are rejected.

Each value is valid until the next stored value, but at most for one hour. A step that is longer
than the ones before counts as a gap until at least four steps of that length follow each other.
An import removes the stored values of the same key that its values cover by this rule, but none
outside the intervals it provides. Values it does not cover stay: one to three hourly values, e.g.,
replace only the quarter-hour values at the full hour. The import removes all stored values within
its intervals if the gaps in the forecast do not add up to more time then, e.g. hourly values from a
quarter past when it provides hourly values from the full hour. A `null` keeps the stored values of
its interval. An import with a value of the wrong type is rejected and changes nothing.

#### 2. DateTimeDataFrame

The values of one or more `prediction key`s by time:

```json
{
  "data": {
    "2024-01-01T00:00:00+01:00": {
      "<prediction key 1>": 1,
      "<prediction key 2>": 10
    },
    "2024-01-01T01:00:00+01:00": {
      "<prediction key 1>": 2,
      "<prediction key 2>": 20
    }
  }
}
```

Every time needs the same keys. Use `null` for a missing value, it is handled as if the time were
left out for that key.

To create it from a [pandas](https://pandas.pydata.org/docs/index.html) dataframe with a `DatetimeIndex`,
name the columns like the `prediction key`s. If the times have no time zone, add it first with
[`tz_localize`](https://pandas.pydata.org/docs/reference/api/pandas.DataFrame.tz_localize.html), e.g.
`df = df.tz_localize("UTC")` for UTC. Otherwise, EOS reads them as local times of the configured location, and cannot
tell apart the two passes of the hour that is repeated at the end of daylight saving time.

`date_format="iso"` is required, EOS does not read times in milliseconds:

```python
body = '{"data": ' + df.to_json(orient="index", date_format="iso") + "}"
```

The values replace stored ones by the same rule as those of DateTimeData with an `interval` of one hour, also if the
times are closer together.

## Adjusted Predictions

Some providers adjust their prediction by real data from your system's measurements to enhance
accuracy.

For example, the load prediction provider `LoadAkkudoktorAdjusted` takes generic load data assembled
by Akkudoktor.net, maps that to the yearly energy consumption given in the configuration option
`loadakkudoktor.loadakkudoktor_year_energy_kwh`, and finally adjusts the predicted load by the
measured load of your system.

## Prediction Updates

Predictions are updated at the start of each energy management run, i.e., when EOS performs
optimization. Key considerations for updates include:

- Predictions sourced from online providers are usually rate-limited to one retrieval per hour.
- Only predictions with a configured provider are updated.
- Some providers may not support all generic prediction keys, leading to potential gaps
  in updated predictions even after update.
- A provider that fails to update does not stop the update: the other providers are still
  updated, and the failure is reported after all providers were updated.

### Cached provider requests

Most online providers keep their responses in a cache (requests marked with `cache_request`),
usually for one hour, some longer. A few providers request without this cache, e.g. `LoadVrm`
and `PVForecastVrm`. The settings a request is built from, e.g. location, PV planes or a token, are part of
the cache key. A change of these settings requests new data, but at most once per cache
lifetime, to protect the rate limits of the providers. A further change within that time keeps
the cached response until it expires.

Example: at 10:00 the PV azimuth is changed from 180 to 170. The next update at 10:05 requests a
new forecast for 170. At 10:15 the azimuth is corrected to 175. The updates until 11:05 keep the
forecast for 170; the first update after that requests 175.

To apply a change at once, force an update: `POST /v1/prediction/update?force_update=true` for
all providers, or `POST /v1/prediction/update/<provider_id>?force_update=true` for one provider.
Other settings changes do not touch the cache. A forced update only updates enabled providers. To update
a provider that is not configured, use the single-provider endpoint with `force_enable=true`;
on `POST /v1/prediction/update` the flag forces all providers and adapters, which sends requests
to every online service. A change of the bidding zone
refreshes the prices of `ElecPriceEnergyCharts`, `FeedInTariffEnergyCharts` and
`FeedInTariffDvhubOnline` at once.

## Accessing Predictions

Prediction data can be accessed using the EOS **REST API** via the `/v1/prediction/<...>` endpoints.

In a standard configuration, the [**REST API**](http://localhost:8503/docs) of a running EOS instance
is available at [http://localhost:8503/docs](http://localhost:8503/docs). This link provides access to
the API documentation and allows you to explore available endpoints interactively.

To view all available prediction keys, use the **GET** `/v1/prediction/keys` endpoint.

If no keys are displayed, or if the ones you need are missing, it indicates that your configuration
lacks the necessary prediction provider settings. You can configure prediction providers by using
the **PUT** `/v1/config` endpoint. You may save your configuration to the EOS configuration file.

## Electricity Fee Prediction

Prediction keys:

- `elecfee_consumption_amt_wh`: Total fixed fee for consumed energy per Wh (amount/Wh),
  accumulating all fixed per-Wh fees payable on consumed energy - such as network charge,
  concession fee, and electricity charge - into a single amount.
- `elecfee_consumption_amt_kwh`: Total fixed fee for consumed energy per kWh (amount/kWh),
  calculated from `elecfee_consumption_amt_wh`.
- `elecfee_consumption_percent_amt`: Total fixed surcharge on consumed energy, given as a
  percentage of the monetary amount already charged for that energy (%), accumulating all
  percentage-based surcharges - such as VAT - into a single percentage. Applied after
  `elecfee_consumption_amt_wh`, i.e. it is calculated on the raw price plus the per-Wh fee.
- `elecfee_feedin_amt_wh`: Total fixed fee for feed-in energy per Wh (amount/Wh), accumulating
  all fixed per-Wh fees payable on feed-in energy - such as network charge and concession fee -
  into a single amount. Applied after `elecfee_feedin_percent_amt`, i.e. it is deducted from
  the price as a flat per-Wh amount once the percentage deduction has already been applied.
- `elecfee_feedin_amt_kwh`: Total fixed fee for feed-in energy per kWh (amount/kWh),
  calculated from `elecfee_feedin_amt_wh`.
- `elecfee_feedin_percent_amt`: Total fixed deduction on feed-in energy, given as a percentage
  of the raw feed-in price (spot price) for that energy (%), accumulating all percentage-based
  deductions - such as a marketing or balancing fee retained by the aggregator - into a single
  percentage. Applied to the raw price before `elecfee_feedin_amt_wh` is subtracted.

Configuration options:

- `elecfee`: Electricity fee configuration.

  - `provider`: Electricity fee provider id of provider to be used.

    - `ElecFeeFixed`: Caluclates from configured time window fees.
    - `ElecFeeImport`: Imports from a file or JSON string or by endpoint data provision.

  - `elecfeefixed.consumption_amt_kwh.windows`: Time windows defining the total fixed per-kWh
    fee for consumed energy, accumulating fees such as network charge, metering fee, and
    concession fee into a single amount (amount/kWh).
  - `elecfeefixed.consumption_percent_amt.windows`: Time windows defining the total fixed
    surcharge on consumed energy, given as a percentage of the amount already charged,
    accumulating surcharges such as VAT into a single percentage (%).
  - `elecfeefixed.feedin_amt_kwh.windows`: Time windows defining the total fixed per-kWh fee
    for feed-in energy, accumulating fees such as network charge and metering fee
    into a single amount (amount/kWh).
  - `elecfeefixed.feedin_percent_amt.windows`: Time windows defining the total fixed
    deduction on feed-in energy, given as a percentage of the raw feed-in price (spot price),
    accumulating deductions such as a service charge into a single percentage (%).
  - `elecfeeimport.import_file_path`: Path to the file to import electricity fee forecast data from.
  - `elecfeeimport.import_json`: JSON string, dictionary of electricity fee forecast value lists.

### ElecFeeFixed Provider

The `ElecFeeFixed` provider calculates the electricity fees from the configuration
of electricity fee time windows set up by the user.

Fees may change every quarter-hour. Hourly market prices are therefore split into quarter-hours
before the fees are applied, so `elecprice_marketprice_wh` and `feed_in_tariff_wh` have four
values per hour. The raw prices keep the resolution of their source.

### ElecFeeImport Provider

The `ElecFeeImport` provider is designed to import electricity prices from:

- A file or a JSON string (primarily for initialization). The data source can be given in the
  `import_file_path` or `import_json` configuration option.
- The **PUT** `/v1/prediction/import/ElecFeeImport` endpoint (recommended for dynamic updates).

The prediction keys for the electricity fee forecast data are:

- `elecfee_consumption_amt_wh`: Total fixed fee for consumed energy per Wh (amount/Wh),
  accumulating all fixed per-Wh fees payable on consumed energy - such as network charge,
  concession fee, and electricity charge - into a single amount.
- `elecfee_consumption_percent_amt`: Total fixed surcharge on consumed energy, given as a
  percentage of the monetary amount already charged for that energy (%), accumulating all
  percentage-based surcharges - such as VAT - into a single percentage.
- `elecfee_feedin_amt_wh`: Total fixed fee for feed-in energy per Wh (amount/Wh), accumulating
  all fixed per-Wh fees payable on feed-in energy - such as network charge and concession fee -
  into a single amount.
- `elecfee_feedin_percent_amt`: Total fixed deduction on feed-in energy, given as a percentage
  of the raw feed-in price (spot price) for that energy (%), accumulating all percentage-based
  deductions into a single percentage.

The electricity fee forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>.

An external entity may update the file or JSON string whenever new prediction data becomes
available. However, for production use or regular updates, you should prefer the **PUT** endpoint
over file or JSON string based imports.

:::{admonition} Warning
:class: warning
Be aware that providing dynamic values via a file and/or JSON string **alongside other value
sources** can lead to unintended data overwrites. Moreover, after a restart, even outdated values
from the configuration may be reloaded. To avoid these issues, use the **PUT** endpoint for live
data and rely on file/JSON imports only for initial setup.
:::

## Electricity Price Prediction

Prediction keys:

- `elecprice_marketprice_raw_wh`: Raw electricity market price per Wh, always excluding fees
  (amount/Wh).
- `elecprice_marketprice_wh`: Electricity market price per Wh, including fees if configured
  (amount/Wh).
- `elecprice_marketprice_kwh`: Electricity market price per kWh (amount/kWh), calculated from
  `elecprice_marketprice_wh`.

Configuration options:

- `elecprice`: Electricity price configuration.

  - `provider`: Electricity price provider id of provider to be used.

    - `ElecPriceAkkudoktor`: Retrieves from Akkudoktor.net.
    - `ElecPriceEnergyCharts`: Retrieves from Energy-Charts.info.
    - `ElecPriceFixed`: Calculates from configured time window prices.
    - `ElecPriceImport`: Imports from a file or JSON string or by endpoint data provision.
    - `ElecPriceResidualLoad`: Retrieves from SMARD and extends by a residual-load forecast.
    - `ElecPriceSMARD`: Retrieves from SMARD.
    - `ElecPriceTibber`: Retrieves the end-customer price from Tibber.

  - `elecpricefixed.elecprice_marketprice_amt_kwh.windows`: The time windows with associated
    electricity prices.
  - `elecpriceimport.import_file_path`: Path to the file to import electricity price forecast data from.
  - `elecpriceimport.import_json`: JSON string, dictionary of electricity price forecast value lists.
  - `energycharts.bidding_zone`: Bidding zone Energy Charts shall provide price data for.

Fees:

- If `fees` are given by the  ElecFee prediction, the electricity fees are added to the raw market
  price and stored in `elecprice_marketprice_wh`.
- The resulting price is calculated as:
  `(raw market price + elecfee_consumption_amt_wh) * (100 + elecfee_consumption_percent_amt) / 100`
  where `elecfee_consumption_amt_wh` and `elecfee_consumption_percent_amt` are given by the
  ElecFee prediction.

### ElecPriceAkkudoktor Provider

The `ElecPriceAkkudoktor` provider retrieves electricity prices directly from **Akkudoktor.net**,
which supplies price data for the next 24 hours. For periods beyond 24 hours, the provider generates
prices by extrapolating historical price data combined with the most recent actual prices obtained
from Akkudoktor.net.

Fees are applied if given by the `ElecFee` prediction.

### ElecPriceEnergyCharts Provider

The `ElecPriceEnergyCharts` provider retrieves day-ahead electricity market prices from
[Energy-Charts.info](https://www.Energy-Charts.info). It supports both short-term and extended
forecasting by combining real-time market data with historical price trends.

- For the next 24 hours, market prices are fetched directly from Energy-Charts.info.
- For periods beyond 24 hours, prices are estimated using extrapolation based on historical data
  and the latest available market values.

Fees are applied if given by the `ElecFee` prediction.

:::{admonition} Note
:class: note
For the most accurate forecasts, it is recommended to set the `historic_hours` parameter to 840.
:::

### ElecPriceFixed Provider

The `ElecPriceFixed` provider calculates the day-ahead electricity market prices from the configuration
of electricity price time windows set up by the user. The windows have to cover the whole day: a slot
without a window has the price 0, and EOS logs a warning. Define the end of a window by `end_time`
rather than by `duration`, see [Duration and clock changes](configtimewindow-clock-change).

Fees are applied if given by the `ElecFee` prediction.

### ElecPriceImport Provider

The `ElecPriceImport` provider is designed to import electricity prices from:

- A file or a JSON string (primarily for initialization). The data source can be given in the
  `import_file_path` or `import_json` configuration option.
- The **PUT** `/v1/prediction/import/ElecPriceImport` endpoint (recommended for dynamic updates).

The prediction keys for the electricity price forecast data are:

- `elecprice_marketprice_raw_wh`: Raw electricity market price per Wh, always excluding fees
  (amount/Wh).
- `elecprice_marketprice_wh`: Electricity market price per Wh, including fees if wished (amount/Wh).

The electricity price forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>.

An external entity may update the file or JSON string whenever new prediction data becomes
available. However, for production use or regular updates, you should prefer the **PUT** endpoint
over file or JSON string based imports.

:::{admonition} Warning
:class: warning
Be aware that providing dynamic values via a file and/or JSON string **alongside other value
sources** can lead to unintended data overwrites. Moreover, after a restart, even outdated values
from the configuration may be reloaded. To avoid these issues, use the **PUT** endpoint for live
data and rely on file/JSON imports only for initial setup.
:::

:::{admonition} Note
:class: note
No fees are applied, even if given by the `ElecFee` prediction.
:::

### ElecPriceSMARD Provider

The `ElecPriceSMARD` provider retrieves quarter-hourly German/Luxembourg day-ahead prices directly
from the public SMARD chart-data endpoint. It requests the required weekly chunks only and caches
the combined response for one hour. Missing quarter-hour slots beyond the published day-ahead
horizon are generated with the same daily or weekly seasonal ETS forecast as the Energy-Charts
provider.

Fees are applied if given by the ElecFee prediction.

The same raw SMARD series is also available as `FeedInTariffSMARD` for direct-marketing feed-in
revenue.

### ElecPriceResidualLoad Provider

The `ElecPriceResidualLoad` provider builds on `ElecPriceSMARD`: published SMARD day-ahead prices
(DE-LU), with Energy-Charts filling missing slots, are kept as they are. For the days after the
last published day it replaces the seasonal ETS extrapolation by a model that predicts the residual
load (load minus wind and PV) from the ECMWF weather forecast (Open-Meteo, 12 weather points) and
turns it into a price with a monotonic price curve anchored at the known price level (days D+2 to
D+5). Beyond D+5 and whenever the model is not available (no data yet, not trained, source error)
the behaviour of `ElecPriceSMARD` is kept and a message is logged.

The provider needs no settings of its own beyond `elecprice.smard.region` and stores its data
(SMARD and weather cache, monthly models, error history) in the folder `elecprice_residualload`
of the data folder. When the model supplies prices, `uncertainty.json` records its point forecast
and the 10/25/50/75/90 % quantiles when available. The file is informational only and not used by
the optimization.

#### Updating to the new residual-load model basis

The current basis is `pv_nonnegative_u3_tail_load_error_normal_anchor_v3`. It keeps the scarcity
branch of the price curve and the recent load-error adjustment from v2. For normal hours on days
D+2 to D+5, it now estimates the price-level offset using only normal hours with known D+1
prices. A normal hour has a forecast residual load below the 95th percentile of the curve's
eight-week training window. This keeps D+1 scarcity prices from shifting normal target hours.
Target hours at or above the threshold still use the offset from all available D+1 hours.
Anchoring requires at least 20 known D+1 hours in total. The normal-hours offset additionally
requires at least six normal hours, otherwise it is zero.

The provider keeps its existing SMARD and weather files. It reuses monthly Stage A fits from
the current scikit-learn version and retrains when only an older fit is available. The Stage A
training and its inputs are unchanged.
The worker rebuilds the error history in `error_records_<basis>.json` using completed
past issues and starts a fresh `calibration_raw_<basis>.json` archive. The point forecast
can run while the worker builds the history. Quantiles become available when there are
enough matching errors. To configure calibration, supply a policy with the new
`basis_version` in `calibration_policy_<basis>.json`. Its sample window fills with newly
observed issues. Error histories and calibration files for earlier bases stay in their own files.
A provider update retires the old-basis `uncertainty.json`. New sidecars carry the new
`model_basis` at the same path.

An external weekly revision fit should use the provider's new
`elecprice_residualload/revision_<basis>` directory. Python callers can import the basis
from `elecpriceresidualloadcore.BASIS_VERSION` and the directory name from
`elecpricerevision.REVISION_DIRECTORY`. Read `issue-YYYY-MM-DD.json` files with the
matching `basis_version`. The inputs are still in `raw`, `d1` and their hour grids.
The provider records its first complete observation of the day even without usable
weekly weights. The issue's `status` then identifies the uncorrected forecast and
its `corrected` array contains the raw point prices.

Once matching observations are available, fit on those issues and publish
`weights-YYYY-MM-DD.json`, with the Berlin week's Monday in `week`, the existing
`models` mapping and the matching `basis_version`. Publish the completed JSON file
atomically. The next eligible issue can use the fit; already observed daily issues are
immutable. The provider continues to use its uncorrected point forecast and any available
bands while a compatible fit is missing. Keep earlier revision directories as archives for
their corresponding bases. Train v3 weights exclusively on v3 issues.

### ElecPriceTibber Provider

The `ElecPriceTibber` provider stores Tibber's end-customer `total` price as
`elecprice_marketprice_raw_wh`. Missing future slots are forecast from the stored raw history.

Fees are applied if given by the `ElecFee` prediction. Tibber's `total` already contains taxes and
grid charges, so keep the `ElecFee` consumption fees at zero with this provider. Feed-in fees do
not affect the electricity price.

## Feed In Tariff Prediction

Prediction keys:

- `feed_in_tariff_raw_wh`: Feed in tarif per Wh, always excluding fees (€/Wh).
- `feed_in_tariff_wh`: Feed in tarif per Wh, including fees if configured (€/Wh).
- `feed_in_tariff_kwh`: Feed in tarif per kWh (€/kWh), calculated from `feed_in_tariff_wh`.

Configuration options:

- `feedintariff`: Feed in tariff configuration.

  - `direct_marketing_enabled`: Allows the optimization to discharge batteries into the grid, also
    with a fixed feed-in tariff. Off by default, see
    [Battery export to the grid](optimohmrakel42.md#battery-export-to-the-grid).
  - `provider`: Feed in tariff provider id of provider to be used. Without a provider the
    planning has no remuneration: it plans with a feed-in tariff of 0 and logs a warning once. A
    provider that delivers no values stops the planning.

    - `FeedInTariffAkkudoktor`: Retrieves raw day-ahead market prices from the public
      Akkudoktor API.
    - `FeedInTariffDvhubOnline`: Retrieves published day-ahead prices from dvhub.online.
    - `FeedInTariffEnergyCharts`: Retrieves Energy-Charts day-ahead market prices and extends
      them to the configured prediction horizon when necessary.
      With `feedintariff.direct_marketing_enabled` and an `ElecPriceAkkudoktor`,
      `ElecPriceEnergyCharts`, `ElecPriceSMARD` or `ElecPriceResidualLoad` price provider in the same
      bidding zone, the series of that provider is mirrored instead of fetching a second one, so
      purchase and feed-in forecasts do not diverge.
    - `FeedInTariffFixed`: Provides fixed feed in tariff values.
    - `FeedInTariffImport`: Imports from a file or JSON string or by endpoint data provision.
    - `FeedInTariffSMARD`: Retrieves German/Luxembourg day-ahead prices from SMARD.
    - `FeedInTariffTibber`: Retrieves Tibber's native quarter-hour energy-price component.

  - `energycharts.bidding_zone`: Bidding zone Energy Charts shall provide feed-in tariff for.
  - `feedintarifffixed.feed_in_tariff_amt_kwh.windows`: The time windows with associated
    fixed feed-in tariff (Amount/kWh).
  - `feedintariffimport.import_file_path`: Path to the file to import feed in tariff forecast data from.
  - `feedintariffimport.import_json`: JSON string, dictionary of feed in tariff value lists.

Fees:

- If `fees` are given by the  ElecFee prediction, the electricity fees are subtracted from the
  raw feed-in tariff and stored in `feed_in_tariff_wh`.
- The resulting tariff is calculated as:
  `raw feed in tariff * (100 - elecfee_feedin_percent_amt) / 100 - elecfee_feedin_amt_wh`
  where `elecfee_feedin_amt_wh` and `elecfee_feedin_percent_amt` are given by the
  ElecFee prediction.

### FeedInTariffAkkudoktor Provider

The `FeedInTariffAkkudoktor` provider uses raw day-ahead market prices from
`https://api.akkudoktor.net/prices` as `feed_in_tariff_raw_wh`. Published prices are extended to
the configured prediction horizon with the same seasonal ETS or median fallback used by the
Akkudoktor electricity-price provider.

The Akkudoktor endpoint currently forwards hourly market prices from aWATTar. With a 15-minute
optimization interval, EOS holds each hourly price constant for its four quarter-hour slots. This
keeps the slot grid consistent but does not create genuine quarter-hour market prices.

```json
{
  "feedintariff": {
    "provider": "FeedInTariffAkkudoktor"
  }
}
```

Fees are applied if given by the `ElecFee` prediction.

### FeedInTariffDvhubOnline Provider

`FeedInTariffDvhubOnline` loads day-ahead prices from the dvhub.online `/api/prices`
endpoint for the configured bidding zone. It stores the published 15-minute slots
as `feed_in_tariff_raw_wh` in EUR/Wh, converted from the API's EUR/MWh prices.
Fees are applied if given by the `ElecFee` prediction.

Only published prices are stored. An interval missing within the published data has no price
either. If the data does not cover the configured
OHMRAKEL42 control horizon, automatic optimization cancels with a
missing tariff error instead of extending the final known price. Request, response, and storage
errors also fail the update, including when older prices are already stored.
Set the control horizon within the published day-ahead window to use this
provider for automatic optimization.

Example configuration:

```json
{
  "feedintariff": {
    "provider": "FeedInTariffDvhubOnline",
    "dvhubonline": {
      "base_url": "https://dvhub.online",
      "zone": "DE-LU"
    }
  }
}
```

### FeedInTariffEnergyCharts Provider

The `FeedInTariffEnergyCharts` provider uses the raw Energy-Charts day-ahead market price as the
feed-in tariff. It stores raw prices in `feed_in_tariff_raw_wh` without adding electricity fees.
The data is loaded from the Energy-Charts `/price` endpoint for the configured bidding
zone. The native Energy-Charts resolution, including quarter-hour data, is retained.

Energy-Charts usually supplies prices only for the published day-ahead period. If that data does
not cover the complete configured prediction horizon, the provider extends it as follows:

- With at least 336 hours (two weeks) of history, an ETS (Holt-Winters exponential smoothing) forecast with
  weekly seasonality is used.
- With at least 48 hours of history, an ETS forecast with daily seasonality is used.
- With less history, the median of the available values is used as a constant fallback.

The seasonal periods are adjusted to the source resolution. For example, quarter-hour data uses
four values per hour. Values already supplied by Energy-Charts are kept unchanged; only missing
future slots after the last published price are forecast. Consequently, a 15-minute optimization
uses four forecast values per hour without converting them to hourly averages.

Fees are applied if given by the `ElecFee` prediction.

Example configuration:

```json
{
  "feedintariff": {
    "provider": "FeedInTariffEnergyCharts",
    "energycharts": {
      "bidding_zone": "DE-LU"
    }
  }
}
```

### FeedInTariffFixed Provider

The `FeedInTariffFixed` provider calculates the day-ahead feed-in tariffs from the configuration
of feed-in tariff time windows set up by the user.

Fees are applied if given by the `ElecFee` prediction.

### FeedInTariffImport Provider

The `FeedInTariffImport` provider is designed to import feed in tariff prices from:

- A file or a JSON string (primarily for initialization). The data source can be given in the
  `import_file_path` or `import_json` configuration option.
- The **PUT** `/v1/prediction/import/FeedInTariffImport` endpoint (recommended for dynamic updates).

The prediction keys for the feed in tariff price forecast data are:

- `feed_in_tariff_raw_wh`: Feed in tarif per Wh, always excluding fees (€/Wh).
- `feed_in_tariff_wh`: Feed in tarif per Wh, including fees if wished (€/Wh).

The feed in tariff price forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>.

An external entity may update the file or JSON string whenever new prediction data becomes
available. However, for production use or regular updates, you should prefer the **PUT** endpoint
over file or JSON string based imports.

:::{admonition} Warning
:class: warning
Be aware that providing dynamic values via a file and/or JSON string **alongside other value
sources** can lead to unintended data overwrites. Moreover, after a restart, even outdated values
from the configuration may be reloaded. To avoid these issues, use the **PUT** endpoint for live
data and rely on file/JSON imports only for initial setup.
:::

:::{admonition} Note
:class: note
No fees are applied, even if given by the `ElecFee` prediction.
:::

### FeedInTariffSMARD Provider

he `FeedInTariffSMARD` provider retrieves quarter-hourly German/Luxembourg day-ahead prices directly
from the public SMARD chart-data endpoint. It requests the required weekly chunks only and caches
the combined response for one hour. Missing quarter-hour slots beyond the published day-ahead
horizon are generated with the same daily or weekly seasonal ETS forecast as the Energy-Charts
provider.

Fees are applied if given by the `ElecFee` prediction.

### FeedInTariffTibber Provider

The `FeedInTariffTibber` provider requests `priceInfo` and `priceInfoRange` with
`resolution: QUARTER_HOURLY` and preserves the native 15-minute timestamps. It uses Tibber's
`energy` spot-price component without the `tax` part or EOS electricity-price charges. The
end-customer `total` component is deliberately ignored.

The provider deliberately rejects hourly API responses instead of silently repeating them. It
reuses `elecprice.tibber.access_token` and `elecprice.tibber.home_id`, so no duplicate credentials
are needed.

```json
{
  "feedintariff": {
    "provider": "FeedInTariffTibber"
  }
}
```

Fees are applied if given by the `ElecFee` prediction.

## Load Prediction

Prediction keys:

- `loadforecast_power_w`: Predicted load mean value (W).

Configuration options:

- `load`: Load configuration.

  - `provider`: Load provider id of provider to be used.

    - `LoadAkkudoktor`: Retrieves from local database.
    - `LoadAkkudoktorAdjusted`: Same, adjusted by the measured load.
    - `LoadVrm`: Retrieves data from the Victron Remeote Management (VRM) API by Victron Energy.
    - `LoadImport`: Imports from a file or JSON string or by endpoint data provision.

  - `loadakkudoktor.loadakkudoktor_year_energy_kwh`: Yearly energy consumption (kWh).
  - `loadakkudoktor.loadakkudoktor_adjustment_days`: Maximum measurement history in days that
    `LoadAkkudoktorAdjusted` uses (default 28).
  - `vrm.token`: API token.
  - `vrm.site_id`: VRM installation ID.
  - `loadimport.import_file_path`: Path to the file to import load forecast data from.
  - `loadimport.import_json`: JSON string, dictionary of load forecast value lists.

### LoadAkkudoktor Provider

The `LoadAkkudoktor` provider retrieves generic load data from the local database and scales
it to match the annual energy consumption specified in the
`loadakkudoktor.loadakkudoktor_year_energy_kwh` configuration option.

Prediction keys:

- `loadforecast_power_w`: Predicted load mean value (W).
- `loadakkudoktor_mean_power_w`: Predicted load mean value (W). Same as `loadforecast_power_w`.
- `loadakkudoktor_std_power_w`: Predicted load standard deviation (W).

### LoadAkkudoktorAdjusted Provider

The `LoadAkkudoktorAdjusted` provider retrieves generic load data from the local database and scales
it to match the annual energy consumption specified in the
`loadakkudoktor.loadakkudoktor_year_energy_kwh` configuration option. In addition, the provider refines
the forecast by incorporating available measured load data, ensuring a more realistic and
site-specific consumption profile. It compares the last days that every configured load meter
reports, up to `loadakkudoktor.loadakkudoktor_adjustment_days` (default 28). If a load meter has no
readings or stopped reporting more than 7 days ago, the forecast stays unadjusted and a warning names
the meter.

Working days and weekends are adjusted separately for every hour of the day, recent days with a
higher weight. From five readings of an hour on, the lowest and the highest difference from the
profile are dropped, so a single unusual day has only a limited effect on the forecast. With fewer
readings all of them count.

Prediction keys:

- `loadforecast_power_w`: Adjusted load mean value (W).
- `loadakkudoktor_mean_power_w`: Predicted load mean value (W).
- `loadakkudoktor_std_power_w`: Predicted load standard deviation (W).

For details on how to supply load measurements, see the [Measurements](measurement-page) section.

### LoadVrm Provider

The `LoadVrm` provider retrieves load forecast data from the VRM API by Victron Energy.
To receive forecasts, the system data must be configured under Dynamic ESS in the VRM portal.
To query the forecasts, an API token is required, which can also be created in the VRM portal under
Preferences. This token must be stored in the EOS configuration along with the VRM-Installations-ID.

```json
    {
        "load": {
            "provider": "LoadVrm",
            "vrm": {
                "token": "dummy-token",
                "site_id": 12345
            }
        }
    }
```

The prediction key for the load forecast data is:

- `loadforecast_power_w`: Predicted load mean value (W).

### LoadImport Provider

The `LoadImport` provider is designed to import load forecast data from:

- A file or a JSON string (primarily for initialization). The data source can be given in the
  `import_file_path` or `import_json` configuration option.
- The **PUT** `/v1/prediction/import/LoadImport` endpoint (recommended for dynamic updates).

The prediction key for the load forecast data is:

- `loadforecast_power_w`: Predicted load mean value (W).

The load forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>.

An external entity may update the file or JSON string whenever new prediction data becomes
available. However, for production use or regular updates, you should prefer the **PUT** endpoint
over file or JSON string based imports.

:::{admonition} Warning
:class: warning
Be aware that providing dynamic values via a file and/or JSON string **alongside other value
sources** can lead to unintended data overwrites. Moreover, after a restart, even outdated values
from the configuration may be reloaded. To avoid these issues, use the **PUT** endpoint for live
data and rely on file/JSON imports only for initial setup.
:::

## PV Power Prediction

Prediction keys:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

Configuration options:

- `general`: General configuration.

  - `latitude`: Latitude in decimal degrees, between -90 and 90, north is positive (ISO 19115) (°)"
  - `longitude`: Longitude in decimal degrees, within -180 to 180 (°)

- `pvforecast`: PV forecast configuration.

  - `provider`: PVForecast provider id of provider to be used.

    - `PVForecastAkkudoktor`: Calculates the forecast inside EOS from Open-Meteo weather with
      pvlib. The online forecast service of Akkudoktor.net is only used with the explicit
      setting `akkudoktor.backend = "remote"`.
    - `PVForecastVrm`: Retrieves forecast from the Victron Remote Management (VRM) API.
    - `PVForecastPVNode`: Retrieves native 15-minute forecasts from the pvnode.com API.
    - `PVForecastForecastSolar`: Retrieves forecasts from the free Forecast.Solar API.
    - `PVForecastSolcast`: Retrieves forecasts from the Solcast rooftop-site API.
    - `PVForecastImport`: Imports from a file or JSON string or by endpoint data provision.

  - `vrm.token`: Victron Remote Management (VRM) access token.
  - `vrm.site_id`: Victron Remote Management (VRM) installation ID.
  - `pvnode.site_id`: pvnode.com saved-site id. Leave empty for inline mode.
  - `pvnode.api_key`: pvnode.com API key.
  - `pvnode.site_id`: pvnode.com saved-site id. Leave empty for inline mode.
  - `pvnode.forecast_days`: Forecast horizon in days (1-7).
  - `forecastsolar.api_key`: Forecast.Solar API key (optional).
  - `solcast.api_key`: Solcast API key.
  - `solcast.site_id`: Solcast rooftop resource (site) id.
  - `pvforcastimport.import_file_path`: Path to the file to import PV forecast data from.
  - `pvforcastimport.import_json`: JSON string, dictionary of PV forecast value lists.

  - `planes[].surface_tilt`: Tilt angle from horizontal plane. Ignored for two-axis tracking.
  - `planes[].surface_azimuth`: Orientation (azimuth angle) of the (fixed) plane.
                                Clockwise from north (north=0, east=90, south=180, west=270).
  - `planes[].userhorizon`: Elevation of horizon in degrees, at equally spaced azimuth clockwise from north.
  - `planes[].peakpower`: Nominal power of PV system in kW.
  - `planes[].pvtechchoice`: PV technology. One of 'crystSi', 'CIS', 'CdTe', 'Unknown'.
  - `planes[].mountingplace`: Type of mounting for PV system.
                              Options are 'free' for free-standing and 'building' for building-integrated.
  - `planes[].loss`: Sum of PV system losses in percent
  - `planes[].trackingtype`: Type of suntracking.
                             0=fixed,
                             1=single horizontal axis aligned north-south,
                             2=two-axis tracking,
                             3=vertical axis tracking,
                             4=single horizontal axis aligned east-west,
                             5=single inclined axis aligned north-south.
  - `planes[].optimal_surface_tilt`: Calculate the optimum tilt angle. Ignored for two-axis tracking.
  - `planes[].optimalangles`: Calculate the optimum tilt and azimuth angles. Ignored for two-axis tracking.
  - `planes[].albedo`: Proportion of the light hitting the ground that it reflects back.
  - `planes[].module_model`: Model of the PV modules of this plane.
  - `planes[].inverter_model`: Model of the inverter of this plane.
  - `planes[].inverter_paco`: AC power rating of the inverter. [W]
  - `planes[].modules_per_string`: Number of the PV modules of the strings of this plane.
  - `planes[].strings_per_inverter`: Number of the strings of the inverter of this plane.

---

Detailed definitions taken from
[PVGIS](https://joint-research-centre.ec.europa.eu/photovoltaic-geographical-information-system-pvgis/getting-started-pvgis/pvgis-user-manual_en).

- `pvtechchoice`

The performance of PV modules depends on the temperature and on the solar irradiance, but the exact
dependence varies between different types of PV modules. At the moment we can estimate the losses
due to temperature and irradiance effects for the following types of modules: crystalline silicon
cells; thin film modules made from CIS or CIGS and thin film modules made from Cadmium Telluride
(CdTe).

For other technologies (especially various amorphous technologies), this correction cannot be
calculated here. If you choose one of the first three options here the calculation of performance
will take into account the temperature dependence of the performance of the chosen technology. If
you choose the other option (other/unknown), the calculation will assume a loss of 8% of power due
to temperature effects (a generic value which has found to be reasonable for temperate climates).

PV power output also depends on the spectrum of the solar radiation. PVGIS can calculate how the
variations of the spectrum of sunlight affects the overall energy production from a PV system. At
the moment this calculation can be done for crystalline silicon and CdTe modules. Note that this
calculation is not yet available when using the NSRDB solar radiation database.

- `peakpower`

This is the power that the manufacturer declares that the PV array can produce under standard test
conditions (STC), which are a constant 1000W of solar irradiation per square meter in the plane of
the array, at an array temperature of 25°C. The peak power should be entered in kilowatt-peak (kWp).
If you do not know the declared peak power of your modules but instead know the area of the modules
and the declared conversion efficiency (in percent), you can calculate the peak power as
power = area \* efficiency / 100.

Bifacial modules: PVGIS doesn't make specific calculations for bifacial modules at present. Users
who wish to explore the possible benefits of this technology can input the power value for Bifacial
Nameplate Irradiance. This can also be can also be estimated from the front side peak power P_STC
value and the bifaciality factor, φ (if reported in the module data sheet) as:
P_BNPI = P_STC \* (1 + φ \* 0.135). NB this bifacial approach is not appropriate for BAPV or BIPV
installations or for modules mounting on a N-S axis i.e. facing E-W.

- `loss`

The estimated system losses are all the losses in the system, which cause the power actually
delivered to the electricity grid to be lower than the power produced by the PV modules. There are
several causes for this loss, such as losses in cables, power inverters, dirt (sometimes snow) on
the modules and so on. Over the years the modules also tend to lose a bit of their power, so the
average yearly output over the lifetime of the system will be a few percent lower than the output
in the first years.

We have given a default value of 14% for the overall losses. If you have a good idea that your value
will be different (maybe due to a really high-efficiency inverter) you may reduce this value a little.

- `mountingplace`

For fixed (non-tracking) systems, the way the modules are mounted will have an influence on the
temperature of the module, which in turn affects the efficiency. Experiments have shown that if the
movement of air behind the modules is restricted, the modules can get considerably hotter
(up to 15°C at 1000W/m2 of sunlight).

In PVGIS there are two possibilities: free-standing, meaning that the modules are mounted on a rack
with air flowing freely behind the modules; and building- integrated, which means that the modules
are completely built into the structure of the wall or roof of a building, with no air movement
behind the modules.

Some types of mounting are in between these two extremes, for instance if the modules are mounted on
a roof with curved roof tiles, allowing air to move behind the modules. In such cases, the
performance will be somewhere between the results of the two calculations that are possible here.

- `userhorizon`

Elevation of horizon in degrees, at equally spaced azimuth clockwise from north. In the user horizon
data each number represents the horizon height in degrees in a certain compass direction around the
point of interest. The horizon heights should be given in a clockwise direction starting at North;
that is, from North, going to East, South, West, and back to North. The values are assumed to
represent equal angular distance around the horizon. For instance, if you have 36 values, the first
point is due north, the next is 10 degrees east of north, and so on, until the last point, 10
degrees west of north.

![Userhorizon PVGIS](../_static/horizon_eyefish_en.png)

Most of the configuration options are in line with the
[PVLib](https://pvlib-python.readthedocs.io/en/stable/_modules/pvlib/iotools/pvgis.html) definition
for PVGIS data.

Detailed definitions from **PVLib** for PVGIS data.

- `surface_tilt`:

Tilt angle from horizontal plane.

![Tilt PVGIS](../_static/slope.gif)

- `surface_azimuth`

Orientation (azimuth angle) of the (fixed) plane. Clockwise from north (north=0, east=90, south=180,
west=270). This is offset 180 degrees from the convention used by PVGIS.

![Azimuth PVGIS](../_static/azimuth.gif)

### PVForecastAkkudoktor Provider

The `PVForecastAkkudoktor` provider calculates the PV power forecast inside EOS from
Open-Meteo weather with pvlib (see "Local Open-Meteo/pvlib backend" below). It does not need an
account or an API key. The online forecast service of **Akkudoktor.net** is
only used if `pvforecast.akkudoktor.backend` is set to `"remote"` explicitly.

The following prediction configuration options of the PV system must be set:

- `general.latitude`: Latitude in decimal degrees, between -90 and 90, north is positive (ISO 19115) (°)"
- `general.longitude`: Longitude in decimal degrees, within -180 to 180 (°)

For each plane of the PV system the following configuration options must be set:

- `pvforecast.planes[].surface_tilt`: Tilt angle from horizontal plane. Ignored for two-axis tracking.
- `pvforecast.planes[].surface_azimuth`: Orientation (azimuth angle) of the (fixed) plane.
                                         Clockwise from north (north=0, east=90, south=180, west=270).
- `pvforecast.planes[].userhorizon`: Elevation of horizon in degrees, at equally spaced azimuth clockwise from north.
- `pvforecast.planes[].inverter_paco`: AC power rating of the inverter. [W]
- `pvforecast.planes[].peakpower`: Nominal power of PV system in kW.

Example:

```Python
{
  "general": {
    "latitude": 50.1234,
    "longitude": 9.7654
  },
  "pvforecast": {
    "provider": "PVForecastAkkudoktor",
    "planes": [
      {
        "peakpower": 5.0,
        "surface_azimuth": 170,
        "surface_tilt": 7,
        "userhorizon": [20, 27, 22, 20],
        "inverter_paco": 10000
      },
      {
        "peakpower": 4.8,
        "surface_azimuth": 90,
        "surface_tilt": 7,
        "userhorizon": [30, 30, 30, 50],
        "inverter_paco": 10000
      },
      {
        "peakpower": 1.4,
        "surface_azimuth": 140,
        "surface_tilt": 60,
        "userhorizon": [60, 30, 0, 30],
        "inverter_paco": 2000
      },
      {
        "peakpower": 1.6,
        "surface_azimuth": 185,
        "surface_tilt": 45,
        "userhorizon": [45, 25, 30, 60],
        "inverter_paco": 1400
      }
    ]
  }
}
```

#### Local Open-Meteo/pvlib backend

`PVForecastAkkudoktor` calculates PV output locally by default
(`akkudoktor.backend = "local"`). The online forecast service
`https://api.akkudoktor.net/forecast` is overloaded and rejects some orientations, e.g. azimuth 0
of a south roof. EOS no longer uses it unless you opt in with `akkudoktor.backend = "remote"`; it
then logs a warning at every update. A configuration file saved by EOS holds no `backend` entry as
long as the default applies, so existing installations switch to the local backend with an update.
To use the remote service anyway, set:

```json
{
  "pvforecast": {
    "provider": "PVForecastAkkudoktor",
    "akkudoktor": {
      "backend": "remote"
    }
  }
}
```

The local backend needs no extra settings. Its common options are:

```json
{
  "pvforecast": {
    "provider": "PVForecastAkkudoktor",
    "akkudoktor": {
      "backend": "local",
      "resolution_minutes": 15,
      "calibration_enabled": false
    }
  }
}
```

Configure `general.latitude`, `general.longitude` and `pvforecast.planes` as
usual. The local PVWatts model uses plane peak power, tilt, azimuth, horizon,
tracking, mounting, losses and inverter power. It limits every plane to its own
`inverter_paco`, also if several planes share an inverter. It does not use the CEC module
and inverter names required by `PVForecastPVLib`; that provider remains a
separate option backed by the selected weather provider.

The local backend requests irradiance and weather directly from Open-Meteo,
then computes DC and AC power with pvlib. Both prediction keys retain their
units of **W**. Fifteen-minute power samples represent 0.25 hours when converted
to Wh by an optimizer. Hourly consumers obtain the hourly mean power. Neither
backend selects or changes the optimization algorithm or the legacy `/optimize`
request schema.

Open-Meteo radiation timestamps label the preceding interval. By default EOS
shifts them to interval starts and uses the interval midpoint for solar position.
Native 15-minute weather is available in Central Europe and North America;
elsewhere Open-Meteo interpolates hourly weather. See the
[Open-Meteo API documentation](https://open-meteo.com/en/docs).

Set `calibration_enabled` to true and configure cumulative PV production meter
keys in `measurement.pv_production_emr_keys` to fit the model against measurements.
Calibration preserves daily energy while optionally correcting the intraday
azimuth shape, clamps correction factors and respects inverter capacity.
Hourly meters are fitted hourly; native quarter-hour meters retain their cadence.
Readings marked invalid or unavailable do not count for the meter cadence.
Meters may report at any time stamps: each interval gets the energy interpolated at its
boundaries. With several PV meters only the period all of them report is fitted, and
intervals a meter does not fully cover (a reset, or a gap longer than
`measurement.emr_max_gap_seconds` or the channel's `max_gap_seconds`, see the meter gaps
in the measurement documentation) are skipped.
Intervals for which Open-Meteo lacks irradiance data are skipped too, here and in the
snow feedback below. Gaps of up to an hour are interpolated and stay in use.
On a forecast day with such a longer gap, the known hours are corrected with the factors of their
azimuth only, because the energy of the whole day is not known.
Probable outage or curtailment days are excluded by default, also if such a gap leaves only
a few known hours of the day. The known hours are compared with the same hours of the complete
healthy days. Without sufficient
usable measurements the uncalibrated physical model is used.

##### Snow on the modules

Set `snow_enabled` to true to model snow lying on the modules. The local backend
then also requests hourly `snowfall` and `snow_depth` from Open-Meteo and runs the
NREL snow coverage model (`pvlib.snow.coverage_nrel`) per plane: heavy snowfall
covers the modules, warmth and sunshine let the snow slide off, and the modules
count as clear once the ground snow depth drops below `snow_threshold_depth_cm`.
The forecast is reduced by the covered fraction. No state is stored between runs;
every update replays the last `snow_lookback_days` of weather to rebuild the
current coverage.

The weather model alone often misjudges how long snow stays on the modules. With
`measurement.pv_production_emr_keys` configured (cumulative meter readings in
kWh), `snow_feedback_enabled` corrects the coverage with the measured production
of the past hours:

- Production above the snow model clears the coverage at once.
- Production far below the clean-module model (less than `snow_detection_ratio`)
  raises the coverage, but only while snow is plausible: snow lies on the ground
  or the model already holds some coverage. Low production on a snow-free day
  (curtailment, an inverter fault) is ignored.
- Persisting snow also slows the modelled slide rate. This fades back with
  `snow_feedback_memory_hours`, so a warm night after a covered day still clears
  the modules in the forecast.
- Snow that the measurements confirmed (at least 20 % coverage) survives a dip in
  the modelled ground snow depth: weather models switch their snow depth between
  runs, often for hours without any melt. The coverage then only falls through
  the slide model, through production that shows clearer modules, through fresh
  snowfall, or once the modelled ground has been snow-free for twice
  `snow_feedback_memory_hours` in a row. On flat modules, which the slide model
  clears slowly, the forecast after a thaw can therefore keep some snow until
  the first daylight measurement shows the clean modules.

Intervals with possible snow are excluded from the calibration fit, so snow is
never learned as a permanent model loss. Meter jumps larger than the plant can
produce are ignored. For hours without irradiance data the snow model assumes the mean
irradiance of the other days at the same time of day, or darkness if none is known.

```json
{
  "pvforecast": {
    "provider": "PVForecastAkkudoktor",
    "akkudoktor": {
      "backend": "local",
      "snow_enabled": true
    }
  },
  "measurement": {
    "pv_production_emr_keys": ["pv_production_emr"]
  }
}
```

Transient weather errors are retried. If an update still fails, existing usable
AC forecasts are retained; a cold start or expired-only forecast reports the
error. Retention does not extend the available forecast horizon. Calibration and
forecast settings are listed in the generated PV configuration reference.

Feature-branch configurations using `PVForecastAkkudoktorLocal` and
`provider_settings.PVForecastAkkudoktorLocal` migrate to the public provider ID
and `akkudoktor.backend = "local"`. Explicit current `akkudoktor` values take
precedence over legacy values. Invalid local settings fail validation instead
of being silently dropped during file migration.

### PVForecastVrm Provider

The `PVForecastVrm` provider retrieves pv power forecast data from the Victron Remote Management
(VRM) API by Victron Energy. To receive forecasts, the system data must be configured under Dynamic
ESS in the VRM portal. To query the forecasts, an API token is required, which can also be created
in the VRM portal under Preferences. This token must be stored in the EOS configuration along with
the VRM-Installations-ID (site_id).

```python
    {
        "pvforecast": {
            "provider": "PVForecastVrm",
            "vrm": {
                "token": "dummy-token",
                "site_id": 12345
            }
        }
    }
```

The prediction keys for the PV forecast data are:

- `pvforecast_dc_power`: Total DC power (W).

### PVForecastImport Provider

The `PVForecastImport` provider is designed to import PV forecast data from a file or a JSON
string. An external entity should update the file or JSON string whenever new prediction data
becomes available.

The prediction keys for the PV forecast data are:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

The PV forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>. The data source can be given in the
`import_file_path` or `import_json` configuration option.

The data may additionally or solely be provided by the
**PUT** `/v1/prediction/import/PVForecastImport` endpoint.

### PVForecastPVLib Provider

The `PVForecastPVLib` provider calculates PV power forecasts locally using the
[PVLib](https://pvlib-python.readthedocs.io/) simulation library. Unlike the
API-based providers, no external forecast service is required. The provider
uses the configured PV system geometry together with the weather prediction
(`weather_ghi`, `weather_dni`, `weather_dhi`, `weather_temp_air`, etc.) to
simulate the expected DC module power and AC inverter output.

The provider supports multiple PV planes and automatically sums their power.
Planes that share the same `inverter_paco` feed a single physical inverter:
their combined AC output is clipped to that rating, so the forecast never
exceeds the inverter's AC power rating. Planes with different ratings are
treated as separate inverters, and planes without a rating are not clipped.
The configured system loss (`planes[].loss`, percent) is applied to both DC
and AC output as a factor of `1 - loss / 100`, with the same semantics as
`PVForecastAkkudoktorLocal`.
Module and inverter models are selected from the CEC database by name or by
their nominal power rating. AkkudoktorEOS automatically generates and caches
the required CEC databases on first use by combining the current SAM database,
legacy PVLib entries, and the additional EMHASS models. It generates them again on
the next use after an update that changes one of these sources, so new models become
available. If that fails, e.g. because the data folder is read-only, EOS logs a warning
and keeps using the existing databases.

The forecast ends with the weather data. If they do not cover the prediction horizon, EOS logs a
warning, and the time behind them has no PV forecast.

The following prediction keys are provided:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

While the sun is below the `userhorizon` of a plane, the plane gets the diffuse light only, as with
the local backend of `PVForecastAkkudoktor`. When the horizon blocks the sun, the sky model spreads
the bright area around the sun across the sky. This can increase the predicted power while the sun is
behind a plane, especially for planes to the north in winter.

Currently, the configuration option `optimalangles` and tracking systems
(`trackingtype != 0`) are ignored. If no `albedo` is configured, a default value of `0.2` is used.

### PVForecastPVNode Provider

The `PVForecastPVNode` provider retrieves native 15-minute PV power forecasts from the
[pvnode.com](https://pvnode.com) V2 API. Register a site in the pvnode web app and store the API
key together with the site id in the EOS configuration (saved-site mode). Alternatively, leave the
site id empty to send the configured `planes` geometry inline.

```python
    {
        "pvforecast": {
            "provider": "PVForecastPVNode",
            "pvnode": {
                "api_key": "your-pvnode-key",
                "site_id": "your-site-id",
                "forecast_days": 2
            }
        }
    }
```

The prediction keys for the PV forecast data are:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

### PVForecastForecastSolar Provider

The `PVForecastForecastSolar` provider retrieves PV power forecasts from the free
[Forecast.Solar](https://forecast.solar) API. No API key is required for the public endpoint; an
optional key raises the rate limit. The location is taken from `general.latitude`/`longitude` and
the system geometry from the configured `planes` (one request per plane).

The provider integrates Forecast.Solar's instantaneous power samples into 15-minute
interval-average W before summing the planes. Sunrise and sunset retain their actual
timestamps during integration; explicit zero boundaries establish nighttime zeros within
each forecast day. Missing daylight samples, invalid values, and unavailable days remain
missing. OHMRAKEL42 converts the averages to Wh for its configured 15-minute or hourly slots.
Refreshing the provider replaces older samples and removes unavailable forecast tails.
On the first refresh after upgrading, legacy forecasts with non-aligned timestamps are
cleared, including history, so they cannot distort cadence detection. Later refreshes
retain the normalized history.

```python
    {
        "pvforecast": {
            "provider": "PVForecastForecastSolar",
            "forecastsolar": {
               "api_key": null
            }
        }
    }
```

The prediction keys for the PV forecast data are:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

### PVForecastSolcast Provider

The `PVForecastSolcast` provider retrieves PV power forecasts from the
[Solcast](https://solcast.com) rooftop-site API. Register a rooftop site in the Solcast web app and
store the API key together with the resource (site) id in the EOS configuration. Note that the free
tier limits the number of API calls per day.

```python
    {
        "pvforecast": {
            "provider": "PVForecastSolcast",
            "solcast": {
                "api_key": "your-solcast-key",
                "site_id": "your-resource-id"
            }
        }
    }
```

The prediction keys for the PV forecast data are:

- `pvforecast_ac_power`: Total AC power (W).
- `pvforecast_dc_power`: Total DC power (W).

## Weather Prediction

Prediction keys:

- `weather_dew_point`: Dew Point (°C)
- `weather_dhi`: Diffuse Horizontal Irradiance (W/m2)
- `weather_dni`: Direct Normal Irradiance (W/m2)
- `weather_feels_like`: Feels Like (°C)
- `weather_fog`: Fog (%)
- `weather_frost_chance`: Chance of Frost
- `weather_ghi`: Global Horizontal Irradiance (W/m2)
- `weather_high_clouds`: High Clouds (% Sky Obscured)
- `weather_low_clouds`: Low Clouds (% Sky Obscured)
- `weather_medium_clouds`: Medium Clouds (% Sky Obscured)
- `weather_ozone`: Ozone (du)
- `weather_precip_amt`: Precipitation Amount (mm)
- `weather_precip_prob`: Precipitation Probability (%)
- `weather_preciptable_water`: Precipitable Water (cm)
- `weather_precip_type`: Precipitation Type
- `weather_pressure`: Pressure (mb)
- `weather_relative_humidity`: Relative Humidity (%)
- `weather_temp_air`: Temperature (°C)
- `weather_total_clouds`: Total Clouds (% Sky Obscured)
- `weather_visibility`: Visibility (m)
- `weather_wind_direction`: Wind Direction (°)
- `weather_wind_speed`: Wind Speed (kmph)

Configuration options:

- `weather`: General weather configuration.

  - `provider`: Load provider id of provider to be used.

    - `BrightSky`: Retrieves from [BrightSky](https://api.brightsky.dev).
    - `ClearOutside`: Retrieves from [ClearOutside](https://clearoutside.com/forecast).
    - `OpenMeteo`: Retrieves from [OpenMeteo](https://api.open-meteo.com/v1/forecast).
    - `WeatherImport`: Imports from a file or JSON string or by endpoint data provision.

  - `weatherimport.import_file_path`: Path to the file to import weatherforecast data from.
  - `weatherimport.import_json`: JSON string, dictionary of weather forecast value lists.

### BrightSky Provider

The `BrightSky` provider retrieves the weather forecast data directly from
[**BrightSky**](https://api.brightsky.dev).

The provider provides forecast data for the following prediction keys:

- `weather_dew_point`: Dew Point (°C)
- `weather_ghi`: Global Horizontal Irradiance (W/m2)
- `weather_precip_amt`: Precipitation Amount (mm)
- `weather_precip_prob`: Precipitation Probability (%)
- `weather_pressure`: Pressure (mb)
- `weather_relative_humidity`: Relative Humidity (%)
- `weather_temp_air`: Temperature (°C)
- `weather_total_clouds`: Total Clouds (% Sky Obscured)
- `weather_visibility`: Visibility (m)
- `weather_wind_direction`: Wind Direction (°)
- `weather_wind_speed`: Wind Speed (kmph)

### ClearOutside Provider

The `ClearOutside` provider retrieves the weather forecast data directly from
[**ClearOutside**](https://clearoutside.com/forecast).

The provider provides forecast data for the following prediction keys:

- `weather_dew_point`: Dew Point (°C)
- `weather_dhi`: Diffuse Horizontal Irradiance (W/m2)
- `weather_dni`: Direct Normal Irradiance (W/m2)
- `weather_feels_like`: Feels Like (°C)
- `weather_fog`: Fog (%)
- `weather_frost_chance`: Chance of Frost
- `weather_ghi`: Global Horizontal Irradiance (W/m2)
- `weather_high_clouds`: High Clouds (% Sky Obscured)
- `weather_low_clouds`: Low Clouds (% Sky Obscured)
- `weather_medium_clouds`: Medium Clouds (% Sky Obscured)
- `weather_ozone`: Ozone (du)
- `weather_precip_amt`: Precipitation Amount (mm)
- `weather_precip_prob`: Precipitation Probability (%)
- `weather_preciptable_water`: Precipitable Water (cm)
- `weather_precip_type`: Precipitation Type
- `weather_pressure`: Pressure (mb)
- `weather_relative_humidity`: Relative Humidity (%)
- `weather_temp_air`: Temperature (°C)
- `weather_total_clouds`: Total Clouds (% Sky Obscured)
- `weather_visibility`: Visibility (m)
- `weather_wind_direction`: Wind Direction (°)
- `weather_wind_speed`: Wind Speed (kmph)

### OpenMeteo Provider

The `OpenMeteo` provider retrieves the weather forecast data directly from
[**OpenMeteo**](https://api.open-meteo.com/v1/forecast).

The provider provides forecast data for the following prediction keys:

- `weather_dew_point`: Dew Point (°C)
- `weather_dhi`: Diffuse Horizontal Irradiance (W/m2)
- `weather_dni`: Direct Normal Irradiance (W/m2)
- `weather_feels_like`: Feels Like (°C)
- `weather_ghi`: Global Horizontal Irradiance (W/m2)
- `weather_high_clouds`: High Clouds (% Sky Obscured)
- `weather_low_clouds`: Low Clouds (% Sky Obscured)
- `weather_medium_clouds`: Medium Clouds (% Sky Obscured)
- `weather_precip_amt`: Precipitation Amount (mm)
- `weather_precip_prob`: Precipitation Probability (%)
- `weather_pressure`: Pressure (mb)
- `weather_relative_humidity`: Relative Humidity (%)
- `weather_temp_air`: Temperature (°C)
- `weather_total_clouds`: Total Clouds (% Sky Obscured)
- `weather_visibility`: Visibility (m)
- `weather_wind_direction`: Wind Direction (°)
- `weather_wind_speed`: Wind Speed (kmph)

The irradiance keys hold Open-Meteo's instantaneous values at each hour
(`shortwave_radiation_instant`, `direct_normal_irradiance_instant`,
`diffuse_radiation_instant`), like the irradiance the BrightSky and ClearOutside providers
derive from the cloud cover at each record time. Open-Meteo's plain radiation
variables are means over the preceding hour, and its `direct_radiation` is the beam on the
horizontal plane, not the direct normal irradiance.

### WeatherImport Provider

The `WeatherImport` provider is designed to import weather forecast data from a file or a JSON
string. An external entity should update the file or JSON string whenever new prediction data
becomes available.

The prediction keys for the weather forecast data are:

- `weather_dew_point`: Dew Point (°C)
- `weather_dhi`: Diffuse Horizontal Irradiance (W/m2)
- `weather_dni`: Direct Normal Irradiance (W/m2)
- `weather_feels_like`: Feels Like (°C)
- `weather_fog`: Fog (%)
- `weather_frost_chance`: Chance of Frost
- `weather_ghi`: Global Horizontal Irradiance (W/m2)
- `weather_high_clouds`: High Clouds (% Sky Obscured)
- `weather_low_clouds`: Low Clouds (% Sky Obscured)
- `weather_medium_clouds`: Medium Clouds (% Sky Obscured)
- `weather_ozone`: Ozone (du)
- `weather_precip_amt`: Precipitation Amount (mm)
- `weather_precip_prob`: Precipitation Probability (%)
- `weather_preciptable_water`: Precipitable Water (cm)
- `weather_precip_type`: Precipitation Type
- `weather_pressure`: Pressure (mb)
- `weather_relative_humidity`: Relative Humidity (%)
- `weather_temp_air`: Temperature (°C)
- `weather_total_clouds`: Total Clouds (% Sky Obscured)
- `weather_visibility`: Visibility (m)
- `weather_wind_direction`: Wind Direction (°)
- `weather_wind_speed`: Wind Speed (kmph)

The weather forecast data must be provided in one of the formats described in
<project:#prediction-import-providers>. The data source can be given in the
`import_file_path` or `import_json` configuration option.

The data may additionally or solely be provided by the
**PUT** `/v1/prediction/import/WeatherImport` endpoint.
