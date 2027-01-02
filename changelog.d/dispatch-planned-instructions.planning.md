**Planned instructions are sent on time.** EOS now sends an instruction of the current plan to Home
Assistant, MQTT or Node-RED within a few seconds of its planned time. Until now it arrived with the
next run, up to `ems.interval` and the duration of a run later. This needs `ems.mode`
`OPTIMIZATION`; no additional optimization runs. Instructions of home appliances and the solution
values are still sent only with a run, so a Node-RED message between two runs has no keys of home
appliances. If runs fail, the other instructions of the last plan are sent until it expires
([#2046](https://github.com/Akkudoktor-EOS/EOS/issues/2046)).
