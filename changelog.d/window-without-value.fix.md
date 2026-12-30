**Home appliance windows without a cycle index.** If no window in `cycle_time_windows` has a
`value`, the solution now has the warning `appliance_not_planned` and the log has its text. Before,
the appliance was never planned, without a message. If only some windows have none, the log gives
their number ([#1986](https://github.com/Akkudoktor-EOS/EOS/issues/1986)).
