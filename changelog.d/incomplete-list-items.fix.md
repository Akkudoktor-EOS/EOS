**A time window without its start or with a negative duration is refused.** `PUT /v1/config/{path}` accepted
e.g. `reserve_soc_time_windows/windows/0/value` for a window that does not exist, and `-1` as `duration`. With
such a window in its file, EOS starts with the default configuration. Both are refused with 400 now. To add a
window, set the whole `windows` list. The same applies to a new group without its required settings, e.g.
`capacity_estimation` of a battery. A duration in years or months, e.g. `P1M`, can be read again after saving
([#1989](https://github.com/Akkudoktor-EOS/EOS/issues/1989)).
