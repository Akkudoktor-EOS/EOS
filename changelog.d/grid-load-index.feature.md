**Grid load index (off by default).** EOS can tell from voltage and power readings how strongly your
own load changes the voltage at your grid connection, and how often the grid changes it in steps.
It is a display: your plan stays as it is. With the data of the local transformer it gives the range
in which the load of the transformer can lie. With a measurement at the transformer EOS learns the
load, shows how often the range was right, and forecasts it for two days; readings of several houses
make the range narrower. Without that measurement the range is wide and does not warn of an overload.
See the page **Grid load** in EOSdash and [Grid load index](docs/akkudoktoreos/gridload.md).
