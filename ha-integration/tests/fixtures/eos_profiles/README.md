# EOS profile documents (test fixtures)

Unchanged copies of the packaged profiles of Akkudoktor-EOS (Apache-2.0), taken from `main` at commit
`46acf4fe` (`src/akkudoktoreos/data/profile/`). The editor tests use them as the real shape of the documents
that `GET /v1/profile/{kind}/{name}` delivers:

| File | Notes |
|---|---|
| `battery/generic-lfp.json` | house battery default, scales its efficiency curves from one value |
| `battery/generic-ev.json` | AC vehicle chain including the on-board charger, fixed reference capacity 50 kWh |
| `battery/legacy-flat.json` | settings of EOS 0.4.0rc3 and earlier: flat curves, no limits of its own |
| `inverter/generic-hybrid.json` | default inverter, 13 W standby, scales its efficiency curves |
| `inverter/legacy-flat.json` | lossless curves, no standby |

Update them together with `docs/EOS_COMPATIBILITY.md` when EOS changes the packaged profiles.
