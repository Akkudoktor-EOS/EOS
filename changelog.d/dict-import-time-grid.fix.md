**Forecast import of a few hourly values.** One to three hourly values imported as a dictionary
over quarter-hour values no longer leave gaps in the forecast. The import now removes only the
older values that its values cover, and a rejected import changes nothing
([#1903](https://github.com/Akkudoktor-EOS/EOS/issues/1903)).
