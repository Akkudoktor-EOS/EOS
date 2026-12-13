![AkkudoktorEOS](./docs/_static/logo.png#gh-light-mode-only)
![AkkudoktorEOS](./docs/_static/logo_dark.png#gh-dark-mode-only)

[English](README.md) | **Deutsch**

# Akkudoktor-EOS

**Optimierte Energiemanagementpläne für deine Hausautomation**

EOS verwendet OHMRAKEL42 für regelmäßige und bedarfsgesteuerte Planung von Batteriespeichern,
Elektrofahrzeugen, Haushaltsgeräten und Wärmepumpen. Bestehende Integrationen können die
dokumentierten GENETIC- und GENETIC0-Schnittstellen weiterverwenden. Sichere Konfiguration und
Daten vor einem Upgrade. Siehe [Planung mit OHMRAKEL42](docs/akkudoktoreos/optimohmrakel42.md)
und [Upgrade-Anleitung](docs/akkudoktoreos/upgrade-ohmrakel42.md) (Englisch).

AkkudoktorEOS simuliert und optimiert Energiesysteme mit erneuerbaren Quellen: PV-Anlagen,
Speicher, Verbrauchssteuerung und Elektrofahrzeuge unter Berücksichtigung zeitabhängiger Strompreise.

## Warum AkkudoktorEOS?

EOS erstellt Pläne für deine Kombination aus PV, Speicher, Elektroauto, Haushaltsverbrauch und
Stromtarif. Es lässt sich beispielsweise mit Node-RED, Home Assistant und EVCC verbinden.

## Community

Das Projekt ist Open Source und wird von seiner Community entwickelt. Ideen, Beiträge und
Fehlermeldungen sind willkommen:

- [GitHub-Issues](https://github.com/Akkudoktor-EOS/EOS/issues)
- [Akkudoktor-Forum](https://www.akkudoktor.net/c/der-akkudoktor/eos)

Die Community nutzt EOS, um Netzbezug zu verringern und Erlöse aus der Einspeisung zu verbessern.
Andreas Schmitz ([Akkudoktor](https://www.youtube.com/@Akkudoktor)) zeigt seine
[Open-Source-Energieoptimierung mit Node-RED](https://www.youtube.com/watch?v=sHtv0JCxAYk).
Jörg ([meintechblog](https://www.youtube.com/@meintechblog)) verwendet EOS für die Planung
mit zeitvariablen Strompreisen: [Installationsvideo](https://www.youtube.com/watch?v=9XCPNU9UqSs).

## Wann ist EOS nicht passend?

EOS steuert deine Geräte nicht unmittelbar. Zur Umsetzung der Pläne ist eine Hausautomation
mit passender Integration erforderlich. Wenn du kein solches System nutzt oder es nicht
konfigurieren möchtest, kann eine andere Lösung geeigneter sein.

## Oberfläche und Home-Assistant-Karte

Die überarbeitete Oberfläche bietet Deutsch/Englisch, eine Energieübersicht,
verständliche Einrichtung mit vorgemerkten Änderungen und mobile Diagramme.
[Umfang, Installation und Grenzen dieses Beitrags](docs/development/eos-ux-test.md)
sind gesondert dokumentiert. Die eigenständige
[EOS Overview Card für HACS](https://github.com/Wiesel1885/eos-overview-card)
zeigt Plan und optionale Messwerte im HA-Dashboard, ohne Geräte zu schalten.

## Schnellstart

### Bestehende Installation aktualisieren

OHMRAKEL42 plant Speicher, Fahrzeugladung, Haushaltsgeräte und Heizung. Alte
Optimierungseinstellungen werden beim Start migriert. `POST /v1/optimize` behält seinen
Vertrag für konfigurierte Geräte bei. Der stündliche Endpunkt `POST /optimize` und die beiden
historischen PDF-Endpunkte sind veraltet. Lies vor dem Update die
[Upgrade-Anleitung](docs/akkudoktoreos/upgrade-ohmrakel42.md) und das
[Änderungsprotokoll](CHANGELOG.md#unreleased).

### Systemanforderungen

- Python ab 3.11
- Architektur: amd64 oder aarch64 (armv8)
- Betriebssystem: Linux, Windows oder macOS

Andere Architekturen wie armv6 und armv7 benötigen gegebenenfalls manuell mit Rust und GCC
kompilierte Abhängigkeiten.

## Installation als Home-Assistant-Add-on

[![Repository in Home Assistant hinzufügen](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FAkkudoktor-EOS%2FEOS)

1. Öffne **Einstellungen → Add-ons/Apps → Store → ⋮ → Repositories** und füge
   `https://github.com/Akkudoktor-EOS/EOS` hinzu.
2. Installiere **Akkudoktor-EOS** aus dem Store.
3. Starte das Add-on und öffne seine **Weboberfläche**.
4. Wähle oben **Deutsch** und **Übernehmen**. Ohne Auswahl richtet sich EOSdash nach der
   Browsersprache; nicht unterstützte Sprachen fallen auf Englisch zurück.
5. Verwende **Einrichtung** für den Assistenten oder **Konfiguration** für alle Einstellungen.

Weitere Hinweise: [deutsche Add-on-Anleitung](DOCS.de.md) und
[Installation und erste Einrichtung](docs/akkudoktoreos/erste-schritte.de.md).

## Installation mit Docker

Lege eine `compose.yaml` an:

```yaml
services:
  eos:
    image: akkudoktor/eos:latest
    container_name: akkudoktoreos
    restart: unless-stopped
    environment:
      - OPENBLAS_NUM_THREADS=1
      - OMP_NUM_THREADS=1
      - MKL_NUM_THREADS=1
      - EOS_SERVER__HOST=0.0.0.0
      - EOS_SERVER__PORT=8503
      - EOS_SERVER__EOSDASH_HOST=0.0.0.0
      - EOS_SERVER__EOSDASH_PORT=8504
      - EOS_SERVER__EOSDASH_SESSKEY=${EOS_SESSKEY:?EOS_SESSKEY in .env setzen}
    ports:
      - "8503:8503"
      - "8504:8504"
    volumes:
      - ./data:/data
```

Erzeuge den Sitzungsschlüssel einmalig in `.env`:

```bash
echo "EOS_SESSKEY=$(openssl rand -hex 32)" > .env
```

Starte EOS:

```bash
docker compose pull
docker compose up -d
```

- EOSdash: http://localhost:8504
- API: http://localhost:8503
- Interaktive API-Dokumentation: http://localhost:8503/docs

Konfiguration und Daten bleiben im Verzeichnis `./data` erhalten. Die `docker-compose.yaml`
im Repository ist für Entwicklung mit lokalem Image-Build gedacht; für das veröffentlichte
Image kannst du stattdessen die obige Datei verwenden.

### Aus dem Quellcode

Installiere [uv](https://docs.astral.sh/uv/), klone das Projekt und synchronisiere die gesperrten
Abhängigkeiten. Die virtuelle Umgebung liegt hier außerhalb der Arbeitskopie.

```bash
git clone https://github.com/Akkudoktor-EOS/EOS.git
cd EOS
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/eos-venv"
uv sync --frozen
uv run --frozen python -m akkudoktoreos.server.eos
```

Unter Windows PowerShell entspricht die Umgebungsvariable beispielsweise
`$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA\eos-venv"`; danach dieselben `uv`-Befehle
verwenden. Entwicklerhinweise findest du in [CONTRIBUTING.md](CONTRIBUTING.md).

## Konfiguration

EOS verwendet `EOS.config.json`. Fehlt die Datei, wird eine Standardkonfiguration angelegt.
Du kannst Einstellungen über **EOSdash**, direkt in der Datei oder über die
[Server-API](https://petstore3.swagger.io/?url=https://raw.githubusercontent.com/Akkudoktor-EOS/EOS/refs/heads/main/openapi.json)
ändern. Verzeichnisse und sämtliche Optionen beschreibt die
[Dokumentation](https://akkudoktor-eos.readthedocs.io/).

Die Sprachwahl gilt nur für den Browser. Sie verändert weder Berechnungen noch API-Felder,
Konfigurationsschlüssel oder Gerätenamen. Eingabeformate und technische Bezeichner bleiben
kompatibel mit der englischen API. Fehlende Übersetzungen werden auf Englisch angezeigt.

## Ports

Standardmäßig nutzt EOS Port **8503** für die API und **8504** für das Dashboard. Bei einem
Portkonflikt kannst du die Host-Zuordnung ändern, zum Beispiel:

```bash
docker run -p 8505:8503 -p 8506:8504 akkudoktor/eos:latest
```

Bei reinem HA-Ingress-Zugriff ist ein nicht veröffentlichter API-Port nicht direkt vom Browser
erreichbar. Der externe API-Dokumentationslink ist dann gegebenenfalls nicht nutzbar.

## Dokumentation und Beiträge

- [Vollständige Dokumentation](https://akkudoktor-eos.readthedocs.io/)
- [Deutsche Einstiegsanleitung](docs/akkudoktoreos/erste-schritte.de.md)
- [Deutschsprachiges Installationsvideo](https://www.youtube.com/watch?v=9XCPNU9UqSs)
- [Hinweise für Beiträge](CONTRIBUTING.md)

Die Entwicklerdokumentation und das historische Änderungsprotokoll bleiben vorerst auf Englisch.

[![Mitwirkende](https://contrib.rocks/image?repo=Akkudoktor-EOS/EOS)](https://github.com/Akkudoktor-EOS/EOS/graphs/contributors)

## Lizenz

Apache License 2.0; maßgeblich ist die Datei [LICENSE](LICENSE).
