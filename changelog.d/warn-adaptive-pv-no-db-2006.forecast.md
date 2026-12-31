**Warning for volatile adaptive PV learning.** When `PVForecastAdaptiveAkkudoktor` is selected
without a persistent database (`database.provider` unset or `NoDB`), EOS now logs a warning,
reports a hint in `/v1/config/readiness` and the setup wizard, and shows the notice on the
`pvforecast.provider` card in EOSdash. Set `database.provider` to `SQLite` or `LMDB` to keep
future learned data across restarts; current in-memory learning is lost when switching
([#2006](https://github.com/Akkudoktor-EOS/EOS/issues/2006)).
