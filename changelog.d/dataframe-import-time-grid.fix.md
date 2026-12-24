**Forecast import as a dataframe on a new time grid.** An hourly forecast imported after a
quarter-hour one no longer keeps the old quarter-hour values between the new ones. The dataframe
import now replaces the values within its intervals, as the import with `start_datetime` and
`interval` already does ([#1874](https://github.com/Akkudoktor-EOS/EOS/issues/1874)).
