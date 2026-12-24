**Forecast import as a dataframe on a new time grid.** An hourly forecast imported after a
quarter-hour one no longer keeps the old quarter-hour values between the new ones. The dataframe
import now removes the older values that its values cover, and a rejected import changes nothing
([#1874](https://github.com/Akkudoktor-EOS/EOS/issues/1874)).
