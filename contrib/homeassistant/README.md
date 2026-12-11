# Read-only EOS energy card

Copy `eos-energy-card.js` to Home Assistant's `www` directory and register it as a
JavaScript module resource. Test on a separate dashboard before rollout.

```yaml
type: custom:eos-energy-card
entity: sensor.your_eos_status
language: en
```

The card uses only HA state updates. It never calls EOS or HA services and needs
no browser-side credentials. A backend status entity must provide:

- state `online` only when the EOS configuration was successfully read;
- `checked_at`: the actual status query timestamp; status older than 120 seconds
  is stale, independently of measurement freshness;
- `ems_mode`: read from EOS configuration, not inferred from plan availability;
- `plan`: original JSON from `/v1/energy-management/plan`, or null;
- `plan_http_status`: actual HTTP status if available, otherwise zero.

Do not use the HA entity update timestamp as a measurement timestamp. The card
currently reports measurement freshness and physical execution as unverified.
Plans require a bounded validity period. Current FRBC recommendations are grouped
per device; other instruction types direct the user to the detailed plan.

For synthetic test cards, set `demo` to `valid`, `future`, `expired`, `missing` or
`offline`. These cards are always labelled as simulations and have no live data.
An optional `url` accepts only same-origin paths. English/German text and the
Home Assistant theme/time zone are supported. Set `test: true` to label an isolated test instance. The default live label means
HA-backed data, not verified actuator execution. This is not a complete
Home Assistant integration or a device controller.

## Backend setup

`eos-status-package.yaml` is a read-only Home Assistant package example. Replace
`YOUR_EOS_HOST` with an address reachable from Home Assistant, then include it
through your existing `homeassistant.packages` configuration. Check configuration
before reloading REST commands and template entities (or restarting HA). Use the
created status entity in the card. Do not expose the unauthenticated EOS API to
the internet. Keep credentials server-side if your reverse proxy needs them.

The reader checks every minute. A missing response does not imply a missing
plan: failed requests report an unknown status, while an explicit HTTP 404 means
no plan is available. The card does not replace EOS setup or a control adapter.

## HACS overview card

For a visual editor and optional solar/grid/battery/price metrics, see the
separate [EOS Overview Card](https://github.com/Wiesel1885/eos-overview-card).
It is an independent, read-only community frontend installed as a HACS custom
repository, not part of the default HACS catalog. This directory retains the
minimal `custom:eos-energy-card` example; the standalone card uses the distinct
`custom:eos-overview-card` type. Neither card enables device control.
