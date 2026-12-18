# Akkudoktor-EOS

Energy forecasts, optimization and energy management plans for local energy devices, and the
AI-assisted workflow used to develop them. Written for contributors and coding agents; where
user-facing docs use another name, it is listed under _Avoid_.

## Optimization

**Optimization parameters**:
The validated device, forecast and operating data that OHMRAKEL42 uses for one planning run.
_Avoid_: optimization input, request parameters

**Fallback value**:
A substitute defined for a specific missing or invalid input, such as the initial state
of charge when both the request and recent measurements lack it.
_Avoid_: dummy value, demo value

## Device control

**Device controller**:
The running link between EOS and one real device that carries out the energy management plan on
it, reports the device's readings, or both. One that only reports readings watches the device and
never changes it on behalf of the plan.
_Avoid_: adapter, driver

**Controller type**:
The kind of device a device controller can drive, which fixes the settings it takes, e.g.
`sma:energy-meter`.
_Avoid_: controller class, driver type

**Shared data key**:
The name `<device_id>:<key>` under which one device controller publishes a current value for
other device controllers to use, e.g. `meter:grid_w`.
_Avoid_: shared key, data point

**Grid connection point meter**:
The energy meter at the point where the installation connects to the public grid. A device that
regulates the power at the grid connection point by itself, such as an inverter holding a grid
setpoint, needs this meter registered in its own setup; a device controller that reads the meter
is a separate link to the same physical meter.
_Avoid_: grid meter, home manager

## Batteries

**Cell**:
The smallest electrochemical unit of a battery, with its own voltage reading. Many cells in series
make up a battery module.
_Avoid_: battery (for a single cell)

**Temperature sensor**:
A temperature probe in a battery module. It measures a group of neighbouring cells, not one cell.
_Avoid_: cell temperature (for a single sensor reading)

**Battery module**:
A housing of cells in series. Battery modules are stacked into a tower.
_Avoid_: pack, block

**Tower**:
A stack of battery modules in series with its own battery management system. Towers of one
battery are connected in parallel.
_Avoid_: stack, string, rack

## AI-assisted development

**Host**:
The contributor's own machine, where the repository is checked out and where changes are reviewed,
run and pushed.

**Sandbox**:
The isolated container in which a coding agent works on the repository.
_Avoid_: container, VM

**Task plan**:
The plan the contributor and the agent agreed on for one task; it is the spec the self-review checks
the change against, unless the change references an issue.
_Avoid_: design note, ticket

**Self-review**:
The agent's advisory review of its own change against the project rules and its spec (the
referenced issue, otherwise the task plan), done before it hands the change over and declared in
the pull request.
_Avoid_: AI review, automated review

**Hard violation**:
A self-review finding that breaches a documented project rule; the agent fixes it before handing
the change over.
_Avoid_: error, blocker

**Judgement call**:
A self-review finding based on a heuristic, such as a code smell or possible scope creep; it is
reported and left to the author.
_Avoid_: warning, nit

**Author review**:
The contributor's own review of the complete change on the host; the deciding review before a pull
request is opened or updated.
_Avoid_: human review, manual review
