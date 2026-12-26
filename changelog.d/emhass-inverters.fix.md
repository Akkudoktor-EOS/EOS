**PV forecast of seven inverters with `PVForecastPVLib`.** The AC power was up to 2.7 times the DC
power for `Sungrow__SH25T`, `Sungrow__SH20T`, `Sungrow__SH15T`, `Sungrow__SH10RT`, `Sungrow__SH6RT`
and `Sungrow__SH10RS`, and about 30 % too low for `Fox_ESS__KH_KA10`. Their parameters now match the
datasheets. This also applies if `inverter_model` is a power near 10500, 11000, 16500, 22000 or
27500 W: EOS used one of these inverters for it and now picks another one with a similar power. If you
changed the losses or the number of modules to make up for the wrong forecast, undo that
([#1900](https://github.com/Akkudoktor-EOS/EOS/issues/1900)).
