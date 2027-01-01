% SPDX-License-Identifier: Apache-2.0
(gridload-page)=

# Grid load index

A local transformer feeds some dozens of houses. At noon their PV can push more power back through it
than it is built for, in the evening heat pumps and wallboxes can draw too much. The grid load index
estimates this load from measurements at house connections. It is off by default.

There are two switches:

1. `gridload.enabled` shows the index. Your plan stays as it is. Start with this one.
2. `gridload.planning.enabled` also lets the planner avoid hours with a loaded transformer, see
   [Planning](#planning). It only has an effect with a model learned from a measurement at the transformer.

## What it can tell and what not

| You have | You get |
|---|---|
| Voltage and power at your grid connection | Impedance of your connection, tap changes of the grid |
| plus rated power, households and PV power of the local grid | An assumed range of the load |
| plus a measurement at the transformer for some weeks | A learned range and a forecast for two days |
| plus measurements of more houses | A narrower learned range |

The first line says nothing about the load of the transformer. The assumed range comes from your
settings. It is wide and never warns of an overload.

**The readings of one house do not tell the load of the transformer.** A low voltage has two possible
causes: a high load of the neighbours, or a lower voltage in front of the transformer. One
measurement can not tell them apart. In simulated grids the same voltage at a house fitted a load of
82 % as well as a feedback of 49 %.

The load is given in percent of the rated power of the transformer. It is positive when the
transformer feeds the houses and negative when they feed back.

## Measurements

EOS needs readings **every 5 to 60 seconds**; every 30 seconds is a good choice. The energy
management reads the values of an adapter only once per run, which is too seldom. Send the readings to the
[measurement endpoints](measurement.md) instead, for example from Home Assistant, Node-RED or a
logger. The sensors need no entry in `measurement.channels` if they report V and W. For a meter in kW
add one with the unit `kW`.

```json
{
  "gridload": {
    "enabled": true,
    "connections": {
      "home": {
        "voltage_keys": ["grid_voltage_l1", "grid_voltage_l2", "grid_voltage_l3"],
        "import_power_keys": ["grid_power"]
      }
    },
    "transformer": {
      "rated_power_kva": 400,
      "households": 60,
      "pv_kwp": 250
    }
  }
}
```

- **Memory:** EOS keeps all readings in memory for `measurement.historic_hours`, two years by default.
  Each time stamp takes 1.5 to 4 kB, depending on the endpoint. That is 4 to 12 MB per day with one
  every 30 seconds, and 27 to 70 MB per day with one every 5 seconds. Send all values of a reading with
  the same time stamp: four sensors with time stamps of their own take four times as much. A shorter
  time is enough for the index, e.g. 720 hours, but it also deletes older readings of all other
  measurements. The index keeps its own quarter-hour values for `gridload.history_days`.
- **Voltage:** one key per phase. With one phase only, EOS can take the load of a neighbour for a tap
  change. Values outside of 184 to 276 V, or 319 to 478 V with `phase_phase`, count as missing.
- **Sources that only send changes** (the default of Home Assistant) have to repeat their value within
  `max_gap_seconds`, at most 900 seconds. Otherwise the value counts as unknown, for example that of an
  export meter that stays at 0 all night.
- **Power:** at the grid connection, import positive. Two separate meters for import and export go
  into `import_power_keys` and `export_power_keys`. A single meter that counts feeding in as positive
  goes into `export_power_keys`, without an import key.
- **Location:** `general.latitude` and `general.longitude` have to be set. EOS needs to know when it is
  dark.
- **Other houses:** add them as further connections. Their readings show when somebody is at home. Use
  them only with the consent of the people who live there.

## Diagnosis of a grid connection

When your own load jumps, the voltage jumps with it. The ratio is the **voltage drop** in V per kW. EOS
takes it from natural load steps of at least 2 kW and removes your own share from the voltage. Steps
that the neighbours can share do not count: those in daylight, when a cloud changes the PV of all
houses, and those at a full quarter hour, when timers and prices switch.

A battery that regulates your grid power to zero hides the load steps from the grid. Then EOS only
finds steps while the battery is empty, full or at its power limit, and it takes longer until the state
is `ready`. Far in the north there is no darkness in summer, and so no steps.

With readings more than about a minute apart the state is `too_slow`: the voltage would follow the power
too late, and the value would be too low. For the same reason send a voltage that changes by 0.1 or 0.2 V,
not only one that changes by 1 V. Loads that mostly pulse, such as a hob, make the value too low as well if
voltage and power are read at different moments.

If the voltage clearly rises with your import, the state is `check_sign`: the power has the wrong sign.
Then move its key to `export_power_keys`, and EOS evaluates the stored readings again. If you correct
the sign at the source instead, give the measurement a new key: the stored readings keep the wrong sign.

The state is `ready` with at least 100 steps and an error of at most 15 %. This takes some weeks. In the
simulation the value was then 5 % off in the median and up to 15 % in nine of ten cases.

**Tap changes** are steps of the voltage that last, come without an own cause and hit all phases alike.
Most of them come from the transformer in the substation that feeds the whole area. They do not tell
the load of the local transformer.

## Range without a measurement at the transformer

The range comes from a balance of power:

- **Lower end:** the feedback is at most 1.25 times the installed PV power times the irradiance, plus
  5 % of the rated power.
- **Upper end:** the peak load of the households, which they do not reach at the same time, plus
  `other_load_kw`.

If you know the voltage in front of the transformer, enter `supply_voltage_pct`. Then the voltage at
the house narrows the range, as soon as the state of this connection is `ready`. Batteries that feed in
at night can exceed the lower end.

The network operator knows the rated power of the transformer. Public registers of generators list
the PV power.

## Learning from a measurement at the transformer

Enter the keys of the measurement in `transformer.load_power_keys`, and in `feedback_power_keys` if
the feedback has a meter of its own. EOS learns after 14 days how the load depends on the time of day,
the weekday, the irradiance and the voltage and power of the houses. It needs a
[weather provider](prediction.md) for the irradiance, and an energy management that updates the
predictions: `ems.mode` `PREDICTION` or `OPTIMIZATION`. Outside of Home Assistant it is `DISABLED` by
default. EOS can not get the irradiance of the past later.

EOS checks the range on days that it did not learn from and shows the share of the time in which the
range was right. The target is 90 %. Below 80 % the model is not used.

The measurement may end after the learning. If it becomes implausible later, EOS keeps using what it
learned before, also for the planning. These limits apply:

- **Irradiance:** EOS has to run with the index switched on during the measurement. It can not read
  the irradiance of the past later.
- **Keep the keys:** if you remove `load_power_keys` after the measurement, EOS forgets what it learned.
- **More sun than learned:** EOS then expects the feedback of the sunniest learned day, and the lower end
  of the range is the assumed one. Measure on clear days too.
- **A meter that can not be right:** EOS does not learn from days on which the load hardly changes or is
  above 300 %. If the newest measurements are like that, the state is `check_measurement`.
- **Unlike the learned days:** if a house draws far more than during the learning, EOS leaves the
  houses out. Hours of the day without a measurement have no learned range and no forecast.
- **New houses:** a house counts once it has readings for 80 % of the time of the measurement.
- **Season:** a model only counts within 30 days of the year around the days it has seen. Measure in
  all seasons if you can.
- **Changes in the grid:** new PV systems, wallboxes or another transformer make the model wrong. EOS
  only notices this while the measurement at the transformer goes on.

Width of the learned range in simulated grids, in percent of the rated power:

| Houses measured | Width | Time above 80 % load that was recognised | Time above 50 % feedback that was recognised |
|---|---|---|---|
| none, only time and irradiance | 50 | 0 % | 6 % |
| 1 | 37 | 14 % | 18 % |
| 2 | 22 | 35 % | 56 % |
| 3 | 17 | 47 % | 66 % |
| 6 | 10 | 63 % | 78 % |

The range was right in 91 % of the time, in the worst scenario in 79 %. So a high load often stays
unrecognised: EOS then shows that it is possible.

These figures come from simulations with six public example grids and 144 scenarios. They are not
confirmed with a real transformer. [Findings behind the grid load index](#gridload-findings-page)
describes them.

## Planning

The thresholds also decide what the page **Grid load** calls a high load or feedback, with the planning
switched off too.

With `gridload.planning.enabled` the planner avoids hours with a high expected load. It adds a
surcharge to the price of drawn power from `load_threshold_pct` on, and takes one from the feed-in
tariff from `feedback_threshold_pct` on. The surcharge rises up to its full value at 100 %.

- It needs a reliable learned model. An assumed range never changes a plan.
- The hours after the planning horizon (`tail_horizon_hours`) get the surcharges too, so EOS values
  energy that is left for them.
- After a start of EOS, and after a change of the settings of the transformer, a planning waits up to 30
  seconds for the evaluation.
- Without a learned forecast the log has one warning, and the plan is the usual one.
- The old endpoint `POST /optimize` does not use the surcharges.
- The page tells whether the last plan had a surcharge. An error of the index never stops the planning.
- Only the search for the plan uses the surcharges. The reported costs are those of your tariff, and
  the plan can become more expensive for you. The objective of the start plan (`start_objective_eur`)
  keeps the distance to the plan that it has with the surcharges.
- A surcharge never turns a positive feed-in tariff negative, so EOS does not curtail PV for it.
  Therefore the surcharge on feeding in has no effect with a tariff of 0 or below.

## Interfaces

| Address | Content |
|---|---|
| `GET /v1/gridload/status` | Diagnosis of each connection, present range, state of the learning |
| `GET /v1/gridload/history?hours=48` | Range per quarter hour |
| `GET /v1/gridload/forecast` | Expected load of the next two days, or up to the end of a longer planning with its tail |
| `POST /v1/gridload/rebuild` | Evaluate all stored measurements again, for example after a later import |

EOSdash shows the most important of it on the page **Grid load**.

EOS keeps the quarter-hour values in the file `gridload.npz` in its output folder. It writes the file
every hour and when it stops. After a crash the irradiance since the last write is missing, so these
hours do not count for the learning. A damaged file is kept with the ending `.invalid-<time>`.

- If you change the keys or the name of a connection, EOS forgets its values and evaluates its stored
  readings again. Older values are lost then. The same applies to the measurement at the transformer.
- With `rebuild`, new values replace the known ones. A quarter hour without stored readings keeps its
  value.
- With another location EOS searches the load steps again.
- Measurements may arrive up to six hours late. After an older import call `rebuild`.
- If the clock of the computer is behind the last evaluation, EOS waits until it is right, for a day at
  most. Then it removes the later values and keeps the old file with the ending `.ahead-<time>`. It
  waits longer if it can not write this file. If the clock was wrong only now, stop EOS and rename that
  file to `gridload.npz`.
- To start from scratch, stop EOS and delete the file. Then the irradiance of the past is lost too.
