**Heat source power sensors in kW.** With a `measurement.channels` entry in `kW` for the power or the
delivered heat of a heat source, EOS read the values as W. A running heat pump counted as off in the
optimization, and the measured power was shown 1000 times too small. EOS now converts them.
If the stored values are in W although the channel is in `kW`, set the channel to `W`. This is also
the case for Home Assistant readings under a key that ends in `-w`: EOS stores them in W.
