![AkkudoktorEOS](./docs/_static/logo.png#gh-light-mode-only)
![AkkudoktorEOS](./docs/_static/logo_dark.png#gh-dark-mode-only)

**EOS plans when your battery charges, your car charges and your heat pump runs: based on your
PV forecast, your consumption and the electricity price.** EOS does not switch anything itself. Your
home automation with Home Assistant or Node-RED does that.

> **Deutsch:** EOS plant, wann dein Akku lädt, dein E-Auto lädt und deine Wärmepumpe läuft: nach
> PV-Prognose, Verbrauch und Strompreis. **Neu hier? Starte mit dem [Einstieg in EOS](https://tools.akkudoktor.net/eos/tutorial.html).**
> Nach etwa 30 Minuten siehst du einen Plan für dein Haus, geschaltet wird nichts.

## Where to go

| You want to | Go to |
| --- | --- |
| Set up and use EOS | [Step-by-step guides](https://tools.akkudoktor.net/eos/tutorial.html) (German) |
| Get short answers | [Frequently asked questions](https://tools.akkudoktor.net/eos/tutorial.html#haeufige-fragen) (German) |
| Ask a question or discuss an idea | [Akkudoktor forum](https://www.akkudoktor.net/c/der-akkudoktor/eos) |
| Report a bug or request a feature | [Issue tracker](https://github.com/Akkudoktor-EOS/EOS/issues) |
| Upgrade an existing installation | [Upgrade guide](docs/akkudoktoreos/upgrade-ohmrakel42.md): back up your configuration and data first |
| Develop EOS or look up the API | [Developer documentation](https://akkudoktor-eos.readthedocs.io/) |

## Start here

Three steps take you from a first plan to a battery that follows it. The guides are in German.

| Step | Guide |
| --- | --- |
| Preparation, only if needed | [Prepare a computer](https://tools.akkudoktor.net/eos/tutorial.html#rechner-vorbereiten): Home Assistant OS or Docker |
| 1 | [Install EOS and see your first plan](https://tools.akkudoktor.net/eos/tutorial.html#eos-installieren), nothing gets switched |
| 2 | [Enter electricity price and fees](https://tools.akkudoktor.net/eos/tutorial.html#preise-eintragen) |
| Before step 3 | [Connect your inverter to Home Assistant](https://tools.akkudoktor.net/eos/tutorial.html#wechselrichter-einbinden), with separate guides for [Deye](https://tools.akkudoktor.net/eos/tutorial.html#deye-einbinden) and [balcony solar with storage](https://tools.akkudoktor.net/eos/tutorial.html#balkonkraftwerk-einbinden) |
| 3 | [Control your battery with Home Assistant](https://tools.akkudoktor.net/eos/tutorial.html#akku-homeassistant) (not yet tested on a device) or [with Node-RED](https://tools.akkudoktor.net/eos/tutorial.html#akku-nodered) (in progress) |

Which hardware you need: [What you need](https://tools.akkudoktor.net/eos/tutorial.html#was-brauche-ich).

## For developers

- [Developer documentation](https://akkudoktor-eos.readthedocs.io/): configuration, REST API,
  architecture and [all install options](https://akkudoktor-eos.readthedocs.io/en/latest/develop/install.html)
- [Contributing guide](CONTRIBUTING.md) and [changelog](CHANGELOG.md)

## More

- Videos (German): [Open source energy optimization](https://www.youtube.com/watch?v=sHtv0JCxAYk) by
  [Akkudoktor](https://www.youtube.com/@Akkudoktor), [How I install EOS](https://www.youtube.com/watch?v=9XCPNU9UqSs)
  by [meintechblog](https://www.youtube.com/@meintechblog)
- [Support the development of EOS](https://tools.akkudoktor.net/eos/)
- License: Apache 2.0, see [LICENSE](LICENSE)

[![Contributors](https://contrib.rocks/image?repo=Akkudoktor-EOS/EOS)](https://github.com/Akkudoktor-EOS/EOS/graphs/contributors)
