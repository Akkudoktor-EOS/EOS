---
name: energy-domain
description: Use when working on optimization logic, adapters, controllers, device communication, or power/energy units and sign conventions.
---

# Energy Management and Device Integration

- Keep optimization logic separate from device-specific communication where
  practical.
- Follow existing adapter and controller interfaces.
- Respect the distinction between long-horizon energy optimization and fast
  local device control.
- Handle communication failures, device availability, and invalid measurements
  explicitly.
- Avoid introducing cloud dependencies into workflows intended to operate
  locally.
- **Preserve existing energy sign conventions, units, and conversion
  semantics.** Verify them before changing power, energy, or charging
  behavior.

## Planning and compatibility

- Route periodic runs and optimization requests through OHMRAKEL42. Implement legacy
  request, configuration and response formats at their existing boundaries.
- Validate the control horizon, forecasts, device links and storage limits before
  publishing a plan. If required inputs fail validation, report the cause and keep
  the previous successful plan available.
- Use the fallback defined for the specific input. For example, a missing state of
  charge after checking both the request and recent measurements starts the device
  at 0% and produces a warning. Log the input and its replacement, keep assumptions
  local to the run and use only configured devices.
- Report a heat source skipped for missing data in the solution warnings so
  clients can distinguish it from a heat source scheduled to stay off.

See the [optimizer](../../../docs/akkudoktoreos/optimohmrakel42.md) and the
[upgrade guide](../../../docs/akkudoktoreos/upgrade-ohmrakel42.md) for device and API behavior.
