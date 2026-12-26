**Forecast import on another time grid.** One to three hourly values imported as a dictionary over
quarter-hour values no longer leave gaps in the forecast. Hourly values imported as a dataframe over
hourly ones that start at a quarter past, for example, no longer have gaps between them. The import
now removes only the older values that its values cover, or all within its intervals if that does
not make the gaps longer. A rejected import changes nothing ([#1903](https://github.com/Akkudoktor-EOS/EOS/issues/1903)).
