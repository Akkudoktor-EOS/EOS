% SPDX-License-Identifier: Apache-2.0
(gridload-findings-page)=

# Findings behind the grid load index

This page records the calculations and judgements behind the [grid load index](#gridload-page), so
that everyone who works on it knows what was tried and can continue.

Almost all figures come from a simulation: six [SimBench](https://simbench.de/en/) low voltage grids,
24 scenarios each with 0 to 100 % of the houses with PV and a heat pump, four typical weeks, one
minute per step, three phases, six measured houses per scenario. Reactive power, appliance pulses,
clouds and the split onto the phases are assumptions. **Nothing is confirmed with a real transformer
yet.**

## The question

Can a house connection tell whether the local transformer is overloaded or underused, as an
inequality with a minimum and a maximum? Ideas were to find the steps of the transformer, to use
gradients and a Fourier analysis of the voltage, and to remove the known own load.

## Why one house is not enough

The voltage at a house is the voltage in front of the transformer, minus the fall at the transformer,
minus the fall on the cable. Only the own share is known. The same voltage at a house fits very
different loads:

| Unknown | Loads that give the same voltage |
|---|---|
| Voltage in front of the transformer | +82 % and -49 % |
| Distribution of the neighbours, voltage in front known exactly | +82 % and -28 % |
| Reactive power, voltage in front known exactly | +30 % and -49 % |

A transformer of 400 kVA lowers the voltage by 0.8 to 3.9 % at full load, depending on the reactive
power. The voltage in front of it wanders by up to 2 % within four hours, which looks like 110 % load.

Width of a range that is right in about 90 % of the time, without a measurement at the transformer and
tested on grids that were not used for fitting:

| Information | Width [% of the rated power] | Right |
|---|---|---|
| Guaranteed limits | 340 | 100 % |
| Guaranteed limits with the full grid plan | 200 to 210 | not tested |
| Time and weather | 82 | 89 % |
| plus own power | 80 | 89 % |
| plus voltage | 64 | 87 % |
| PV power in the local grid known, without voltage | 68 | 90 % |
| PV power and voltage | 57 | 89 % |
| plus voltage in front of the transformer | 48 | 90 % |

None of them recognised a load above 80 %. In 23 % of the time with such a load they excluded it
wrongly, so they can not give an all-clear either. Measuring for 28 days instead of one changed the
width from 67 to 64 %. Two or three houses without a measurement at the transformer did not help.

## Ideas that did not help

- **Daily course of the voltage (Fourier):** width 66 % with and without it.
- **Fast fluctuations:** 63 % without, 64 % with them.
- **Difference of the phases:** from 66 to 63 %.
- **Tap changes:** they can be found, 84 % of them at near and 59 % at far houses for steps of 1.5 %.
  Removing them makes the estimate worse, because they compensate for the wandering of the voltage.
  They belong to the substation, not to the local transformer.

## What EOS does and how it was checked

| Part | Method | Result in the simulation |
|---|---|---|
| Impedance | Load steps in the dark, not at a quarter hour | 5 % error in the median |
| Assumed range | PV limit and household peak | right in 97 % of the time, width 142 % |
| Learned range | Ridge regression, width from errors on unknown days | right in 91 % of the time |

Nine of ten impedances are at most 15 % off. The regression reads the time, the sun, and the voltage
and power of the houses. The [grid load index](#gridload-page) lists its width.

Two results changed the design:

- **Steps in daylight or at a full quarter hour spoil the impedance.** All neighbours share clouds,
  timers and prices. With those steps the impedance was up to several times too high.
- **The learning does not need the impedance.** With the measured voltage and the own power as inputs
  the range was narrower than with the voltage after removing the own share (17 instead of 21 % with
  three houses).

A model that was learned in one season was right in only 79 to 83 % of the time in another one. That
is why EOS uses it only near the days it has seen.

## What a grid plan gives

The rated power, the cables and the number of houses. The rated power is needed for a value in
percent. A plan does not contain the present load.

## Open questions

- Who has access to a measurement at a real local transformer, even for a few weeks?
- Transformers that change their own taps are not covered. Their steps would hide the load.
- Is a voltage measurement in front of the transformer available anywhere? It would narrow the
  range without a measurement of the load.
- Harmonics were not examined.
- How large do the surcharges of the planning have to be to help the grid without costing much?

## Related work

- [Load estimation without transformer measurement](https://arxiv.org/abs/2603.28945)
- [KIT: grid voltages from smart plugs](https://arxiv.org/abs/2211.04211)
- [TH Köln: impedance from charging steps](https://zenodo.org/records/7132881)
- [Chalmers: transformer load from several meters](https://research.chalmers.se/publication/532925)
