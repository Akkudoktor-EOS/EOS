**Operation modes a battery supports.** With `devices.batteries.<id>.supported_operation_modes` you
list the modes your battery can carry out, for example `IDLE`, `SELF_CONSUMPTION` and
`FORCED_CHARGE`. The plan then uses only these. If a run fails and the last plan needs a mode that
is no longer in the list, that plan loses the instructions of this battery. Without the list nothing
changes, see [Supported operation modes](docs/akkudoktoreos/optimohmrakel42.md#supported-operation-modes)
([#1740](https://github.com/Akkudoktor-EOS/EOS/issues/1740)).
