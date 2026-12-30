**Heat source power sensors in kW.** With a `measurement.channels` entry in `kW` for the power or the
delivered heat of a heat source, EOS read the values as W. A running heat pump counted as off in the
optimization, and the measured power was shown 1000 times too small. EOS now converts them.
