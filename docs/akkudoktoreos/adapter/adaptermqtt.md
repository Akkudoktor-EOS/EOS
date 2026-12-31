% SPDX-License-Identifier: Apache-2.0
(adapter-mqtt-page)=

# MQTT Adapter

The MQTT adapter publishes the current optimization solution values and device instructions to
an MQTT broker after each energy management run. With `ems.mode` `OPTIMIZATION` it also publishes
the instructions of batteries and vehicles at their planned time between two runs. Any MQTT client
can subscribe to them, e.g. Node-RED or another controller. Home Assistant creates entities from
them through
[MQTT discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery):

* with a unique ID, grouped under the device **Akkudoktor EOS**, editable in the UI,
* restored from the broker right after a Home Assistant restart, because all messages are
  retained (entities written through the Home Assistant API are missing until the next energy
  management run).

## Enable the MQTT adapter

Add `MQTT` to `adapter/provider`. Nothing else is needed when EOS runs as a Home Assistant
add-on: the broker address and credentials are taken from the Supervisor, which provides the
official Mosquitto broker add-on if it is installed.

To use another broker, set `adapter/mqtt/host` to its host name or IP address, e.g.
`192.0.2.10`, without scheme or port, and, if needed, `port` (default 1883), `username` and
`password`. If `host` is not set, the Supervisor provides the broker, and `port`, `username`
and `password` are ignored. The topic prefixes can be changed with `adapter/mqtt/discovery_prefix` (without a
trailing `/`) and `adapter/mqtt/base_topic`. Changes to the broker and topic settings take effect
at the next energy management run.

By default all keys of the optimization solution (except `date_time`, the start of the interval)
and the instructions of all devices are published. Restrict them with
`adapter/mqtt/solution_keys`, e.g. `["costs_amt"]`, and `adapter/mqtt/device_ids`, e.g.
`["battery1", "ev11"]`. With an empty list `[]`, none of them is published.

### Several EOS instances on one broker

Give each EOS instance its own `adapter/mqtt/base_topic`, e.g. `eos` for production and
`eos_test` for a test instance. The base topic also sets the node ID of the discovery topics and
the unique IDs, so Home Assistant creates separate entities for each instance, grouped under the
devices "Akkudoktor EOS" and "Akkudoktor EOS (eos_test)". With the same base topic both
instances write one entity, and its state follows whichever instance published last.

The node ID is the base topic with every character other than letters, digits, `_` and `-`
replaced by `_`, e.g. `site_eos` for `site/eos`; base topics that differ only in these
characters give the same node ID. With the default base topic `eos` the discovery topics are
`homeassistant/sensor/eos/<object_id>/config` and the unique IDs `akkudoktor_eos_<object_id>`.
Changing the base topic of an existing installation creates new entities; clear the retained
topics of the old base topic as described below.

All instances request the same entity IDs, e.g. `sensor.eos_battery1`. Home Assistant gives the
entities of the instance that publishes second a `_2` suffix, e.g. `sensor.eos_battery1_2`.
Rename them in Home Assistant if needed (Settings → Devices & services → Entities, open the entity,
then the settings, and change the entity ID).

## Together with the Home Assistant adapter

While `MQTT` is selected and `adapter/mqtt/homeassistant_discovery` is set (the default), the
[Home Assistant adapter](#adapter-homeassistant-page) still reads configuration and measurement
entities from Home Assistant, but does not write the entities the MQTT adapter publishes through
the Home Assistant API. While the broker is unreachable or refuses the login, or if no broker is
known (no `host` and EOS does not run as a Home Assistant add-on), it writes them through the API
as before. The MQTT entities get the same entity IDs, e.g. `sensor.eos_battery1` and `sensor.eos_costs_amt`, so
automations and template sensors keep working (Home Assistant 2025.10 or later, which supports
`default_entity_id`).

The entity selection of the Home Assistant adapter (`solution_entity_ids`,
`device_instruction_entity_ids`) does not apply to the MQTT adapter: set
`adapter/mqtt/solution_keys` and `adapter/mqtt/device_ids` to publish the same entities. Entities
selected in the Home Assistant adapter that the MQTT adapter does not publish, e.g. `date_time`,
are still written through the API.

:::{admonition} Note
:class: note
When switching an existing installation to MQTT, Home Assistant may find the entity IDs taken by
the entities written through the API and create the MQTT entities with a `_2` suffix, e.g.
`sensor.eos_battery1_2`. The same happens if the broker could not be reached when switching: the
Home Assistant adapter then writes the entities through the API. It also applies when a key or
device is added to `adapter/mqtt/solution_keys` or `adapter/mqtt/device_ids` later.

A restart of Home Assistant does not remove the suffix: it removes the states written through
the API, but the entity registry keeps the ID with `_2`. Once MQTT works and the state written
through the API is gone (after a Home Assistant restart), rename the MQTT entity to the ID
without the suffix: Settings → Devices & services → Entities, open the entity, then the settings,
and change the entity ID, e.g. from `sensor.eos_battery1_2` to `sensor.eos_battery1`.
:::

To switch back, remove `MQTT` from `adapter/provider` and clear the retained topics, e.g. with
`mosquitto_pub -r -n -t <topic>` for each `homeassistant/sensor/<node_id>/<object_id>/config` and
`eos/<object_id>/...` topic. Home Assistant then removes the MQTT entities and the Home Assistant
adapter writes the entity IDs through the API again.

For a broker that Home Assistant does not use, e.g. one for Node-RED only, unset
`adapter/mqtt/homeassistant_discovery`. EOS then sends no discovery messages, and the Home
Assistant adapter keeps writing its entities through the API. If discovery messages were sent
before, clear them as described above, otherwise Home Assistant keeps the MQTT entities.

## Topics

All messages use QoS 1 and are retained. `<object_id>` is `eos_` followed by the solution key or
the device ID, e.g. `eos_costs_amt` or `eos_battery1`. The table shows the default topics:
`homeassistant` is `adapter/mqtt/discovery_prefix`, `eos` is `adapter/mqtt/base_topic`, and
`<node_id>` is derived from the base topic (`eos` by default, see
[Several EOS instances on one broker](#several-eos-instances-on-one-broker)). The unique ID of an
entity is `akkudoktor_<node_id>_<object_id>`, e.g. `akkudoktor_eos_eos_battery1`.

| Topic                                          | Content                                   |
| ---------------------------------------------- | ----------------------------------------- |
| `homeassistant/sensor/<node_id>/<object_id>/config` | Discovery configuration (if enabled) |
| `eos/<object_id>/state`                        | Entity state                              |
| `eos/<object_id>/attributes`                   | Attributes as JSON                        |
| `eos/status`                                   | `online`, or `offline` (last will)        |

The state of a device instruction is its operation mode, e.g. `self_consumption`. Its
attributes are `operation_mode_factor` and, if set, `peak_shaving_threshold_w`. The state of a
solution key is its value for the current interval. An unknown state is sent as `None`. If
there is no valid solution, e.g. after a failed run, no solution values are published and the
last ones stay on the broker.

The entities belong to the device "Akkudoktor EOS" and are named after the object ID without
`eos_`, e.g. "Akkudoktor EOS costs amt". Solution keys ending in `_energy_wh`, `_amt` or
`_factor` are numeric sensors with `state_class: measurement` (and the unit `Wh` for
`_energy_wh`), so Home Assistant keeps history graphs and long-term statistics for them.

The entity `eos_last_update` (a time stamp, `sensor.eos_last_update`) is the time of the last run
that published values. Use it to detect an outdated plan: after a Home Assistant restart
`last_changed` shows the restart time, not the age of the values. The other entities carry no
time: an unchanged value gives unchanged messages, so Home Assistant sees no change and an
automation that reacts to an instruction does not run again (and does not write to the device
again) when the plan has not changed.

`eos/status` is not used as availability of the entities: a restart of EOS does not make the
entities unavailable. The last plan stays valid until it is replaced or outdated.

The discovery configuration is sent with every run. When the solution no longer contains a key,
e.g. of a removed device or a PV charge limit that no longer applies, its state is sent once as
`None`, unless EOS was restarted or used another broker or base topic in between. The retained
messages of a key or device that is no longer published stay on the broker, and the entity keeps
this last state in Home Assistant.
Remove it by clearing its discovery topic, e.g.
`mosquitto_pub -r -n -t homeassistant/sensor/<node_id>/<object_id>/config`.

## Broker outages

While the broker is unreachable, EOS logs one warning and publishes nothing. The entities keep
their last value, and the Home Assistant adapter, if selected, writes them through the API. EOS
waits at most 30 seconds between connection attempts. The first energy management run after it
has reconnected publishes the current values. EOS connects without TLS.

If the broker is already unreachable when EOS connects for the first time, values published before
the connection attempt fails are sent once the broker is back; `eos_last_update` shows their age.

If the broker refuses the login, EOS logs an error and asks the Supervisor for the broker again
at a later run, at most once a minute.
