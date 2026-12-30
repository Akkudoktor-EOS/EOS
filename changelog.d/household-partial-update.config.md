**A part of the household setting after the whole household.** After `measurement.household` was
set as a whole, setting a part of it, e.g. `PUT /v1/config/measurement/household/inputs`, replaced
the household in the runtime settings with that part alone. Every later `PUT /v1/config` was
refused with `measurement.household.topology: Field required` until the configuration was saved.
The part now changes only its fields and keeps the rest of the household
([#1990](https://github.com/Akkudoktor-EOS/EOS/issues/1990)).
