# Origin

This folder is the Home Assistant integration for EOS. It is based on
**[EOS Energiezentrale](https://github.com/szech77/HA_EOS_Akkodoktor_Energiezentrale)** by
**[szech77](https://github.com/szech77)** and its contributors, among them
[rafasalsa75](https://github.com/rafasalsa75). The device drivers, the control, the accounting, the
panel, the translations and the tests are their work. Thank you!

- Imported unchanged from commit `987eb286e4908fcc61026fad448e65a21fe0869a` (2026-12-16, after the
  corrections of #157 to #163 and #141). The development history up to there is in the original
  repository.
- License: Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
- Changes made here are the commits of the EOS repository that touch `ha-integration/`.

## Why a closed folder

The Home Assistant Marketplace
[refuses repositories with apps for Home Assistant OS](https://contributors.home-assistant.io/marketplace/reference/repository-structure/),
and the EOS repository is one. To be listed, the integration needs a repository of its own. This
folder therefore has the layout of a complete repository and can be moved out as it is
(`git subtree split --prefix=ha-integration`). It is not installable through the Marketplace from here.

The folder keeps its own code style, changelog and checks (`CONTRIBUTING.md`); the linters of EOS skip
it. Its workflows in `.github/` do not run while it is part of the EOS repository.

## Relation to the first proof of concept

`custom_components/eos` and `ha-poc/` hold the first proof of concept. It remains the source of the
features still to be carried over: evcc, the PV forecast and the device import of the energy
dashboard, the grid setpoint control, the webhook, meter readings for EOS and the plan card. Do not run
both integrations against the same EOS: both write its device configuration.
