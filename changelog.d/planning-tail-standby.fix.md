**Standby of idle inverters and the grid import limit.** A battery with
`adapter_supports_peak_shaving` kept the import at the limit before the standby of idle inverters
was added at night, so the plan exceeded it by a few watts and avoided this with needless
discharging or slower charging. The standby now takes its part of the limit, also with several
such batteries and with a load just below the limit. Only a battery that is planned to charge from
the grid but cannot, e.g. because it is full, still adds its standby on top.
