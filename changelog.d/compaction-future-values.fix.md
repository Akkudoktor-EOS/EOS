**Forecast values that are still ahead.** With a database, compaction no longer changes them. It moved
values that are not on quarter hours and filled gaps in imported forecasts, because it measured the
age from the end of the forecast. It now counts from the current time at the latest
([#1908](https://github.com/Akkudoktor-EOS/EOS/issues/1908)).
