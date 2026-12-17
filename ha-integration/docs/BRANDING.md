# EOS Energiezentrale – Logo

Die Integration trägt das Zeichen des Projekts Akkudoktor-EOS: zwei grüne Pfeile,
die sich zu einem Kreislauf schließen, mit hellgrünen Scheiben an den Wendepunkten.

Quellen im Repository Akkudoktor-EOS/EOS (`main`):

- `src/akkudoktoreos/server/dash/assets/icon.png`: Zeichen, 130 × 114 Pixel, die Vorlage
  für den Nachbau.
- `src/akkudoktoreos/server/dash/assets/logo.png`, `docs/_static/logo.png` und
  `docs/_static/logo_dark.png`: Zeichen mit Wortmarke für helle und dunkle Flächen.
- `src/akkudoktoreos/server/dash/assets/favicon/`: Favicons von EOSdash.

Farben:

- EOS-Grün: `#298939` (Pfeile)
- EOS-Hellgrün: `#00EA3D` (Scheiben)
- Wortmarke „EOS“ im Panel: `#237A31` auf hellen Flächen (EOS-Grün, für Text mit
  mindestens 4,5 : 1 Kontrast abgedunkelt), `#00EA3D` auf dunklen Flächen.

Eine Vektorvorlage gibt es im EOS-Repository nicht. `panel/web/logo.svg` ist ein
geometrischer Nachbau der 130-Pixel-Vorlage aus Kreisen, Bögen und Geraden. Die Maße
wurden an die Pixel der Vorlage angepasst; beide Pfeile sind punktsymmetrisch zur Mitte.
Die Datei kommt ohne Schriftarten, Rasterbilder oder externe Ressourcen aus.

- Master: `custom_components/eos_energiezentrale/panel/web/logo.svg`

Im Panel wird das Zeichen über das Symbol `logo.svg#mark` wiederverwendet, in der
Kopfzeile und im klickbaren Zentrum des Energieflusses. Die Farben sind fest und auf hellen
und dunklen Flächen ausreichend kontrastreich (Grafik mindestens 3 : 1). Der Kopfbereich
verwendet eine übersetzbare Wortmarke, die Diagrammmitte das Zeichen ohne sichtbare
Beschriftung; der Link bleibt zugänglich benannt. `logo.svg` ist zugleich das Favicon
des Panels.

Der Klick auf die Mitte öffnet weiterhin die gemeinsame Energieübersicht.
Das Logo ist Bestandteil der versionierten UI-Dateien, damit Logo-Updates keinen
separaten Browser-Cache zurücklassen. Es ist kein offizielles Logo von Home Assistant
oder Fronius.

## Home Assistant: Geräte & Dienste

Die Integration liefert ihr Zeichen zusätzlich unter
`custom_components/eos_energiezentrale/brand/` aus:

- `icon.png` und `icon@2x.png`: 256 × 256 und 512 × 512 Pixel für helle Oberflächen.
- `dark_icon.png` und `dark_icon@2x.png`: entsprechende Varianten für dunkle Oberflächen.

Alle PNGs haben einen transparenten Hintergrund und sind aus dem SVG-Master gerendert
(quadratisch, das Zeichen mittig mit gleichem Rand links und rechts). Die dunklen Varianten
sind bildgleich, weil das Zeichen auch auf dunklen Flächen lesbar ist; so hält es auch das
EOS-Projekt (`docs/_static/logo_dark.png` ändert nur die Wortmarke).
Home Assistant unterstützt diese lokalen Brand-Dateien seit Version 2026.3 und
verwendet das Icon auch als Logo, wenn keine separate Wortmarke vorhanden ist.
Es ist kein zusätzlicher Manifest-Eintrag und kein Download von einem externen
Bilddienst nötig. Bei manueller Installation den gesamten Integrationsordner
einschließlich `brand` kopieren, Home Assistant neu starten und die Seite neu laden.

Vorgaben: https://contributors.home-assistant.io/core/integrations/brands/


## Seitenleisten-Symbol

`panel/web/icons.js` registriert `eos-energy:logo` über Home Assistants
Custom-Icon-Schnittstelle. Die Pfadkontur besteht aus den beiden Pfeilen des SVG-Masters,
ohne die hellen Scheiben: einfarbig bleibt so der Kreislauf erkennbar. Ein Test prüft,
dass der Pfad mit dem in `logo.svg` übereinstimmt.
Home Assistant färbt ihn entsprechend dem Seitenleisten-Theme ein.
Das Modul wird global und mit derselben Build-Version wie das Panel geladen,
damit das Symbol auch vor dem ersten Öffnen des Panels verfügbar ist.
Nach der Installation Home Assistant neu starten und das gesamte HA-Frontend
neu laden. Eine zusätzliche Lovelace-Ressource ist nicht erforderlich.
