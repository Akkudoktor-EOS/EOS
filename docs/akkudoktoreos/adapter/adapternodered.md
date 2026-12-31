% SPDX-License-Identifier: Apache-2.0
(adapter-nodered-page)=

# Node-RED Adapter

The Node-RED adapter provides a **bidirectional interface** between
**NodeRED** and the **Akkudoktor-EOS (EOS)** energy optimisation system.

It allows EOS to:

* **Provide** control instructions via HTTP-IN Node
* **Receive** measurements and device states via Node-RED
  (The HTTP-IN Node "eos_data_acquisition" is NOT yet functional)

This adapter enables a handover of the EOS control instructions (EV, battery & home appliance)
for the current timeslot via Node-RED to any desired integration,
while keeping EOS **device simulations and optimisation
logic decoupled from other implementations**.

## 1. Exchanging data between EOS and Node-RED

### Basic concept

EOS **receives** e.g. measurements via HTTP-IN by Node-RED before each energy management run.
(The HTTP-IN Node "eos_data_acquisition" is NOT yet functional)

EOS **provides control instructions** via HTTP-IN to Node-RED after each successful optimisation
run, and with `ems.mode` `OPTIMIZATION` also at the planned time of an instruction between two runs.
Between two runs the message has no keys of home appliances, as only a run starts or stops them.
After a failed run EOS has no new instructions and does not withdraw the last ones: the later
instructions of the last successful plan are still sent, until that plan expires. Check
`generated_at` of `GET /v1/energy-management/plan` before a flow relies on them.

Typical use cases with Node-RED:

* optimal for heterogeneous systems
* Automations and scripts
* Device or manufacturer integrations
* Debugging and validation

### Configuration steps in EOS

#### 1. Enable and configure the Node-RED adapter

EOS must be configured with access to the Node-RED instance in Config->adapter.

* prerequisite is an already installed and running Node-RED instance
* adapter.nodered.host: 192.168.1.109 (example IP of your Node-RED instance)
* adapter.nodered.port: 1880 (default)
* adapter.provider: ["NodeRED"]

#### 2. Run energy optimisation

Before the run, EOS receives:

* EOS receives measurement values via HTTP-IN "eos_data_acquisition" before optimisation.
  (The HTTP-IN Node "eos_data_acquisition" is NOT yet functional)

After the run, EOS provides:

* The device instruction and solution entities for the current time slot via HTTP-IN "Control Dispatch".

### Configuration steps in NodeRED

#### 1. Create Node-RED flow with nodes for processing

* EOS Control Disptach

![My Picture](../../_static/EOS_Control_Dispatch_Part-1.png)
![My Picture](../../_static/EOS_Control_Dispatch_Part-2.png)
![My Picture](../../_static/EOS_Control_Dispatch_Part-3.png)
![My Picture](../../_static/EOS_Control_Dispatch_Part-4.png)

## 2. Data obtained *from EOS*

### 2.1 Device instruction (Control Dispatch)

After each energy optimisation run, EOS produces **device instructions** for the
controlled resources. With `ems.mode` `OPTIMIZATION`, it also sends them at their planned time
between two runs, then without the keys of home appliances.

E.g.:
`{"battery1_op_mode":"SELF_CONSUMPTION","battery1_op_factor":1,"ev11_op_mode":"IDLE","ev11_op_factor":1,"homeappliance1_op_mode":"RUN","homeappliance1_op_factor":1}`

* The **entity state** represents the device's selected **operation mode**.
* **Entity attributes** provide additional parameters for the operation mode, such as:

  * `operation_mode_factor`
  * `<resource>_peak_shaving_threshold_w` (battery with `adapter_supports_peak_shaving` only: with
    a grid import limit, and inside the reserve windows of a battery with a reserve, where it
    changes with every time step; without the value no threshold applies)
  * `<resource>_pv_charge_limit_w` (battery with `adapter_supports_pv_charge_limit` only)
  * Power or rate limits
  * Mode-specific control parameters

## 3. Data retrieved by EOS via Node-RED

"Under construction".

## 4. Further processing of EOS data

Once published, EOS data can be used in any needed scenario:

* Used as triggers or conditions in automations
* Mapped to device-specific services or integrations
* Visualised in dashboards
* Compared with measured values for monitoring and validation

EOS does **not** directly control devices.
It provides **structured optimisation results**, while your tool of choice remains
responsible for executing the actual control actions.

## 5. Calling the planner from an external Node-RED schedule

An existing Node-RED scheduler can call `POST /v1/optimize` with device SoC and
forecast overrides. Hardware settings and the desired charging target remain in EOS
configuration. See the [upgrade guide](../upgrade-ohmrakel42.md) for the request contract.

### Reuse the latest available EV SoC

Some vehicle integrations store a new database row only when the battery percentage
changes. A parked vehicle can therefore have an older value-change timestamp even
when the database is being read regularly. A fixed 15-minute age limit on that row
can prevent both EV and household planning indefinitely.

Pass the latest available valid EV percentage explicitly in the request's `soc` map
when that is the intended source policy. EOS accepts explicit SoC without requiring
a separate fresh measurement. There is no maximum age for the explicitly supplied
EV SoC, whether measured or read minutes, days or months ago. Keep the latest available
valid stored value; neither its source timestamp nor its last database-read time
should block planning because of age.

Keep the database's original timestamp for diagnostics; rereading the same row does
not make it a newly observed measurement. Validate that the percentage exists and is
within 0 to 100. Apply any stationary-battery freshness policy independently of this
EV value-change timestamp.

### Preserve the charging target when deploying a flow

Store the desired EV charging target in Node-RED flow or node context using
`flow.set()` or `context.set()`, and restore it when the request function initializes.
A property assigned directly to a Function node's `context` wrapper is not stored
through the context API and can be lost when that node is redeployed. Choose a
persistent context store if values must also survive a Node-RED process restart.
Reload the saved target instead of silently defaulting an active order to zero.

With `max_soc_percentage = 100`, a target of `min_soc_percentage = 100` is valid.
Remove an obsolete client-side restriction to values below 100 rather than lowering
the requested target before sending it to EOS.

### Recover missing forecasts after an EOS restart

Prediction retrieval can fail or return no data while EOS is restarting or a provider
is unavailable. An external scheduler that waits for complete raw price coverage
should route both unsuccessful HTTP reads and empty successful reads through its
existing prediction-recovery path. That path calls `POST /v1/prediction/update`, waits
for completion, then reloads the forecast series and checks coverage again.

Rate-limit recovery attempts, for example to at most once every five minutes, and
avoid starting a second run while optimization is busy. The update answers with the
HTTP status 503 if a provider fails; the other providers are updated nevertheless. A
successful update alone does not establish complete forecasts, as a provider can
deliver less data than needed. Only resume planning after the required series cover the
control period. Preserve the site's interval, time zone and actual source timestamps
when checking raw prices, including daylight-saving transition days.

Prediction recovery must not send device commands or change operator permissions.
Keep existing handling for failed or stale plans until a new successful plan arrives.

### Reuse a valid thermal plan during a failed poll

An external heat controller can poll `GET /v1/energy-management/thermal-plan`.
If a poll fails, keep the last accepted proposal only while its local lease and
the EOS plan are valid. A failed poll never renews either deadline. A successful
response that withdraws the plan clears the proposal immediately.

During continuous control, changing only a local fan limit can keep a valid
proposal active. Update the controller revision and fan limit together and
preserve the existing expiry. Keep the existing invalidation rules for changes
to heating permission, the heating operation, or active presence overrides.

Use `heating_allowed` and the temperature bounds from the current interval when
executing the plan. A controller can account for sensor quantization when
choosing between plan tracking and recovery near the lower bound. Keep this
tolerance in the device controller and continue enforcing the upper limit.

### Summary

* **EOS** focuses on **forecasting, simulation, and optimisation**
* **Node-RED** can focus on **moving, processing, integration and execution**

The Node-RED adapter provides a structured interface between EOS and a heterogeneous environment,
allowing flexible integration without coupling EOS to device specifics.
