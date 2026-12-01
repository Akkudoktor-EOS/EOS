% SPDX-License-Identifier: Apache-2.0

# 0012. Use OHMRAKEL42 for all energy planning

Scheduled planning and both optimization request formats use OHMRAKEL42. A
single planner applies the same device physics, constraints and objective to
each run. Keeping additional planning backends would require maintaining and
verifying different implementations of those rules.

The EMS calls the planner directly. Compatibility belongs at the boundaries. Configuration migration translates former settings, and REST handlers translate
historical requests and responses. An old algorithm name identifies a wire
format. It cannot select another solver. The native result remains available for
plans that exceed the capabilities of an older format.

See the [upgrade guide](../akkudoktoreos/upgrade-ohmrakel42.md) for the
supported routes and representations.
