**Grid charging for a planned heat pump.** Without a forecast tail (`tail_horizon_hours: 0` or
`terminal_value_mode: FIXED`), the break-even check of grid charging did not count the planned heat
pump, so the battery was not charged at low prices for its consumption. The heat pump now counts
there with the power it is expected to draw
([#1877](https://github.com/Akkudoktor-EOS/EOS/issues/1877)).
