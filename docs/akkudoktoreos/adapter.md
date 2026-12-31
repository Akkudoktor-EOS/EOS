% SPDX-License-Identifier: Apache-2.0
(adapter-page)=

# Adapter

Adapters provide simplyfied integrations for home energy management systems. Besides
the standard REST interface of EOS, the adapters extend EOS by specific integration
interfaces for Home Assistant, NodeRED and MQTT.

:::{admonition} Warning
:class: warning
Adapter execution is part of the energy management run. The adapters are only working
properly if cyclic energy management runs are configured. Between two runs they also send planned
instructions at their time, see
[timing of an energy management run](../develop/async.md#timing-of-an-energy-management-run).
:::

```{toctree}
:maxdepth: 2
:caption: Adapters

adapter/adapterhomeassistant.md
adapter/adapternodered.md
adapter/adaptermqtt.md

```
