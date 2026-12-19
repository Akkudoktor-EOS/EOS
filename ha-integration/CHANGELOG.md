# Changelog

Die CI erzeugt Version und Releasedatum. Neue Einträge stehen unter New Version;
die veröffentlichten Abschnitte übernimmt die CI aus dem letzten stabilen Release-Tag.

## New Version

### Features

- Prognosen und Übersicht: Mit einem Akku in EOS (OHMRAKEL42, ab EOS 0.4.1) zeigt die Seite **Prognosen** in der Übersicht und im Reiter Akku die Karte **Restwert der Akkuladung** mit der Kennzahl „Wert der Restladung am Planende“: was die Ladung gegenüber einem leeren Akku danach einspart (Wertkurve von EOS, Unterschied zum leeren Akku, in Euro) über der Ladung in kWh, mit einer Markierung bei der Ladung, die der Plan am Ende übrig lässt, dem Durchschnitt in ct/kWh und, nur wenn die Kurve deutlich flacher wird, einem Satz, dass jede weitere kWh etwas weniger wert ist. Unter „Was passiert wann?“ steht dazu die eingeklappte Liste **Wie setzt sich das zusammen?**, die die Teile des Planwerts in einfachen Worten nennt (ohne die Teile, die null sind): Stromkosten bis zum Planende, Strom im Ausblick nach dem Planende und Wert der Akkuladung am Ende des Ausblicks (mit Minus), bei festem Preis eine Zeile „Wert der Restladung im Akku“; die Zeilen ergeben die Summe. Beides liest die Integration mit der Prognose-Antwort aus der Antwort des Optimierers (`terminal_value`, `objective`); ohne Akku, bei einem EOS ohne diese Angaben oder bei einem Lesefehler fehlen sie, und die Seite bleibt vollständig wie bisher.
- Einstellungen, Kennfelder: Der neue Bereich **Kennfelder** zeigt die Wirkungsgrad- und Grenzkennfelder, mit denen EOS rechnet, und lässt sie grafisch anpassen, auch ohne Messungen. Speicher und Fahrzeug: Lade- und Entladewirkungsgrad über die Leistung (wahlweise Watt oder C-Rate), maximale Lade- und Entladeleistung über Ladestand und Temperatur. Wechselrichter: Wirkungsgrad DC→AC und AC→DC getrennt über die Leistung (Watt oder Prozent der Nennleistung) und, wenn das Profil sie hat, die Leistungsbegrenzung über die Temperatur. Wärmepumpe: COP über Außen- und Vorlauftemperatur als Heatmap; EOS-Preset oder eigenes Kennfeld. Stützpunkte lassen sich im Diagramm ziehen, mit den Pfeiltasten bewegen, hinzufügen und entfernen; jede Kurve hat eine Wertetabelle, Wirkungsgrade stehen in Prozent, das Standardprofil bleibt als gestrichelte Vergleichskurve sichtbar. Ein konstanter Wirkungsgrad, der eine Kurve ersetzt, wird angezeigt und nur auf ausdrücklichen Wunsch beim Speichern entfernt. Für Elektroautos gilt das Fahrzeug-Standardprofil `generic-ev` (AC-Ladekette einschließlich Bordladegerät, Watt der Wirkungsgrade bezogen auf die feste Referenzkapazität des Profils), sobald EOS es mitliefert; ein EOS ohne dieses Profil (0.4.1) wendet ein Batterieprofil an, was die Ansicht mit einem Hinweis sagt. Ein Standardprofil (`generic-lfp`, `generic-hybrid`, `generic-ev`) oder ein Profil, das mehrere Geräte nutzen, wird nie verändert: Beim Speichern entsteht ein eigenes Profil, das nur diesem Gerät zugewiesen wird; **Standard wiederherstellen** weist das Standardprofil wieder zu. Das Öffnen schreibt nichts; gespeichert wird wie bei den Speichergrenzen auch im Lesemodus, weil es die Konfiguration von EOS ändert und nicht die Steuerung. Die Integration liest und schreibt über die Panelaktion `profiles` die EOS-Pfade `/v1/profile/…`, `/v1/config/devices/…` und `PUT /v1/config/file`; Eingaben werden vor dem Senden gegen das EOS-Schema geprüft. Nötig ist EOS 0.4.1 mit Profil-Endpunkten; was EOS dafür noch fehlt, steht in `docs/EOS_COMPATIBILITY.md`. Siehe `README.md` und `docs/LOGGING.md`.
- Einstellungen, Kennfelder: Zu jedem Gerät zeigt der Bereich das gewählte Profil als Diagramm und als bearbeitbare Tabelle, wählt unter mehreren Profilen aus und sagt an den Kurven, dass sie vor der Anpassung an das Gerät gelten. Ein **bekannter Wirkungsgrad** des Geräts (zum Beispiel 94 % für ein Fahrzeug mit 11 kW) wird als Bruchteil in `profile_adjustment` gespeichert; hat das Profil `scale_efficiency_curves`, rechnet die Ansicht mit der Regel von EOS die geschätzte Kurve (hier rund 87,65 % bei 2,3 kW, während das Profil 85,8 % liefert) und zeigt sie als Linie und als Spalte der Tabelle, sonst gilt der Wert für jede Leistung; **Wert entfernen** bringt die Profilkurve zurück, 0 % beim Wirkungsgrad AC→DC schaltet das Laden aus dem Netz ab. Der Eigenverbrauch im Leerlauf des Wechselrichters (`standby_power_w`) ist einstellbar, mit dem Hinweis, dass die 13 W des Standardprofils eine Schätzung sind. Ein Profil, das mehrere Geräte nutzen, ändert sich unter seinem Namen nur nach einer Warnung mit Bestätigung für alle Geräte, sonst entsteht eine Kopie nur für das Gerät; eine eigene Profildatei, die ein Standardprofil gleichen Namens ersetzt, lässt sich nach einer Bestätigung mit `DELETE /v1/profile/…` entfernen. Lehnt EOS eine Änderung ab, bleiben alle Eingaben stehen, und die Meldung von EOS erscheint als einfacher Text.
- Einstellungen, Kennfelder: Eine Wärmepumpe mit gepaarten Betriebspunkten (Wärmeleistung und Stromaufnahme je Außentemperatur) zeigt statt eines leeren Bereichs die Leistungszahl über der Wärmeleistung, eine Linie je Außentemperatur (blau kalt, grau um 0 °C, orange warm), mit den Werten bei Zeigen oder Fokus und allen Punkten als Tabelle. Die Punkte sind nur zum Ansehen; EOS nutzt dann die COP-Tabelle nicht.
- Einstellungen, Kennfelder: Die Ansicht zeigt je Richtung (Laden, Entladen, DC→AC, AC→DC) ein einziges Bild, den Wirkungsgrad in Prozent über der Leistung des Geräts. Die Kurve ist ein physikalisches Verlustmodell `η = x / (x + a + b·x + c·x²)` mit fünf Griffen an festen Lasten, drei einstellbaren Werten (Verlust im Leerlauf, lastabhängige Verluste, Widerstandsverluste bei Volllast) und abgeleiteten Angaben; sie bleibt unter 100 %, hat ein Maximum und fällt zu kleinen Lasten hin, und gespeichert wird sie als ausgedünnte Stützwerte (nur so viele, wie die Gerade braucht) mit linearer Interpolation. Die Achse eines Akkus endet bei der höchsten C-Rate seiner Geräte (oder der letzten gespeicherten, wenn die höher ist und höchstens 3 C beträgt), ein selbst eingegebener Wirkungsgrad liegt unter 100 %, und eine Kurve ohne Verluste wird nicht angenommen; eine so gespeicherte Richtung (EOS 0.4.1 schreibt bei übernommenen Wechselrichtern 1,0) bekommt einen ruhigen Hinweis mit **Kurve anpassen**, hält aber keine andere Änderung vom Speichern ab; Speichern wartet auf eine noch laufende Anpassung und speichert nichts für ein anderes Gerät. Grenzkarten und COP werden auf physikalische Regeln geprüft (Hinweis, **Stimmig machen**, COP höchstens Carnot). Dateinamen und Profilbegriffe stehen nur noch unter **Erweitert**; die Grundlage des Geräts ist eine Zeile, und **Speichern**, **Verwerfen** und **Auf Standard zurücksetzen** sind die Knöpfe. Siehe `README.md` und `docs/EOS_COMPATIBILITY.md`.
- Einrichtung, Börsenpreis: Für einen neuen Börsenpreis in DE-LU stellt die Einrichtung jetzt die Preisprognose aus der Residuallast (`ElecPriceResidualLoad`) ein, wenn EOS sie kennt; für andere Zonen oder ohne sie bleibt es bei Energy-Charts. Ein Börsenpreis-Anbieter, den EOS schon hat, bleibt unverändert. Die Zusammenfassung nennt die Preisprognose bis 5 Tage, und die Ergebnisseite sagt, dass sie auf einem frischen EOS zuerst Wetterdaten lädt und lernt (länger als eine halbe Stunde, bis dahin rechnet EOS mit der üblichen Hochrechnung; nichts zu tun). Steht die SMARD-Region in EOS außerhalb von DE und DE-LU, wird sie auf DE gesetzt.
- Haushaltsgeräte: Auf der neuen Seite **Geräte** lassen sich Geschirrspüler, Waschmaschine, Trockner, Warmwasser, Pumpen und andere Geräte anlegen und einem Schalter oder einer Start-Taste in Home Assistant zuordnen. EOS plant den Lauf auf Wunsch oder täglich im erlaubten Zeitfenster; mit ausdrücklicher Freigabe je Gerät startet ihn die Energiezentrale automatisch. Nötig ist EOS 0.4.0. Siehe `README.md`, `docs/EOS_COMPATIBILITY.md` und `docs/LOGGING.md`.
- Übersicht, „Was passiert wann?“: Statt nur des Speichers zeigt der Plan jetzt ein Band je Gerät (Speicher, jedes Fahrzeug, jedes Haushaltsgerät) auf einer gemeinsamen Zeitachse der nächsten 24 Stunden, mit „Jetzt“-Linie, Tagen und ruhigen Farben: grau für Normalbetrieb, schraffiert für gehaltenen Ladestand, farbig für Aktionen. Siehe `README.md`.
- EOS 0.4.0, Optimierer OHMRAKEL42: Die Prognose wird jetzt nativ gelesen statt über das alte GENETIC-Format. EOS lehnt dieses Format bei mehreren Speichern, Wechselrichtern oder Fahrzeugen und bei anteiliger Entladegrenze ab (HTTP 409); die Diagramme blieben dann leer. Jedes Fahrzeug erhält außerdem seine eigene EOS-Prognose. Ältere EOS-Versionen werden weiter im GENETIC-Format gelesen. Siehe `docs/EOS_COMPATIBILITY.md`.
- Haushaltsgeräte und Netzbezugsgrenze (`grid_limit_w`): Ein automatischer Start wartet, bis die mittlere Leistung des Geräts (Energie geteilt durch Laufzeit) noch in die Grenze passt; ohne frischen Netzmesswert wartet er ebenfalls, ohne Netzzähler wird nicht geprüft. Speicher und Fahrzeuge lassen die Leistung eines wartenden oder gerade gestarteten, am Zähler noch nicht sichtbaren Geräts frei; ein Gerät, das mehr als die ganze Grenze braucht, startet nur mit PV-Überschuss und hält bis dahin niemanden zurück. Ein Start von Hand bleibt immer möglich. Ließ sich der bestätigte Start nicht speichern, lief das Gerät ohne Ende weiter; die Laufzeit wird jetzt unabhängig vom Speichern überwacht. Ein Start im Notstrombetrieb zwischen zwei Regelzyklen ist ausgeschlossen, und eine Taste gilt erst mit einem neuen Druckzeitpunkt aus der Zeit dieses Starts als gedrückt (`unknown` zählt nicht). Siehe `README.md` und `docs/DOCS.md`.
- Fußzeile: Am Ende jeder Seite stehen die Links zu eos.akkudoktor.net, zum Forum und zu GitHub sowie der Hinweis „erstellt von Stefan (szech77)“ mit Link zu seinem GitHub-Profil.
- Prognosen: Die neue Seite **Prognosen** zeigt, was EOS für PV-Erzeugung, Verbrauch, Strompreis, Akku, Wetter und Heizung erwartet, neben den Messwerten und den Plänen und mit der Abweichung früherer Prognosen. Sie bietet Diagramme mit ein bis sieben Tagen Rückblick, Tageswerte, die Strompreise als Stundenraster mit günstigster Stunde und als geschätzt gekennzeichneten Stunden sowie die gelernten PV-Korrekturen und den Heizplan mit der laufenden und der nächsten eingetragenen Abwesenheit („Abwesend bis Fr. 18:00“) und dem Hinweis, warum der letzte Lauf keine Wärme geplant hat. Die Seite zeigt nur, was das eigene EOS liefert: Ein Bereich, für den EOS Daten hat, erscheint wie gewohnt; fehlt er, wird sein Reiter ausgegraut und nennt in einer Zeile den Grund (z. B. „In EOS ist keine Wärmepumpe eingerichtet“ oder „In EOS sind keine PV-Zähler eingerichtet“). Das gilt auch für einzelne Vergleiche mit Messwerten. Ein EOS ohne diese Hinweise zeigt wie bisher nur die Bereiche mit Daten. Die Daten stammen aus dem EOS-Endpunkt `GET /v1/prediction/overview`. Die Integration liest sie serverseitig (Aktion `forecast_overview`, fünf Minuten zwischengespeichert, unter der Sperre für EOS-Anfragen), der Browser spricht nie selbst mit EOS. Ein EOS ohne diesen Endpunkt wird erkannt: Die Seite weist dann darauf hin, dass EOS aktualisiert werden muss, und die übrige Oberfläche bleibt unberührt.
- Prognosen, Übersicht: Die Übersicht zeigt eine lesbare Karte je Bereich (Strompreis, PV-Erzeugung, Verbrauch, Akku und Plan, Wetter, Heizung) statt zweier gemeinsamer Diagramme. Jede Karte nennt, wo es etwas zu sagen gibt, in einem Satz die wichtigste Aussage („Am günstigsten Samstag 0–14 Uhr (18–25 ct)“, „Bester Tag: Samstag“) und den Wert von jetzt. Der Strompreis steht als Stundenbalken in drei Stufen (günstig, mittel, teuer; Grenzen sind das untere und das obere Drittel der gezeigten Stunden, als gestrichelte Linien mit ihrem Wert an der Achse), vergangene Stunden blasser. Alle Achsen tragen Einheiten, darunter stehen Stundenmarken und Wochentage; Höchst- und Tiefstwert stehen mit Uhrzeit am Punkt, nie an jedem. Unter jedem Tag stehen bei PV und Verbrauch die Tagessumme in kWh (nicht für einen Tag, den die Prognose nicht ganz abdeckt), beim Wetter die tiefste und höchste Temperatur; bei vielen Tagen nur der Wochentag und die Summe ohne Einheit; beim Akku sind Laden aus dem Netz und Laden mit PV als farbige Abschnitte markiert, der Ladestand hat Linien bei 0, 50 und 100 %. Eine Karte erscheint nur, wenn EOS Daten dafür hat; Die Anzeige der Werte per Maus, Touch und Tastatur bleibt erhalten.
- Übersicht, „Was passiert wann?“: Über den Bändern steht jetzt ein Band mit dem Netzstrompreis je Stunde (blass günstig, kräftig teuer, geschätzte Stunden schraffiert), das zeigt, warum EOS wann lädt. Jede geplante Wärmepumpe bekommt ein eigenes Band mit der geplanten Leistung als Blöcken und der gemessenen Leistung der Vergangenheit als schmalen Balken. Plant EOS weiter als 12 Stunden voraus, wählt ein Schalter die nächsten 12 Stunden, 24 Stunden oder (bei einem Plan über 24 Stunden) 3 Tage, immer mit den letzten 3 Stunden davor; ohne Wahl bleibt es bei den nächsten 24 Stunden, und was weiter als 24 Stunden voraus liegt, ist blasser als grobe Vorschau gezeichnet. Preis- und Wärmepumpenband erscheinen nur, wenn EOS dafür Daten hat; ein Tipp nennt die Zeit und bei Speicher und Auto den Modus, bei der Wärmepumpe Leistung, Energie und Preis, beim Preisband den Preis. Speicher und Auto stehen sofort da; die Wärmepumpe, die Preise der vergangenen Stunden und die Vorschau kommen aus derselben EOS-Abfrage wie die Seite Prognosen und folgen, sobald EOS antwortet (die Abfrage braucht einige Sekunden); eine zweite Abfrage gibt es nicht.
- Plugin-SDK: `PendingStart` aus `energy/sdk` hilft Wallbox-Plugins, die über einen HA-Schalter freigeben. Es merkt sich den eigenen Start und bestätigt ein Ausschalten erst durch eine danach gemeldete Rückmeldung, weil ein „aus“ kurz nach dem Start noch den Zustand von vor dem Start zeigen kann. Ein nach 60 s noch unbestätigter Start gilt als verloren; danach bestätigt das gelesene „aus“ den Stopp, auch wenn Home Assistant den unveränderten Zustand nicht neu meldet (z. B. ein Zigbee-Schütz). `EntityWallbox` und `switched_socket` nutzen es. Siehe `docs/PLUGINS.md`.
- Netzbezugsgrenze (`grid_limit_w`) auch für das Netzladen des Speichers (Verhaltensänderung): Bisher begrenzte sie nur das Laden der Fahrzeuge; das von EOS geplante Netzladen des Speichers lief mit voller Leistung. Jetzt teilen sich Speicher und Fahrzeuge die Grenze. EOS kennt sie nicht und plant weiter mit voller Leistung, die Energiezentrale kürzt das Netzladen auf das, was die übrigen Lasten übrig lassen. Gerade befohlene, noch nicht am Netzzähler sichtbare Leistung zählt mit, auch bei wiederholten Speicherbefehlen und wenn eine Wallbox ein Fahrzeug neu startet; nach einer Verringerung wird Leistung erst frei, wenn das Gerät danach neu gemessen hat. Ohne frischen Netzmesswert wird der Speicher nicht aus dem Netz geladen. Eine Kürzung wirkt sofort; eine Erhöhung oder ein Start folgt frühestens 300 s nach der letzten Änderung der Netzladeleistung und erst ab 500 W Unterschied oder mit 500 W Abstand zur Grenze, damit schwankende Hauslast nicht ständig neue Speicherbefehle auslöst. Lehnt der Speicher ein Netzladen ab (Huawei mit ausgeschaltetem „Laden aus dem Netz“), zählt weder dessen Netzbezug noch die Haltezeit; der nächste Zyklus versucht es wie bisher erneut. Die harte Grenze eines Fahrzeugs rechnet jetzt mit der Fahrzeugleistung, die die Netzmessung schon enthält, statt mit der zuletzt von der Wallbox gemeldeten: Nach einem Start oder einer Erhöhung lädt ein Fahrzeug dadurch etwas langsamer hoch, neue Leistung wird erst mit der nächsten passenden Zählermeldung frei. Für Plugin-Autoren: `WallboxDriver.restarts` zählt Neustarts durch `_hold`. Siehe `docs/DOCS.md` und `docs/PLUGINS.md`.
- Geräte in Home Assistant: Neben dem Gerät **EOS Energiezentrale** erscheinen jetzt jeder Speicher und jedes Fahrzeug als eigenes Gerät, verbunden über EOS Energiezentrale, mit dem Plugin des Speichers bzw. der Wallbox als Modell. Speicher- und Fahrzeugentitäten hängen an ihrem Gerät; eindeutige ID und Entity-ID bleiben gleich, Verlauf, Statistiken und Automationen bleiben erhalten. Bei mehreren Speichern bleiben die Werte der Speichergruppe, mit Fahrzeugliste die Summen aller Fahrzeuge an EOS Energiezentrale. Ein neues Gerät übernimmt den Bereich von EOS Energiezentrale; das Gerät eines entfernten Speichers oder Fahrzeugs verschwindet beim Neuladen mit den Entitäten, die nur zu ihm gehören (z. B. die Sensoren eines Fahrzeugs der Fahrzeugliste); Speicher- und Ladeeinstellungen behalten ihre Entity-ID und wechseln zum neuen Gerät, etwa beim Wechsel von einer Wallbox zur Fahrzeugliste. Wer Entitäten über das Gerät EOS Energiezentrale auswählt (etwa in Gerätekarten), findet die verschobenen jetzt am Speicher bzw. Fahrzeug. Siehe `README.md`.
- Geräteseiten in Home Assistant: Selten geänderte Einstellungen (Speicher Mindest-/Maximal-SoC, Speicherunterstützung und speichergestützter PV-Ladestart mit Untergrenze, Wartezeit und Schwelle, PV-Einspeisereserve, Regelintervall, Phasenautomatik) stehen jetzt unter **Konfiguration**, technische Zustände (EOS-Speichergrenzen bestätigt, Gerätefreigabe ausstehend, EOS-Plan aktuell, SoC-Faktor) unter **Diagnose**. Energiesteuerung, Ziel-SoC, Abfahrt, PV- und Schnellladen bleiben Steuerelemente. Im automatisch erstellten Dashboard erscheinen die Entitäten unter Konfiguration und Diagnose deshalb nicht mehr; in eigenen Dashboards und Automationen bleiben sie unverändert nutzbar. Siehe `README.md`.
- Haushaltsgeräte in Home Assistant: Jedes Haushaltsgerät aus dem Panel ist jetzt ein eigenes Gerät, verbunden über EOS Energiezentrale, mit den Entitäten **Automatik erlauben** (Schalter), **Status**, **Nächster geplanter Start** (Zeitstempel aus dem EOS-Plan) sowie **Verbrauch je Lauf** und **Laufzeit** (unter Konfiguration). Sie zeigen und ändern dieselben gespeicherten Angaben wie das Panel. Die Freigabe ändert nur die Freigabe, ein eingeplanter Lauf bleibt; Verbrauch und Laufzeit planen den Lauf neu wie eine Bearbeitung im Panel. Gerät und Entitäten erscheinen und verschwinden, sobald ein Haushaltsgerät im Panel angelegt oder entfernt wird; eine unlesbare Geräteliste entfernt nichts. Änderungen werden mit Quelle protokolliert. Siehe `README.md` und `docs/LOGGING.md`.
- Geräte in Home Assistant, Kacheln: Werte der Startseite, die einen Speicher oder ein Fahrzeug beschreiben, hängen jetzt an diesem Gerät: Energie und Kosten aus dem Speicher sowie „Speicher voll oder leer um“ am Speicher (bei mehreren Speichern weiter an EOS Energiezentrale), Verbrauch, Kosten und Ersparnis eines Fahrzeugs der Fahrzeugliste an diesem Fahrzeug, die Werte „E-Auto“ bei nur einem Fahrzeug an diesem. Ein Fahrzeug ohne eigene Wallbox bekommt kein leeres Gerät mehr; ein bisher angelegtes verschwindet beim Neuladen. Eindeutige ID und Entity-ID bleiben gleich. Siehe `README.md`.
- Geräte in Home Assistant, Namen: Entitäten am Gerät eines Fahrzeugs wiederholen dessen Namen nicht mehr. Die Geräteseite zeigt „Ladeleistung“, „SoC“, „Reichweite“ oder „Kosten heute“ am Gerät „E-Auto“ statt „E-Auto E-Auto Ladeleistung“. Ohne eigenes Gerät (Summen aller Fahrzeuge an EOS Energiezentrale) bleibt der Name des Fahrzeugs im Entitätsnamen. Bestehende Entity-IDs ändern sich nicht; nur neu angelegte Entitäten erhalten die kürzere ID.
- Geräte in Home Assistant, mehrere Speicher: Jeder Speicher einer Speichergruppe zeigt an seinem Gerät die eigenen Werte **SoC**, **Ladeleistung** und **Entladeleistung**, wie sein Plugin sie liest; ein nicht lesbarer Wert ist unbekannt, nicht 0. Die Werte der ganzen Gruppe bleiben an EOS Energiezentrale. Mit nur einem Speicher ändert sich nichts. Siehe `README.md`.
- Geräte auf der Integrationsseite (Verhaltensänderung): Speicher, PV-Wechselrichter, Fahrzeuge und Haushaltsgeräte werden jetzt auf der Seite der Integration mit **Speicher hinzufügen**, **PV-Wechselrichter hinzufügen**, **Fahrzeug hinzufügen** und **Haushaltsgerät hinzufügen** angelegt, nicht mehr im Menü der Optionen. **Neu konfigurieren** öffnet je Gerät ein kleines Menü: **Grunddaten**, **Messwerte**, **Steuerung**; **Löschen** entfernt das Gerät. Jede Änderung wird vor dem Speichern wie beim Start geprüft. Die EOS-Ressource eines Fahrzeugs wird nicht mehr eingetippt, sondern aus einer Liste gewählt: eine neue oder ein in EOS schon angelegtes Fahrzeug. Haushaltsgeräte bleiben in der Datei des Panels gespeichert; Panel und Integrationsseite zeigen dieselben Geräte. Bestehende Installationen werden beim Update einmalig umgestellt (Konfigurationsversion 2): Geräte-IDs, Entity-IDs, Verlauf und Automationen bleiben erhalten, ein einzelner Speicher oder eine einzelne Wallbox läuft unverändert weiter. Ein Zurück auf eine ältere Version richtet die Integration nicht mehr ein. Fahrzeuge ohne eigene Wallbox warten, solange keine Wallbox eingerichtet ist, statt die Einrichtung abzubrechen. Das Gerät jedes Speichers, Fahrzeugs und Haushaltsgeräts steht in der Karte seines Eintrags; unter „Geräte, die nicht zu einem Untereintrag gehören“ bleibt nur EOS Energiezentrale, statt jedes Gerät dort ein zweites Mal zu zeigen. Bestehende Geräte und Entitäten wechseln beim Start in ihren Eintrag, Entity-IDs, Einstellungen und Verlauf bleiben. Das Löschen eines Eintrags entfernt sein Gerät mit dessen Entitäten; Speicherwerte und Ladeeinstellungen der Anlage kommen beim Neuladen mit ihrer bisherigen Entity-ID zurück, ein laufendes Haushaltsgerät mit seinem Eintrag. Siehe `README.md`.
- Optionen (Verhaltensänderung): Die Optionen enthalten nur noch Einstellungen der ganzen Anlage, je Thema ein kurzer Schritt: **Verbindung**, **Messwerte des Hauses**, **Netz & Grenzen**, **Regelung (Experte)**, **Verlauf (InfluxDB)** und **Sprache & Wartezeit (Experte)**. Der Speicher in EOS wird aus der Liste der Speicher gewählt, die EOS kennt, statt eingetippt. Panelsprache „auto“ folgt der Sprache von Home Assistant; die Wartezeit auf EOS (Standard 10 s) steht nur noch unter Experte. Gespeicherte Werte bleiben unverändert.
- Geführte Ersteinrichtung (Verhaltensänderung): Die Einrichtung fragt zuerst nur die Adresse von EOS; sie sucht EOS selbst (Add-on, derselbe Rechner, Container `eos`) und trägt nur eine Adresse ein, unter der EOS antwortet; antwortet keine, bleibt das Feld leer und der Hilfetext nennt die üblichen Adressen. Danach folgen Messwerte des Hauses mit Vorschlägen aus dem Energie-Dashboard, Standort aus Home Assistant und Jahresverbrauch, PV-Flächen (kWp, Ausrichtung, Neigung), Strompreis (fest oder dynamisch mit Aufschlag und Mehrwertsteuer, Einspeisevergütung aus dem Energie-Dashboard) und die Geräte (Speicher, Fahrzeug mit Wallbox, Haushaltsgerät). Die Geräteauswahl zeigt Hersteller und Anbindung statt Plugin-IDs (etwa „Huawei SUN2000/LUNA2000 (Modbus)“, „Victron GX (Modbus)“, „Anderer Speicher über Home Assistant“, „go-e Charger“, „Schaltbare Steckdose“), alphabetisch; vorgewählt ist beim Speicher das Plugin zur Integration des Akkus im Energie-Dashboard oder zu einer vorhandenen Huawei-, Victron- oder Fronius-Integration, sonst der Speicher über Home Assistant, bei der Wallbox „Keine eigene Wallbox“. In den Geräteformularen (Ersteinrichtung und Integrationsseite) ist jeder Plugin-Parameter ein eigenes Feld mit kurzer Erklärung statt eines einzigen Objektfelds: Entitätsauswahl nur mit passenden Entitäten, Auswahllisten, Schalter und Zahlen; optionale Entitäten dürfen leer bleiben; Zuordnungen wie `mode_map` und `status_map` stehen eingeklappt unter **Erweitert** mit gültigem Standard. Ein falscher oder fehlender Wert wird am Feld in einfachen Worten erklärt (z. B. „Bitte einen Sensor oder eine Auswahlliste wählen.“) statt mit „Das passt noch nicht“. Sprache und Wartezeit fragt sie nicht mehr. Zum Schluss schreibt sie die Einstellungen über den bekannten Einrichtungsassistenten in EOS, lässt EOS einmal planen (`POST /v1/energy-management/run`, bei älterem EOS Warten auf den nächsten Plan) und zeigt „Plan ist gültig“ oder in einfachen Worten, was fehlt (Standort, PV, Strompreis, Gerät ohne Anweisungen, EOS nicht erreichbar …), mit dem Weg zurück zum passenden Schritt. In den Optionen führt **Einrichtung erneut ausführen** dieselben Schritte bei ausgeschalteter Steuerung noch einmal aus. Kündigt EOS sich per mDNS an (`_akkudoktor-eos._tcp`, Akkudoktor-EOS/EOS#1737), zeigt Home Assistant unter **Gefunden** die Karte **EOS (<Rechnername>)**; nach einer Rückfrage startet die Einrichtung mit der gefundenen, geprüften Adresse ohne den Adressschritt, und auch die Einrichtung von Hand trägt diese Adresse ein. Der Eintrag merkt sich die Kennung von EOS und übernimmt eine neue IP-Adresse von selbst, wenn EOS dort antwortet; eine Adresse mit Namen bleibt. Ein von Hand eingerichteter Eintrag mit derselben Adresse erhält die Kennung, statt einen zweiten anzulegen; ein EOS ohne Kennung oder ohne Antwort wird nicht angeboten. EOS in einem Docker-Bridge-Netzwerk wird nicht gefunden, dafür braucht es das Host-Netzwerk. Siehe `README.md` und `docs/EOS_SETUP.md`.
- Geräte Seite für Seite (Verhaltensänderung): Speicher, PV-Wechselrichter, Fahrzeuge und Haushaltsgeräte werden in der Ersteinrichtung und auf der Integrationsseite in denselben kleinen Seiten angelegt, jede mit ein, zwei Sätzen, wozu sie dient, statt in einem großen Formular. Speicher: **Welcher Speicher?** → **Eckdaten** (Name, nutzbare Größe, Lade-/Entladeleistung in kW) → **Messwerte** → **Steuerung**, ein Menü nur mit den Steuerarten, die das Gerät kann (z. B. Victron: „Nur beobachten“ oder „Über den Netz-Sollwert (ESS)“; Huawei/Deye: „Nur beobachten“ oder „Speicher steuern“), danach eine Seite nur mit deren Feldern; beim Speicher über Home Assistant ordnet **Modi zuordnen** die Optionen der Modus-Auswahl den fünf Modi zu, vorgeschlagen aus ihren Namen. Fahrzeug: **Eckdaten** → **Datenquelle** → **Wallbox** → **Steuerung der Wallbox**. Haushaltsgerät: **Gerät** → **Verbrauch** → **Zeitfenster** → **Schalten**. Entitäten sind vorgeschlagen: der Ladestand aus dem Energie-Dashboard, sonst nach Gerätetyp, Einheit und Namen; das Fahrzeug aus einer Auto-Integration, nie der Hausakku; die Wallbox-Art aus einer NRGkick- oder go-e-Integration; beim Haushaltsgerät ein Leistungssensor nach seiner Art und der Schalter desselben Geräts. Von den passenden Entitäten gewinnt die, die am besten zu den schon gewählten dieses Geräts passt: dasselbe Gerät in Home Assistant (etwa der Dashboard-Akku), dann die Integration des gewählten Geräts, dann der gemeinsame Anfang der Entity-ID (`ez_akku_`, `ez_wallbox_` neben `ez_auto_`), dann gemeinsame Wörter; vorher entschied bei Gleichstand das Alphabet, und eine gleich gut passende Demo-Hilfsentität eines anderen Aufbaus gewann. Eine Entität eines anderen Geräts und optionale Messwerte werden nicht vorgeschlagen; Fahrzeug, Wallbox und Haushaltsgerät bekommen auch keine Entität des Hauses (Messwerte des Hauses und alle Sensoren der Quellen im Energie-Dashboard, auch aus `power_config`), sodass die Leistung des Hausakkus nicht mehr als Ladeleistung der Wallbox erscheint. Eine Entität, die näher an einem anderen Gerät liegt als am gerade angelegten, kommt zuletzt. Selten geänderte Felder mit gültigem Standard (Port, Modbus-Adresse, Wirkungsgrade, Zuordnungen) stehen eingeklappt unter **Erweitert**; ein Fehler dort oder auf einer anderen Seite wird in der Meldung so benannt. **Neu konfigurieren** öffnet ein Menü „Was willst du ändern?“ mit diesen Seiten (Speicher: Eckdaten / Messwerte / Steuerung). Gespeicherte Geräte behalten Format, IDs und Entitäten; der Mindest-Ladestand bleibt eine Einstellung der Geräteseite. Zwischenseiten der Ersteinrichtung und der Geräte zeigen **Weiter** statt **OK**; nur die Seite, die speichert (bei **Neu konfigurieren** jede Seite), die Zusammenfassung und das Ergebnis der Einrichtung zeigen **Absenden**. Siehe `README.md`.
- Geführte Einrichtung, Strompreis und Einspeisung (Verhaltensänderung): Statt „fest oder dynamisch“ mit einem Feld für die Einspeisevergütung gibt es je ein Menü mit kurzer Erklärung. Strompreis: **Fester Preis**, **Dynamischer Preis** (Börse mit Aufschlag und Mehrwertsteuer), **Tibber** (Token im Passwortfeld; er geht nur an EOS, Home Assistant speichert ihn nicht, ein von EOS schon gespeicherter bleibt bei leerem Feld) und **Zeitvariabler Tarif**: ein Normalpreis und je ein Abschnitt **Günstige Zeiten** und **Teure Zeiten** mit Preis und Zeiten als Text (z. B. `0-6` oder `10:00-14:00, 22-24`, auch über Mitternacht wie `22-6`; Fehler stehen am Abschnitt mit Beispiel), oder **Später einrichten** mit klar benannten Beispielwerten („günstige Nacht (z. B. Go)“, „Wärmepumpen-Tarif mit Mittags- und Nachtfenster (z. B. Heat)“). Einspeisung: **Feste Einspeisevergütung (EEG)**, **Direktvermarktung** (Börsenpreis von Energy-Charts oder SMARD, Gebühr des Direktvermarkters, `feedintariff.direct_marketing_enabled`) und **Keine Vergütung (Nulleinspeisung)**. Die Zusammenfassung nennt den Tarif in Worten; die Antworten (ohne Token) merkt sich der Eintrag für **Einrichtung erneut ausführen**, ohne die Regelung neu zu laden. Der EOS-Einrichtungsassistent nimmt dafür die optionalen Felder `feedin_bidding_zone`, `feedin_fee_ct`, `direct_marketing`, `tibber_token` und `tibber_home_id`; das Panel sendet sie unverändert zurück. Siehe `README.md`.
- Geführte Einrichtung, §14a EnWG: Ein eigener Schritt fragt nach einem steuerbaren Gerät: **Nein / weiß nicht**, **Modul 1** (pauschale Gutschrift, kein Preiseffekt), **Modul 2** (gespeichert, mit dem ehrlichen Hinweis, dass EOS bisher einen Preis für das ganze Haus kennt) und **Modul 3** (zeitvariables Netzentgelt: ST, HT und NT netto aus dem Preisblatt, in den Abschnitten **Normaltarif (Standardtarif)**, **Niedertarif** und **Hochtarif**, NT und HT mit Zeiten als Text wie `17-21` oder `10:00-14:00, 22-24`; ein leerer Abschnitt wird nicht genutzt, Überschneidungen von NT und HT stehen am Abschnitt, oder **Später einrichten** mit Erinnerung in der Zusammenfassung). Bei Modul 3 kommt nur der Unterschied zum ST-Netzentgelt dazu, das schon im Strompreis steckt: beim festen und zeitvariablen Preis mit 19 % Mehrwertsteuer in die Preisfenster, beim dynamischen Preis als Zeitfenster der Verbrauchsgebühr (`elecfee.elecfeefixed.consumption_amt_kwh`); Tibbers Preis bleibt unverändert. Ein Preis unter 0 wird auf der Seite abgelehnt, weil EOS keine negativen Fensterwerte annimmt. Der EOS-Einrichtungsassistent nimmt dafür das optionale Feld `fee_zones` und gibt vorhandene Zeitfenster der Verbrauchsgebühr im Entwurf zurück, damit das Panel sie nicht überschreibt. Siehe `README.md`.
- Speicher anlegen, Messwerte (Verhaltensänderung): Die Seite zeigt nur noch, was zum Akku gehört (Ladestand, Lade-/Entladeleistung oder Akkuleistung). PV-Leistung, AC-Leistung und Netzleistung des Speicher-Wechselrichters sowie „Misst den Netzanschluss“ stehen eingeklappt unter **Erweitert: Werte vom Speicher-Wechselrichter** („Nur nötig, wenn PV- oder Netzwerte direkt von diesem Wechselrichter kommen sollen statt aus den Hauswerten. Sonst leer lassen.“) und werden nicht mehr vorgeschlagen; vorher standen sie neben dem Ladestand und vermischten PV und Speicher mit den Messwerten des Hauses. Ein Victron, der dem Netz-Sollwert folgt, fragt seinen Netzsensor weiter auf der Seite. Gespeicherte Werte bleiben beim Neu konfigurieren erhalten, EOS und die Plugins bekommen bei leeren Feldern dasselbe wie bisher. Der Speicher über Home Assistant heißt auf der Gerätekarte jetzt „Speicher über Home Assistant“ statt „Generic Home Assistant battery/inverter“. Siehe `README.md`.
- Speicher anlegen, PV und Speicher: Vor der Auswahl des Speichers fragt eine Seite „Hängen PV und Speicher an einem Gerät?“ mit kurzer Erklärung (Hybrid-Wechselrichter wie Huawei SUN2000 mit LUNA2000, Fronius GEN24 mit BYD, Deye; getrennt bei AC-gekoppeltem Speicher): **Ja, ein Gerät (Hybrid)**, **Nein, getrennt** oder **Weiß nicht** (gilt als getrennt). Beim Hybrid-Wechselrichter stehen PV- und AC-Leistung auf der Messwerte-Seite und werden vom Gerät des Ladestands vorgeschlagen, die PV-Leistung des Hauses, wenn sie zu diesem Gerät gehört; getrennt bleibt es wie oben unter **Erweitert**. Die Antwort steht als `topology` im Speicher-Eintrag, beim **Neu konfigurieren** unter **Eckdaten** und in der Zusammenfassung („PV und Speicher: ein Gerät (Hybrid)“ / „getrennt“); EOS und die Plugins bekommen dieselbe Konfiguration wie vorher. Die Zusammenfassung nennt den Knopf jetzt **Absenden**. Siehe `README.md`.
- Geführte Ersteinrichtung, Fragen statt Gerätemenü (Verhaltensänderung): Nach Haus und Standort fragt die Einrichtung der Reihe nach „Hast du eine PV-Anlage?“ (Ja: Dachflächen), „Hast du einen Batteriespeicher?“ (mit PV zuerst „Hängen PV und Speicher an einem Gerät?“), „Hast du ein E-Auto?“ und „Gibt es Geräte, die EOS zeitlich verschieben darf (z. B. Spülmaschine, Waschmaschine)?“, nach jedem angelegten Gerät „Noch einen?“; danach Strompreis, §14a und Einspeisung, dann die Zusammenfassung. Das Menü **Geräte** entfällt. Ohne PV gibt es keine Flächen, keine PV-Vorhersage und keine Frage nach der Einspeisung (Vergütung 0); eine zuvor in EOS gespeicherte Fläche wird entfernt. Auch **Einrichtung erneut ausführen** fragt nach der PV-Anlage. Die Seiten haben Überschriften mit Symbol je Thema, die Fragen einen Satz unter jeder Antwort (`menu_option_descriptions`), Auswahlen mit bis zu fünf Möglichkeiten sind Optionsfelder, die Zusammenfassung ist nach Themen gegliedert. Gespeicherte zeitvariable Tarife mit mehr als vier Fenstern werden beim erneuten Ausführen nicht mehr verworfen. Auf der Integrationsseite bleiben **Speicher hinzufügen**, **Fahrzeug hinzufügen** und **Haushaltsgerät hinzufügen**. Siehe `README.md`.
- Gefundene Geräte: Speicher, E-Autos mit Wallbox und Haushaltsgeräte, die Home Assistant schon kennt (Geräte- und Entitätsregister, Akku und Verbraucher des Energie-Dashboards), bietet die Ersteinrichtung als Liste zum Anhaken an („Gefunden – welche sollen dazu?“, sicher Erkanntes vorgewählt, **Anderen von Hand hinzufügen**); die Seiten jedes angehakten Geräts sind ausgefüllt (Plugin, Name, Entitäten, Wallbox des Autos), die Plugin-Auswahl entfällt. Auf der Integrationsseite zeigen die drei Knöpfe zum Hinzufügen dieselbe Liste zur Auswahl eines Geräts. Eine Wallbox ist nie ein Speicher, auch wenn sie den Ladezustand des Autos meldet; ohne Fahrzeug-Integration wird dieses Auto mit seiner Wallbox angeboten. Dieselbe Wallbox aus zwei Integrationen und eine Speicheranlage aus mehreren Geräten (Victron: System, Batteriemonitor, Wechselrichter) erscheinen einmal; Victron über Modbus TCP (HACS-Integration `victron`) wird mit dem Plugin Victron GX (Modbus) angeboten. Ein Energiemanager mit Werten für Akku, Wallbox und Heizung wird höchstens als Speicher über Home Assistant mit seinem Ladezustand angeboten, Akkupacks (BMS je Pack) neben einem Speicher gar nicht, gespiegelte Entitäten einer anderen Home-Assistant-Instanz nie. Ein Feld bekommt eine Entität nur, wenn Geräteklasse, Einheit und Name passen; ein Grenz- oder Sollwert ist kein Messwert, und statt einer unsicheren Zuordnung bleibt das Feld leer. Ein Akku im Energie-Dashboard ist nicht nötig. Erkannte Integrationen und ihr Prüfstand (in Home Assistant core enthalten, am Register einer echten Installation nachgebaut, nur nach Namen erkannt) stehen in `README.md` unter „Gefundene Geräte“.
- Ersteinrichtung: Seiten mit eingeklapptem Abschnitt „Erweitert“ (Speicher, Haushaltsgerät, Börsenpreis, Direktvermarktung) ließen sich im Browser nicht abschicken („Nicht alle Pflichtfelder sind ausgefüllt“).
- Ersteinrichtung: Ein leeres Pflichtfeld (Akkugröße des E-Autos, Aufschlag zum Börsenpreis, Speichergröße) zeigte im Browser den kleinsten erlaubten Wert („1 kWh“) und ging mit „Weiter“ durch; es bleibt jetzt leer und die Seite sagt, was fehlt.
- Ersteinrichtung: Die Leistung eines Haushaltsgeräts (z. B. „Geschirrspüler Leistung“) wird nicht mehr als Ladeleistung der Wallbox oder für Speicher und E-Auto vorgeschlagen.
- Ersteinrichtung: Zusammenfassung und Ergebnis nennen den Knopf so, wie Home Assistant ihn zeigt („OK“); der Normaltarif bei Modul 3 startet leer und wird abgefragt.
- Hinweis „Messwert fehlt: Hausverbrauch“ erscheint nicht mehr, wenn kein eigener Sensor gewählt ist, PV und Netz aber gemessen werden: Der Hausverbrauch ergibt sich dann aus der Bilanz.
- Speicherseite: Die Felder für PV- und Wechselrichter-Leistung sagen, dass ein laufender Messwert gemeint ist (nicht die Nennleistung) und leer bleiben dürfen; mit einem Leistungssensor mit Vorzeichen wird kein zweites Sensorpaar im eingeklappten Abschnitt mitgespeichert.
- Solaranlage: Die Nennleistung des Wechselrichters lässt sich als Zahl eintragen (optional); ohne Angabe gilt bei einem neuen Wechselrichter die Größe der Solaranlage statt fest 10 kW.
- Erste Einrichtung: Was ein frisches EOS nur als Startwert hätte (Börsenpreis, 30 ct, 8,2 ct, 5000 kWh), wird nicht mehr als Antwort vorbelegt.
- Zusammenfassung: „E-Auto: 60 kWh“ statt „E-Auto E-Auto: …“, der Standort heißt „wie in Home Assistant eingestellt“, wenn er von dort stammt.
- Gerätekarten: „Wallbox über Home Assistant“ und „Energiemanager für Akkudoktor-EOS“ als Modell; die Knöpfe heißen „E-Auto hinzufügen“.
- Logo: Die Integration trägt jetzt das Zeichen des Projekts Akkudoktor-EOS (zwei grüne Pfeile im Kreislauf) statt des türkisen E. Es erscheint in der Kopfzeile und in der Mitte des Energieflusses des Panels, als Favicon, als Seitenleistensymbol (die beiden Pfeile, einfarbig nach Theme) und unter **Geräte & Dienste** (`brand/`). Das Wort „EOS“ der Wortmarke ist EOS-grün. Vorlage ist `icon.png` aus EOSdash; `logo.svg` ist ein geometrischer Nachbau davon. Siehe `docs/BRANDING.md`.
- Speicher und Wallbox über Home Assistant, nur messen (Verhaltensänderung): Das Plugin `generic` braucht für einen Speicher nur noch den Ladestand. Die Leistung kommt aus einem Sensor mit Vorzeichen (`battery_power` mit `battery_power_sign`; die Akkuleistung des Energie-Dashboards ist beim Entladen positiv) oder wie bisher aus je einem Sensor für Laden und Entladen; ohne Leistungssensor plant EOS mit Ladestand und Größe. Modus-Auswahl und Lade-/Entladegrenze sind optional, ebenso Freigabe, Ladestrom und Phasen der Wallbox (alle drei oder keines). Ohne sie wird das Gerät gemessen und von EOS geplant, aber nicht gesteuert: Der Steuerungsschalter wird nicht angelegt, das Plugin sendet keine Befehle, und es entstehen keine Fehlermeldungen. In `mode_map` darf ein Modus fehlen; er wird dann nicht genutzt. Plugin-SDK: `WallboxFeatures.control` (Vorgabe `True`) sagt, ob eine Wallbox gesteuert werden kann.
- Geführte Ersteinrichtung für Einsteiger (Verhaltensänderung): Die Einrichtung fragt nur noch, was Home Assistant nicht selbst weiß, ein Thema je Seite, mit dem Hinweis, wo der Wert steht (Stromrechnung, Datenblatt, App des Herstellers). Eine Wohnung ohne Solaranlage mit einer Steckdose braucht 8 statt 17 Seiten, ein Haus mit Solaranlage, erkanntem Speicher und Börsenstrompreis 11 statt 21. Statt der Fragen „Hast du …?“ und „Noch einen?“ gibt es eine Seite **Deine Geräte** zum Anhaken (gefundene Geräte mit ihrem Namen aus Home Assistant, Hersteller und Modell in Klammern; dazu „von Hand eintragen“) und je angehaktem Gerät eine Seite mit dem, was fehlt (etwa die Größe des Speichers). Die Solaranlage steht auf einer Seite (ohne Anlage: Feld leer lassen; „Ja“ mit 0 kWp gibt es nicht mehr), der Stromtarif auf einer Seite mit erklärten Möglichkeiten. Nicht mehr gefragt wird, was sich ableiten lässt: Preiszone und Mehrwertsteuer kommen aus dem Land von Home Assistant (änderbar unter **Erweitert**), die EOS-Ressource eines Fahrzeugs vergibt die Einrichtung selbst, §14a kommt nur mit Speicher, E-Auto oder Wärmepumpe, die Messwerte des Hauses nur, wenn das Energie-Dashboard keine nennt, die Frage nach dem Hybrid-Wechselrichter nur, wenn das Gerät sie nicht beantwortet. Vorbelegt ist nichts Erfundenes mehr (kein Preis, kein Aufschlag, keine Akkugröße, keine 4,76 kW); ohne Angabe rechnet EOS beim Speicher mit der halben Größe je Stunde. Die Ergebnis-Seite nennt je Gerät, ob es im Plan ist oder warum nicht, sagt, dass der letzte Knopf den Eintrag anlegt, wo der Plan zu sehen ist und dass noch nichts geschaltet wird; ohne Plan lassen sich Angaben ändern und Geräte hinzufügen oder entfernen. Die Adress-Seite erklärt, was EOS ist, und verweist ohne Fund auf die Installationsanleitungen.
- Geräte anlegen, „Nur anzeigen“ zuerst (Verhaltensänderung): Für jeden Speicher und jede Wallbox ist **Nur anzeigen (empfohlen für den Anfang)** die Vorgabe, mit dem Satz „Keine Sorge: Es passiert noch nichts.“ EOS plant das Gerät, gesteuert wird erst, wenn im Panel die Steuerung eingeschaltet wird; auch ein Speicher über Home Assistant braucht dafür keine Regler mehr. **Welcher Speicher?** fragt nach dem Hersteller (Deye, Fronius, Huawei, Victron, anderer Hersteller) und nur dann nach der Anbindung, wenn mehrere Plugins passen und die installierten Integrationen es nicht entscheiden; vorgewählt wird nach der Integration des Akkus (auch die HACS-Integration `victron`), nicht mehr nach einer PV-Integration. Ein Gerät mit eigener Netzwerkadresse sagt, wo die Adresse steht, und prüft beim Absenden, ob dort etwas antwortet. **Modi zuordnen** verlangt nichts mehr („Was du leer lässt, nutzt EOS nicht“) und fragt „ins Netz entladen“ nur, wenn es eingeschaltet ist. Ein Energiemanager oder Akkupacks aus der Fundliste lassen sich als Speicher anlegen, der nur gemessen wird. Die Texte sagen „Ladestand“ und „Messwert aus Home Assistant“, erklären kWp, Hybrid und Netzentgelt und nennen Speicher, E-Auto, Haushaltsgerät und Wallbox durchgehend gleich (Deutsch, Englisch, Spanisch).
- Geräteseiten, Texte: Die Seiten eines Geräts nennen das Gerät im Titel („Speicher: Eckdaten“, „E-Auto: Wallbox“, „Haushaltsgerät: Zeitfenster“). Die Akkugröße des Autos steht „in der App des Autos oder im Datenblatt“ (nicht im Fahrzeugschein), der Tibber-Token mit dem Weg dorthin, „Nur auf Wunsch“ heißt „Nur wenn ich es im Panel anstoße“, die Fundliste bietet „Ein anderes von Hand eintragen“, und der Hinweis auf das erneute Einrichten nennt den ganzen Weg (Einstellungen → Geräte & Dienste → EOS Energiezentrale → Konfigurieren).
- Zeitfenster als Text (zeitvariabler Tarif, §14a Modul 3): Zeiten dürfen so geschrieben werden, wie man sie sagt, etwa „22 Uhr bis 6 Uhr“ oder „0 bis 6 Uhr und 12:30 bis 14 Uhr“ (auch „to“, „and“, „22h-24h“); bisher wurde das abgelehnt.
- Fundliste auf der Integrationsseite: Die Seiten „Gefunden: Speicher / E-Auto / Haushaltsgerät“ wiederholen ihren Titel nicht mehr als Überschrift mit Symbol.

### Bugfixes

- Einrichtung: Geräte und Sensoren der Energiezentrale selbst werden beim Hinzufügen nicht mehr als „gefunden“ angeboten. Vorher erschien das schon eingerichtete E-Auto noch einmal als „E-Auto an der Wallbox“ (und als Wallbox), weil sein Gerät das Modell der Wallbox trägt. Ebenso schlagen die Seiten die eigenen Sensoren der Energiezentrale nicht mehr als Messwert für ein Gerät oder das Haus vor.
- Einrichtung: Ein Tesla, den TeslaMate über MQTT meldet, wird jetzt als E-Auto erkannt, nicht mehr als Hausspeicher. Ladestand, Reichweite und „angesteckt“ sind schon ausgefüllt; das gilt für Geräte mit TeslaMate-Namen und für Sensoren, die nur „tesla“ im Namen tragen (ohne Gerät, dann mit Rückfrage). Ein Powerwall-Speicher und ein Tesla-Wall-Connector bleiben, was sie sind.
- E-Auto-Schritt: Die Liste der Fahrzeuge in EOS wird jetzt mit der in den Optionen eingestellten Wartezeit gelesen (vorher fest 5 Sekunden). Bleibt EOS stumm, zeigt die Einrichtung eine Meldung mit „Noch einmal versuchen“; es wird nichts gespeichert und in EOS kein neues Fahrzeug angelegt, auch nicht auf der Schnellseite der ersten Einrichtung, wenn EOS schon ein unbenutztes Fahrzeug hat. Ein schon gespeichertes Fahrzeug behält seine EOS-Kennung.
- Optionen, Verbindung: Die Speicher-Auswahl liest EOS ebenfalls mit der eingestellten Wartezeit.
- Übersicht, „Was passiert wann?“: Ohne eingerichtete Geräte stand dort „Kein gültiger Plan verfügbar“, obwohl EOS einen gültigen Plan berechnet hatte. Jetzt steht dort, dass EOS geplant hat und es noch nichts zu schalten gibt; der Link „Geräte anlegen und einplanen“ bleibt. Der Schalter „3 Tage“ und die anderen Zeiträume erscheinen nur noch, wenn der Plan etwas enthält, das so weit reicht.
- Übersicht ohne Speicher: Ist kein Speicher eingerichtet, entfallen die Karten „Speicher“, „Speicher voll/leer um“ und die Energie- und Kostenkarten des Speichers, der Speicher im Energiefluss und sein Band im Plan. In der Anordnung der Übersicht bleiben die Karten wählbar.
- Prognosen: Auf einem EOS ohne Prognoseübersicht erklärt die Seite jetzt in einfachen Worten, dass sie eine neuere EOS-Version braucht und der Rest der Energiezentrale auch ohne sie funktioniert, statt einen Endpunkt zu nennen.
- Geführte Einrichtung, Strompreis und Einspeisevergütung: Ein Preisanbieter, den die Einrichtung nicht abfragt, galt als „Festpreis“ („Zurzeit: Festpreis, 30 ct“), und **Bestätigen** hätte ihn durch den Festpreis ersetzt. Das betraf zum Beispiel den Residuallast-Preis, SMARD, Akkudoktor und den Import. Börsenpreis-Anbieter (Energy-Charts, Residuallast, SMARD, Akkudoktor) gelten jetzt als „Börsenpreis“ und bleiben beim Bestätigen derselbe Anbieter, mit Zone, Aufschlag und Mehrwertsteuer wie in EOS. Alles andere (Import, unbekannte Anbieter) zeigt die Einrichtung als „Wie in EOS eingestellt“ und lässt es unberührt, solange man keine andere Art wählt; dann fragt sie auch nicht nach dem Netzentgelt. Bei der Einspeisevergütung ebenso (Dvhub, Tibber, Akkudoktor, Import).
- Geführte Einrichtung, Dachflächen: Die Leistung erschien mit bis zu sechs Nachkommastellen („1,98619 kWp“); sie hat jetzt höchstens zwei.
- Integrationsseite: **Hub hinzufügen** erschien auch mit eingerichtetem Eintrag, obwohl die Integration nur eine Anlage steuert; ein zweiter Eintrag wurde erst im Formular abgelehnt. Die Integration erlaubt jetzt einen Eintrag (`single_config_entry`), Home Assistant blendet den Knopf dann aus und startet keine Erkennung mehr. Eine neue IP-Adresse des eigenen EOS übernimmt deshalb der laufende Eintrag selbst: Er achtet auf die mDNS-Ankündigung `_akkudoktor-eos._tcp` und übernimmt die Adresse wie bisher nur, wenn EOS dort antwortet; eine Adresse mit Namen bleibt, ein von Hand eingerichteter Eintrag erhält die Kennung von EOS an seiner Adresse. Dafür muss die Zeroconf-Integration von Home Assistant laufen. Siehe `README.md`.
- Geführte Einrichtung und **Speicher hinzufügen**, Speichergröße: Das Feld schlug eine Größe vor, die nicht vom Akku stammen musste (gemeldet: 77 kWh), und zeigte ohne Vorschlag „0“. Vorgeschlagen wird jetzt nur die Größe, die das Energie-Dashboard für den Akku kennt: seine Größe in kWh oder der Wert seines Kapazitätssensors (Wh, kWh oder MWh), und nur zwischen 0,5 und 200 kWh. Sonst bleibt das Pflichtfeld leer; der Hilfetext nennt das Datenblatt („z. B. 10 kWh“). Beim Bearbeiten eines vorhandenen Speichers bleibt dessen Größe, auch 0 für unbekannt. Siehe `README.md`.
- „Speicher voll oder leer um“ (`tile_battery_outlook`): Wurde der Speicher laut Prognose schon im laufenden Abschnitt voll oder leer, war der Zeitpunkt „jetzt“ und änderte sich bei jeder Aktualisierung; das Logbuch des Speichers bekam alle 10–20 s einen Eintrag. Der Sensor zeigt jetzt die Minute, behält seinen Wert, solange sich die Prognose um weniger als 5 Minuten verschiebt oder der Zeitpunkt schon erreicht ist, und ändert sich bei einer echten Verschiebung oder beim Wechsel zwischen voll, leer und gleichbleibend. Im gleichbleibenden Zustand fehlt das Attribut `soc`, das sich mit jeder Messung änderte; der Speicher-SoC steht im eigenen Sensor. Siehe `README.md`.
- Geräte in Home Assistant, Namen am Speicher: Entitäten am Gerät eines Speichers wiederholen „Speicher“ nicht mehr. Die Geräteseite zeigt am Gerät „Hausakku“ „Ladestand“, „Laden / Entladen“, „Ladeleistung“, „EOS-Modus“, „Steuerung“, „Mindest-Ladestand“, „Maximaler Ladestand“, „Untergrenze für PV-Ladestart“ und „Voll oder leer um“ statt „Hausakku Speicher-SoC“ oder „Hausakku Hausspeicher-Untergrenze für PV-Ladestart“; die eigenen Werte eines Speichers der Speichergruppe heißen „Ladestand“ statt „SoC“. Am Gerät „E-Auto“ heißt die Freigabe „Ladesteuerung“ statt „E-Auto E-Auto-Ladesteuerung“. An EOS Energiezentrale (Speichergruppe, Summen der Fahrzeugliste) bleiben die Namen mit Speicher bzw. Fahrzeug. Bestehende Entity-IDs ändern sich nicht. Siehe `README.md`.
- Strompreis aus EOS: Ohne eigenen Preissensor meldete die Integration direkt nach dem Start (etwa nach der Ersteinrichtung mit dynamischem Tarif) kurz die Warnung „Keine gültigen Messwerte für: Strompreis“ (`sources_unavailable`, Ursache `state_unavailable`), weil die erste Abfrage vor dem ersten Preisabruf bei EOS lief. Bis dieser Abruf beantwortet ist, höchstens zwei Minuten, gilt der Preis jetzt als noch unbekannt (`pending`) statt als Störung; ein fehlgeschlagener Abruf wird weiter sofort gemeldet. Siehe `docs/LOGGING.md`.
- EOS 0.4.0, Entladegrenze: Plante EOS im Eigenverbrauch nur einen Teil der Entladeleistung (`SELF_CONSUMPTION` mit Faktor unter 1), entlud der Speicher trotzdem bis zur vollen eingestellten Leistung. Der geplante Anteil der Entladeleistung, mit der EOS rechnet, wird jetzt eingehalten; nur die ausdrücklich aktivierte PV-Unterstützung des Fahrzeugs hat weiter Vorrang. Pläne älterer Optimierer sind nicht betroffen, weil der Faktor dort etwas anderes bedeutet. Siehe `docs/EOS_COMPATIBILITY.md`.
- Ladeplan, mehrere Fahrzeuge: Laden mehrere Fahrzeuge laut EOS-Plan gleichzeitig, rechnete der Ladeplan jedes Fahrzeugs mit dem ganzen Netzbezug und dem ganzen PV-Überschuss der Anlage; dieselben kWh und Kosten erschienen so bei mehreren Fahrzeugen. Gleichzeitig ladende Fahrzeuge teilen sich Netzbezug und PV-Überschuss jetzt nach ihrer geplanten Leistung, und Sofortladen zählt nur den PV-Überschuss, den die Pläne der anderen Fahrzeuge übrig lassen.
- EOS 0.4.0 (OHMRAKEL42): Anteile beim Netzladen des Speichers, bei der Entladung ins Netz und beim Laden eines Fahrzeugs bezogen sich auf die lokal eingestellte Leistung statt auf die Leistung, mit der EOS plant. Jetzt gelten `max_charge_power_w` und `max_discharge_power_w` aus der EOS-Lösung, höchstens die lokale Einstellung; Netzladen bleibt außerdem unter `max_grid_charge_power_dc_w`. Eine Bezugsgrenze zur Spitzenlastkappung (`peak_shaving_threshold_w`) wird beachtet: Netzladen bleibt darunter, und Bezug darüber deckt der Speicher in jedem Modus, soweit Ladestand und `battery_discharge_w` es zulassen. Siehe `docs/EOS_COMPATIBILITY.md`.
- Huawei SUN2000/LUNA2000 (Modbus TCP): Übernahm der SDongle den Start einer Netzladung erst nach Ablauf der Bestätigung, hielt das Plugin die eigene erzwungene Ladung für fremd (`reason` `forcible_foreign`, „Forcible charge/discharge active outside this plugin“) und die Steuerung schaltete sich ab, bis sie von Hand wieder eingeschaltet wurde. Eine aktive erzwungene Ladung oder Entladung gilt jetzt bis knapp 6 Minuten nach dem letzten eigenen Start als eigene und wird erneuert oder beendet, auch bei der Rückgabe. Eine fremde erzwungene Ladung schaltet die Steuerung weiterhin ab. Siehe `docs/PLUGINS.md` (#98).
- Speicher (Huawei SUN2000/LUNA2000): War im Wechselrichter „Laden aus dem Netz“ ausgeschaltet, schaltete ein von EOS geplantes Netzladen die Steuerung jedes Mal ab, und Log und Hinweis nannten nur einen allgemeinen `ModbusError` (#153). Jetzt läuft die Steuerung weiter, hält stattdessen den Ladestand (keine Entladung, PV-Laden bleibt möglich) und zeigt die Warnung `battery_grid_charge`, bis Netzladen wieder angenommen wird oder nicht mehr geplant ist. Verbietet der Gerätezustand einen anderen Speicherbefehl (falscher Betriebsmodus, fremde erzwungene Ladung, fehlender Akkuzustand, falsches Gerät, ungültige Leistungsgrenzen), schaltet die Steuerung wie bisher ab, nennt die Ursache aber jetzt in Log, Diagnosedaten und Hinweis (`reason`). Plugins melden ein abgelehntes Netzladen über die neue SDK-Ausnahme `GridChargeUnavailable`. Siehe `docs/LOGGING.md` und `docs/PLUGINS.md`.
- Übersicht: War der Browser länger nicht aktiv, blieben die Kacheln mit Monats-, Jahres- und Vergleichswerten leer („Wird geladen …“ bzw. „Noch keine Werte“), bis die Seite neu geladen wurde oder nach bis zu 5 Minuten die nächste Abfrage kam. Home Assistant trennt die Verbindung eines Browsers im Hintergrund; die Abfrage der Kachelwerte schlug dann fehl. Jetzt fragt die Übersicht die Werte erneut ab, sobald wieder ein Snapshot eintrifft, frühestens 15 Sekunden nach dem Fehler.
- Anlagen ohne Speicher: Die Fahrzeugsteuerung wartete ohne Hinweis dauerhaft auf Speicher-Messwerte und auf eine Speicher-Anweisung von EOS. Ein Speicher, den die Geräteliste nicht enthält, gilt jetzt als 0 W; ein gültiger EOS-Plan ohne Speicher-Anweisung ist dann kein Fehler und wird als verfügbar angezeigt, auch wenn gerade kein Fahrzeug angesteckt ist; bleibt er aus, gilt wie bisher die begrenzte Wartezeit, bevor eine Störung erscheint. An EOS gehen weder Speichergrenzen noch Speicher-Messwerte, und ein in EOS fehlender Speicher wird in der Bilanz nicht als Störung gemeldet. Siehe `README.md`.
- EOS-Einrichtungsassistent ohne Speicher: Enthielt die Geräteliste keinen Speicher (nur PV-Wechselrichter oder gar kein Gerät), schlug der Assistent trotzdem einen Speicher `battery1` für EOS vor und schrieb ihn mit. EOS plante dann für einen Speicher, den es nicht gibt. Jetzt geht ohne Speicher in der Geräteliste kein Speicher an EOS.
- Notstrom: Meldete der Speicher Notstrombetrieb, aber gerade keine Messwerte, galt bis zu 30 Sekunden weiter die alte Meldung „Netzbetrieb“. Die frische Meldung zählt jetzt sofort; überbrückt werden nur die fehlenden Messwerte.
- Deye und Speichergruppen, PV-Unterstützung: Ein Deye-Speicher entlud bereits ins Netz, bevor das Fahrzeug Leistung bezog. Die benötigte Leistung wird jetzt nur noch geprüft bzw. freigegeben. In einer Speichergruppe erhält jeder entladende Speicher als `net_demand_w` nur noch seinen Anteil am gemeinsamen Entladebedarf statt des ganzen Werts. Siehe `docs/PLUGINS.md`.
- Einphasige Fahrzeuge erhielten bei anteiliger EOS-Planung bis zum Doppelten des geplanten Stroms. Dreiphasig gilt als volle Leistung einheitlich 16 A × 3 × 230 V = 11.040 W statt 11.000 W, wie der Einrichtungsassistent sie an EOS überträgt. Ein knapp gerundeter EOS-Faktor ergibt keinen Strom unter 6 A und damit keinen Stopp mehr; Geräte- und Netzgrenzen werden dabei nie aufgerundet.
- Mehrere Fronius-Speicher wechselten beim Netzladen in jedem Zyklus zwischen Laden und Neutralstellung. Die Neutralstellung wird nur noch vor einem Wechsel von Modus oder Richtung bestätigt; bei unveränderter Richtung werden Reduzierungen vor Erhöhungen gesendet. Siehe `docs/PLUGINS.md`.
- „Spät laden“ begann in der Nacht der Zeitumstellung im Frühjahr bis zu eine Stunde zu spät. Ein Fahrzeug ohne eigene Wallbox und ohne Kapazität an einer fremden Wallbox schaltete die Steuerung ab. Ohne Kapazität gilt jetzt nur ein gemessener SoC; fällt der Sensor aus, ist der SoC unbekannt statt eingefroren.
- Bilanz: Rückwirkende Festpreise gelten auch für das Vergleichshaus und erzeugen keine scheinbare Ersparnis mehr, auch nicht in älteren Stunden mit Netzbezug ohne Preis; ältere Stunden mit nur teilweise bekanntem Preis fehlen im Vergleich. Lücken in der Einspeisevergütung, auch eine von EOS für jetzt gemeldete, und unbekannte Preise bleiben unbekannt; unvollständige Netzkosten, Vergleiche und Hochrechnungen sind gekennzeichnet oder nicht verfügbar. Feste Wirkungsgrade aus der EOS-Profilanpassung ersetzen die Akkukurve, und der Grund für fehlende Kurven bleibt sichtbar. In der Übersicht sind Kostenvergleich, Kostenprognose und Einspeisevergütung ohne bekannten Preis nicht verfügbar statt 0 €; nur teilweise bekannte Kosten, auch die Netzkosten mit Netzladen des Speichers ohne Preis, sind als bekannter Anteil gekennzeichnet, ebenso Netzbezug und Netzsaldo in der Auswertung. Siehe `README.md`.
- Einstellungen: Bei Speicher, Regelung und Feiertagen werden nur geänderte Felder gespeichert; zwischenzeitlich in Home Assistant geänderte Akkugrenzen bleiben erhalten. Ob ein Speichern die Akkugrenzen an EOS übergibt, entscheidet jetzt das Backend: Das erste Speichern dieser Einstellungen im Panel übergibt sie weiterhin, auch wenn nur andere Felder geändert wurden; bei Anlagen ohne Speicher und bei Änderungen über Home-Assistant-Entitäten nicht. Ein manueller PV-Preis darf nicht leer sein; ein gespeicherter genauerer Preis blockiert das Speichern anderer Kosten nicht. Ändert sich der Zustand während der Rückfrage zur Steuerung, wird neu gefragt statt umgekehrt geschaltet.
- Ladeplan: Neue und geänderte Ladeziele gehen beim ersten Aktualisieren nicht mehr verloren. Sofortladen zählt PV nur bis zum Ladeende, ein genau zur Abfahrt erreichtes Ziel gilt als erreicht, und ohne Fahrzeugsteuerung steht „nur Anzeige“.
- Auswertung und Übersicht: Negative Stromkosten erscheinen im Euro-Diagramm mit genau einem Vorzeichen, Spitzenstunden zeigen ihre gebuchten Kosten (bei nur teilweise bekanntem Preis als bekannter Anteil gekennzeichnet), und im Euro-Diagramm zeigt die Achse das Vorzeichen, die Legende keine feste Richtung mehr. Nach einem Ladefehler stehen keine Werte eines anderen Zeitraums unter der Überschrift, statt „kein Verbrauch“ steht, dass der Bericht nicht geladen werden konnte, und der Fehler einer schon verlassenen Auswahl verwirft den angezeigten Bericht nicht. Akkuladung gilt nur dann als PV-Überschuss, wenn die PV-Leistung nach dem Hausverbrauch ausreicht; bei gemischter Ladung zählt nur der Netzanteil als Netzladung.
- Mehrere Wallboxen, Ausschalten: Wurde die Steuerung kurz nach einem Ladestart ausgeschaltet, blieben die Wallboxen eingeschaltet und die Freigabe galt trotzdem als erledigt, weil der Stopp den Zustand von vor dem Start prüfte. Der Stopp liest jetzt den aktuellen Zustand. Zeigt Home Assistant den eigenen Start noch nicht, wird der Stopp trotzdem gesendet und gilt erst mit einer späteren Rückmeldung als bestätigt; ging der Start verloren, genügt nach 60 s das gelesene „aus“. Eine geschaltete Steckdose in einer Anlage mit mehreren Wallboxen löste außerdem bei jedem Start einen Fehler aus; nach dem Ausschalten bleibt sie nicht mehr reserviert. Siehe `docs/PLUGINS.md`.
- Wallbox antwortet nicht: Überlast kurz nach dem Start, ein erreichtes Ladeziel und die Speicher-Untergrenze der PV-Unterstützung stoppen die Ladung jetzt auch während einer überbrückten Ablesung. Ein gescheiterter Stopp wird wiederholt, bis er bestätigt ist, auch wenn sein Anlass inzwischen entfallen ist, und eine Speicherunterstützung endet mit dem Stopp. Siehe `docs/LOGGING.md`.
- EOS-Ausfall: Nach Ablauf der fünf Minuten lief eine Ladung nach Plan bis zu 15 Minuten weiter, auch über einen bekannten Stopp hinaus. Das gilt nur noch, solange EOS eine laufende Berechnung meldet. Siehe `README.md`.
- Langsame EOS-Antworten: Messwerte gehen erst nach der Regelung an EOS und verzögern Stopps und Gerätebefehle eines Zyklus nicht mehr. Während einer Berechnung bleibt die letzte Prognose im Panel erhalten, auch bei einer Abfrage im Hintergrund, die schon vor Beginn der Berechnung lief, und wird nach deren Ende sofort neu gelesen.
- Einrichtungsassistent: Neue Fahrzeuge an Ladegeräten ohne laufende Grenzwert-Übertragung erhalten Stromstufen ab 6 A statt dauerhaft `charge_rates: [0]`; ein erneuter Durchlauf gibt gesperrte Fahrzeuge frei. Die Speicherkapazität stammt aus der Geräteliste, auch bei einem einzelnen Speicher. Eine geänderte Wechselrichter-ID wird abgelehnt, solange ein anderer Wechselrichter denselben Speicher verwendet. Siehe `docs/EOS_SETUP.md`.
- EOS: Ein gelöschtes Ladeziel hinterlässt bei Fahrzeugen mit Profil keine leere SoC-Spanne mehr, mit der EOS die Planung ablehnt; wird ein Fahrzeug ohne Ladeziel wieder freigegeben, plant EOS es auch nicht bis 100 %. Prognosewerte werden unabhängig vom Zeitzonen-Offset und an Umstellungstagen dem richtigen Zeitabschnitt zugeordnet. Siehe `docs/EOS_COMPATIBILITY.md`.
- Speicher anlegen, Vorschläge für Messwerte: Als Ladestand des Speichers wurde der Ladestand eines Autos vorgeschlagen, als Lade- oder Entladeleistung die Leistung der Solaranlage, einer Wallbox oder die Sollleistung eines Heizstabs; bei einem gefundenen Energiemanager füllte die Seite so Felder, die die Erkennung bewusst leer gelassen hatte. Vorgeschlagen wird jetzt nur, was nach Geräteklasse oder Einheit und Namen zum Speicher gehört, bei einem gefundenen Gerät nur dessen eigene Messwerte; Namen anderer Gerätearten, Grenzen, Ziel- und Sollwerte, Diagnosewerte und Telefone scheiden aus. Lieber bleibt ein Feld leer.
- Geführte Ersteinrichtung, Leistung des Speichers: EOS plante einen einzelnen Speicher mit der Vorgabe von 4,76 kW Lade- und Entladeleistung statt mit der Leistung dieses Speichers. Die Einrichtung übernimmt jetzt die Leistung des Speichers (ohne Angabe die halbe Größe je Stunde) als Grundlage für EOS und die Regelung.
- Geführte Einrichtung, Ergebnis-Seite: War das Einrichten schon beim Absenden der Zusammenfassung fertig, übersprang Home Assistant die Ergebnis-Seite und legte den Eintrag sofort an. Die Einrichtung zeigt das Ergebnis jetzt immer.

### Breaking Changes

- Keine.

### Security

- EOS-Einrichtungsassistent: Ein neu eingetragener Tibber-Token geht nur an EOS. Er steht weder im Eintrag von Home Assistant noch im Protokoll; die Vorschau zeigt ihn als `***`, und die Bestätigung nach dem Schreiben akzeptiert den von EOS maskierten Wert. Siehe `README.md`.

## 1.1.1 - 2026-12-14

### Features

- Keine.

### Bugfixes

- Modbus-Speicher (u. a. Huawei SUN2000/LUNA2000): Quittierte ein ausgelastetes Gerät einen Speicherbefehl einmal nicht korrekt (`not_acknowledged`) oder meldete es sich mit der Modbus-Ausnahme 5/6 als beschäftigt, schaltete sich die Steuerung sofort und dauerhaft ab, obwohl Modbus gleich danach wieder normal lief (#153). Solche Fehler gelten jetzt wie eine verspätete Rückmeldung als kurz: Der Befehl wird bis zu 30 Sekunden lang erneut gesendet und per Rücklesen bestätigt; erst danach schaltet die Steuerung wie bisher ab. Außerdem nennen Log, Diagnosedaten und Hinweis die Ursache eines fehlgeschlagenen Gerätebefehls (`reason`, `exception_code`; z. B. „Gerät hat Befehle nicht korrekt bestätigt“ oder „Gerät ausgelastet“), und das Huawei-Plugin führt auch fehlgeschlagene Schreibzugriffe in seinen Diagnosedaten. Siehe `docs/LOGGING.md`.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.1.0 - 2026-12-14

### Features

- Spanisch (es-ES) als Sprache: vollständiges Panel-Sprachpaket (Beitrag von @rafasalsa75), spanische Einrichtungs- und Options-Dialoge, Entitätsnamen und Startmeldungen des Panels. `es` ist in der Option „Panel-Sprache“ wählbar; mit `auto` folgt das Panel einer spanischen Home-Assistant-Sprache. Spanisch wird künftig wie Deutsch und Englisch bei jeder Textänderung mitgepflegt. Siehe `README.md`.
- Laden ohne EOS-Plan: Lieferte EOS keinen neuen Plan, etwa weil sein Wetterdienst stundenlang ausfiel, lud ein Fahrzeug mit Ladeziel gar nicht und verfehlte das Ziel. Fehlt der Plan für das Fahrzeug länger als 15 Minuten, lädt die Energiezentrale ein aktives Ladeziel jetzt ersatzweise selbst in den günstigsten Zeiten der EOS-Preisprognose vor der Abfahrt, ohne Preise sofort („Ersatzladen“, Hinweis und Log `plan_fallback`). Der Hinweis zu einem unbrauchbaren EOS-Plan nennt außerdem die Ursache: kein neuer Plan seit über einer Stunde (`plan_stale`) oder fehlende Anweisung für ein Gerät (`plan_incomplete`). Siehe `README.md` und `docs/LOGGING.md`.

### Bugfixes

- CI, Code scanning: Pull Requests aus Forks ließen sich nicht mergen („Code scanning is waiting for results from CodeQL“), weil das CodeQL-Default-Setup von GitHub keine Fork-PRs analysiert, das Ruleset für `main` aber CodeQL-Ergebnisse verlangt. CodeQL läuft jetzt als eigener Workflow (`.github/workflows/codeql.yml`) für Python, JavaScript/TypeScript und GitHub Actions bei jedem PR nach `main`, auch aus Forks, sowie bei Pushes auf `main` und wöchentlich. Das Default setup muss dafür einmalig deaktiviert werden. Siehe `docs/CI.md`.
- Zeitleiste des Speichers: Geplante Abschnitte wurden nur nach dem EOS-Modus beschriftet; `NON_EXPORT` erschien deshalb auch nachts ohne PV und ohne Akkuleistung als „Solar charging“/„PV-Laden“. Geplante Abschnitte heißen jetzt danach, was der Speicher laut Prognose tut (PV-Laden, Netzladen, deckt das Haus, hält Ladestand), und werden stundenweise geteilt, wenn sich das ändert; Farbe und Legende zeigen weiter den EOS-Modus, der angetippte Abschnitt nennt beides. Gilt für die Übersicht und die Speicherseite. Siehe `README.md` (#146, gemeldet von @rafasalsa75).
- Prognose (EOS 0.4.0): Lieferte EOS die Startzeit der Optimierung in UTC (`…Z`), wurde die Prognose außerhalb von UTC nie angezeigt („The EOS forecast could not be read“, `EOS solution start is unknown`). Die Startstunde wird jetzt in der in EOS eingestellten Zeitzone (`general.timezone`) verglichen; die Zeitzone wird höchstens stündlich neu gelesen. Ist sie nicht gesetzt oder unbekannt, gilt wie bisher die Zeitangabe von EOS. Kann EOS die Konfiguration nicht liefern, zeigen Diagnose und Log jetzt die eigentliche Ursache, etwa eine Zeitüberschreitung (Beitrag von @rafasalsa75).
- NRGkick Gen2 (lokale API): Ladevorgänge brachen beim Start immer wieder ab („Vehicle charging paused by control: reason=wallbox_power_missing“ bzw. `wallbox_phases_missing`). Die NRGkick meldet in den ersten Sekunden eines Ladevorgangs eine leicht negative Leistung (z. B. −21 W) und bei „lädt“ noch offene Relais (`relay_state` 0); beides galt als fehlender Messwert und pausierte die Regelung sofort. Leistungen bis −100 W gelten jetzt als 0 W, und bei offenen Relais gilt die eingestellte Phasenzahl. Siehe `docs/PLUGINS.md`.
- Prognose: Konnte die EOS-Prognose nicht gelesen werden, zeigte das Panel nur „Die EOS-Prognose konnte nicht gelesen werden“ ohne Ursache (#146). Hinweis und Log nennen jetzt die Ursache: Zeitüberschreitung, EOS nicht erreichbar, HTTP-Fehler von EOS, Start der Lösung passt nicht zum Lauf (Zeitzone oder laufende Berechnung) oder unvollständige Antwort. Die Diagnosedaten enthalten sie unter `details.reason`; ein Ursachenwechsel wird protokolliert. Siehe `docs/LOGGING.md`.
- Tests, Prognose: Die Formatprüfung der EOS-Prognose stützte sich nur auf künstliche Testdaten mit lokalem Zeitversatz (`+01:00`); dadurch fiel der UTC-Fall (`…Z`) aus #143 in der CI nicht auf (#146). Anonymisierte echte Antworten von EOS 0.4.0-Dev (Health mit `…Z`, stündliche GENETIC-Lösung, Preisprognose; Beitrag von @rafasalsa75) liegen jetzt in `tests/fixtures/eos/` und werden in beiden Schreibweisen der Startzeit geprüft. Keine Änderung an der Integration. Siehe `docs/EOS_COMPATIBILITY.md`.
- Abhängigkeit `homeassistant` von 2026.12.1 auf 2026.12.2 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.7 - 2026-12-13

### Features

- Keine.

### Bugfixes

- GitHub Action `github/codeql-action/upload-sarif` von Commit `915412ff23e8b7659517e607487dbeae018f2934` auf Commit `819595899d1cfe1cc8699600736abce75d59edb3` aktualisiert (CI); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.6 - 2026-12-11

### Features

- Keine.

### Bugfixes

- CI: Bekannte Advisories aus `pip-audit` oder `npm audit` blockierten jeden Lauf, auch wenn es keine behobene Version gibt (aktuell `orjson` 3.13.0, von Home Assistant exakt gepinnt). Ein vollständiger Audit-Bericht, der nur bekannte Advisories enthält, erzeugt jetzt je Advisory eine Warnung und eine Tabelle in der Zusammenfassung des Laufs; der neue Job „Accept dependency findings“ wartet am geschützten Environment `dependency-findings` auf die Annahme durch einen Freigeber. **Reject** oder keine Freigabe lässt „Required checks“ fehlschlagen. Scannerfehler, unvollständige Berichte und alle übrigen Scanner bleiben harte Fehler; ohne Required reviewer am Environment schlägt der Job fehl. Siehe `docs/CI.md`.
- CI, Code scanning: `npm audit` erscheint jetzt wie pip-audit unter **Security → Code scanning** (Tool „npm audit“, Fundstelle in `frontend/package.json`). Neue Advisories bereits gepinnter Abhängigkeiten erschienen in der Standardansicht erst nach dem nächsten Push auf `main`; ein täglicher Zeitplan-Lauf scannt `main` jetzt ohne Push. Er führt nur „Source security“ aus und veröffentlicht nichts.
- NRGkick (lokale API): Ein Phasenwechsel wurde als Wallbox-Fehler gemeldet und pausierte die Regelung, obwohl die Box umgeschaltet hatte, weil sie die neue Phasenzahl erst einige Sekunden nach dem Befehl meldet. Der Befehl wird jetzt gesendet und über die folgenden Messungen bestätigt (pausierte, leistungslose Box mit der angeforderten Phasenzahl, höchstens 45 s); bis dahin bleibt die Box pausiert. Siehe `docs/PLUGINS.md`.
- Ladeplan: Netzlade-Intervalle unterschiedlicher Leistung wurden zu einem Abschnitt zusammengefasst und mit gemittelter Leistung und daraus abgeleiteten Phasen angezeigt (z. B. „1-phasig mit 2,9 kW“, während die Wallbox 7,5 kW dreiphasig lud). Netzladen wird jetzt nur bei etwa gleicher Leistung zusammengefasst; jede Ladestufe zeigt ihre eigene Leistung und Phasen. Siehe `README.md`.
- Abhängigkeit `vite` von 8.3.8 auf 8.4.0 aktualisiert (`frontend/package.json`); automatisch erfasst.
- Abhängigkeit `homeassistant` von 2026.12.0 auf 2026.12.1 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.5 - 2026-12-10

### Features

- Keine.

### Bugfixes

- Abhängigkeit `@types/node` von 26.6.9 auf 26.6.11 aktualisiert (`frontend/package.json`); automatisch erfasst.
- Abhängigkeit `vitest` von 5.1.1 auf 5.1.2 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.4 - 2026-12-10

### Features

- Keine.

### Bugfixes

- EOS-Berechnung: Die fünfminütige Ausblendung vorübergehender EOS-Warnungen nach dem Start einer Berechnung (u. a. `eos_cached`, `battery_limits`) endete, sobald ein ausgelastetes EOS die Statusabfrage nicht mehr beantwortete. Sie gilt jetzt ab dem gemeldeten Start auch dann bis zu ihrem Ende; sie wird dadurch weder verlängert noch ohne gemeldete Berechnung geöffnet. Siehe `README.md`.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.3 - 2026-12-10

### Features

- Keine.

### Bugfixes

- go-e: „Ausstecken simulieren“ war nicht wie vorgesehen auf zwei Versuche begrenzt. Meldete der go-e nach einem simulierten Ausstecken für einige Sekunden „lädt“ und danach wieder „fertig“, begann die Zählung neu, sodass ein Fahrzeug, das nicht laden wollte, immer wieder ausgesteckt wurde. Jetzt beginnt die Zählung erst neu, wenn das Fahrzeug abgesteckt wird oder mindestens 60 Sekunden lang mit Leistung lädt. Siehe `docs/PLUGINS.md`.
- EOS-Messwerte: Antwortete ein langsames EOS während einer Berechnung nicht auf die Übertragung von Ladestand und Leistung, erschien bei jeder Berechnung die Warnung `eos_measurements`. Während EOS rechnet, wartet die Energiezentrale jetzt höchstens 5 Sekunden auf eine Antwort; eine Zeitüberschreitung gilt dann nicht als Fehler, und die Werte werden direkt nach der Berechnung gesendet. Als laufend gilt die zuletzt gemeldete Berechnung auch dann, wenn EOS die Statusabfrage währenddessen nicht beantwortet, höchstens 15 Minuten lang. Antwortet EOS auch während der Berechnung, ändert sich nichts. Siehe `docs/LOGGING.md`.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.2 - 2026-12-09

### Features

- Keine.

### Bugfixes

- EOS-Assistent: Mit EOS 0.4.0rc4 brach die Vorschau mit „nicht unterstützt“ ab, weil der Assistent den Planungshorizont in die GENETIC-Einstellungen (`optimization.algorithm`, `optimization.genetic.horizon_hours`) schrieb, die es mit dem neuen Optimierer OHMRAKEL42 nicht mehr gibt. Der Assistent erkennt jetzt an den Feldern der EOS-API, wo der Horizont steht, und schreibt ihn bei 0.4.0rc4 nach `optimization.horizon_hours`; ein konfigurierter Nachlauf (`tail_horizon_hours`) wird in beiden Formen bei der Prüfung des Prognosezeitraums berücksichtigt. Ältere EOS-Versionen werden unverändert eingerichtet. Siehe `docs/EOS_SETUP.md`.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.1 - 2026-12-09

### Features

- Keine.

### Bugfixes

- EOS 0.4.0rc4: Die Diagramme zeigen wieder die Prognose (PV, Hausverbrauch, Strompreis, Netz, Speicher und E-Auto). EOS 0.4.0rc4 liefert die GENETIC-Lösung ohne Startzeit, mit Eingangsreihen ab Mitternacht und einem nur anteilig enthaltenen ersten Intervall; die Energiezentrale verwarf die Lösung deshalb vollständig. Die Startzeit wird jetzt aus `/v1/health` gelesen und mit `start_hour` abgeglichen, die Eingangsreihen werden ab dem Planstart gelesen und das erste Intervall über seine tatsächliche Dauer in Leistung umgerechnet. Ältere EOS-Versionen werden unverändert gelesen. Siehe `docs/EOS_COMPATIBILITY.md`.
- Abhängigkeit `@types/node` von 26.6.6 auf 26.6.9 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 1.0.0 - 2026-12-07

### Features

- Protokoll für die Fehleranalyse: Änderungen an Lademodi und Einstellungen sowie das Übernehmen und Abgeben der Steuerung stehen als INFO mit ihrer Quelle im Log (`panel`, `entity:user`, `entity:automation`, `entity:system`), z. B. `Charging mode changed: mode=fast state=on scope=vehicle/1 source=panel`. So lässt sich erkennen, ob ein Wechsel aus dem Panel, von einer Person in Home Assistant oder von einer Automation kam. Schalter erscheinen mit ihrem Zustand, alle übrigen Einstellungen nur mit ihrem Namen; Ziel-SoC, Abfahrtszeiten, Grenzwerte und Benutzerkennungen werden nicht protokolliert. Neu ist außerdem `Vehicle late charging decision: state=<off|hold|charge>` bei jedem Wechsel der Entscheidung für ein Ladeziel „so spät wie möglich“ und im Debug-Log Beginn und Ende einer überbrückten Geräteablesung (`Device reading held` / `Device reading hold ended`). Siehe `docs/LOGGING.md`.

### Bugfixes

- Projektstruktur (ohne Änderung an der Integration): Die Tests liegen nach Fachbereichen in `tests/energy/` (control, vehicles, measurements, eos, accounting, views, plugins), `tests/integration/`, `tests/tooling/` und `tests/js/`. Gemeinsame Hilfen stehen in `tests/helpers/`; Testdateien importieren nicht mehr voneinander. Dadurch laufen 28 Controller-Tests nicht mehr ein zweites Mal (2075 → 2047 Testläufe, kein Testfall entfällt). Die Referenzdokumentation liegt jetzt in `docs/` (`CI.md`, `DOCS.md`, `PLUGINS.md`, `LOGGING.md`, `EOS_SETUP.md`, `EOS_COMPATIBILITY.md`, `VICTRON.md`, `VICTRON_MODBUS.md`, `BRANDING.md`); `README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md` und `AGENTS.md` bleiben im Wurzelverzeichnis, alle Verweise sind angepasst. Defekte Umlaute in `CONTRIBUTING.md` sind korrigiert. Neu ist der Projekt-Skill `.claude/skills/energiezentrale-change` für Coding-Agents: Sicherheitsprioritäten, verhaltensorientierte Tests inklusive Fehlerfällen, Fehlerbehandlung, Performance, Changelog- und Doku-Pflege sowie ein Prüfskript, das die für einen Diff nötigen Prüfungen ausführt und nur Ergebnisse ausgibt.
- Quellstruktur (ohne Verhaltensänderung der Regelung): `energy/` folgt dem Muster Ports & Adapters und enthält im Wurzelordner nur noch Pakete: `sdk` (öffentliche Plugin-API), `model` (reine Fachentscheidungen), `control`, `vehicles`, `measurements`, `eos`, `accounting`, `views`, `adapters` (EOS- und InfluxDB-Client, atomares Speichern, lokale Historie) und `plugins` mit den gemeinsamen Transporten für Modbus TCP, OCPP und Fronius unter `plugins/_transport/`. Die Hilfsmodule des Config-Flows liegen unter `flow/` (dort jetzt auch die Protokollierung von Konfigurationsfehlern, `flow/config_logging.py`), die HA-Anbindung des Kerns (Zustandsadapter, Wettervorhersage) unter `bridge/`. Der Coordinator (vorher rund 940 Zeilen) ist in Dienste unter `bridge/` aufgeteilt: EOS-Abgleich und -Abfragen, EOS-Inbetriebnahme, Energiebilanz, Startseite mit Kachelsensoren und Verlauf; er selbst behält Poll, Einstellungsänderungen, Stopp und die Einstiegspunkte für Panel und Entitäten; im Wurzelordner der Integration bleiben nur Dateien, die Home Assistant dort lädt oder per Konvention erwartet. Das bisherige Sammelmodul `clients` ist in HTTP-Transport, HA-Zustände, EOS-Client und InfluxDB-Client aufgeteilt. Die drei gleichartigen atomaren JSON-Speicherfunktionen (Einstellungen, Fahrzeugzuordnung, Übersichtslayout) nutzen eine gemeinsame Funktion; das Layout lehnt damit wie die übrigen Dateien nicht endliche Zahlen ab, die es nach der Validierung ohnehin nicht enthält. Ein neuer Architekturtest (`tests/tooling/test_architecture.py`) prüft die Importregeln statisch: kein `homeassistant` im Kern, Plugins nur über `sdk`, `model` nur mit `sdk`, konkrete Plugins nur über die Plugin-Registry, `views` ohne Zugriff auf Regelung und Backends. Die Tests spiegeln den Quellbaum (`tests/energy/sdk`, `model`, `adapters` usw.). Bei manueller Installation (z. B. Kopie per Samba) den Ordner `custom_components/eos_energiezentrale` vor dem Kopieren löschen, damit keine Dateien der alten Struktur liegen bleiben; HACS ersetzt den Ordner vollständig. Die Namen einzelner Modul-Logger ändern sich entsprechend (z. B. `…energy.sdk.http` statt `…energy.clients`, `…flow.config_logging` statt `…configuration_logging`, `…bridge.eos_sync` für die Meldungen zu an EOS gesendeten Ladezielen und Fahrzeuggrenzen); ein `logger:`-Eintrag für `custom_components.eos_energiezentrale` gilt weiterhin für alle. Zufällige Testfehlschläge bei parallelem Lauf sind behoben: Temporäre Testverzeichnisse liegen im System-Temp-Verzeichnis statt im Repository (ein synchronisierter Ordner wie OneDrive sperrte frisch geschriebene Dateien kurz, sodass das atomare Speichern scheiterte), ein OCPP-Test wartet auf die asynchron gesendeten Trigger, und Wartezeiten in zeitabhängigen Tests sind reine Obergrenzen mit Reserve.
- Quellstruktur Panel (ohne Verhaltensänderung): Panel-Registrierung und Websocket-API (vorher `frontend.py` im Wurzelordner) liegen jetzt in `panel/frontend.py`, die statischen Panel-Dateien und das gebaute Vue-Bundle (vorher `energy/web/`) in `panel/web/`. Die Sprachpakete bleiben in `energy/i18n/`, weil auch das Backend sie für Hinweise und Berichte liest. Die URL des Panels und seiner Dateien bleibt gleich. Der Build schreibt das Bundle nach `panel/web/vue/`; bei manueller Installation den Ordner `custom_components/eos_energiezentrale` vor dem Kopieren löschen, damit das alte `energy/web/` nicht liegen bleibt. Der Logger heißt `…panel.frontend` statt `…frontend`. Ein Architekturtest stellt sicher, dass nur die Einrichtung der Integration das Panel registriert.
- Panel: Ist der Config-Eintrag noch nicht geladen oder ist sein Laden fehlgeschlagen, antworten Panel-Anfragen mit dem Hinweis „nicht bereit“ statt mit einem internen Fehler.
- EOS: Fehlt ein konfiguriertes Fahrzeug in der EOS-Konfiguration oder ist deren Gerätebereich unvollständig, meldet das Senden von Ladeziel und Fahrzeuggrenzen jetzt den Grund „Ressource fehlt“ statt eines internen Fehlers; an EOS wird dabei nichts geschrieben.
- InfluxDB: Eine leere, unvollständige oder anders aufgebaute Antwort der InfluxDB wird als ungültige Antwort (`ValueError`) gemeldet; bisher erschien sie je nach Form als interner `IndexError`, `KeyError` oder `TypeError` im Hinweis zum Verlauf.
- Tests: Neue Verhaltenstests prüfen die Schnittstellen fachlich: Panel-API durch den echten Websocket-Dispatcher von Home Assistant (Formatprüfung, Administratorrecht, Fehlercodes ohne eingereichte Werte), EOS-Inbetriebnahme, Abgleich der Fahrzeuggrenzen mit EOS, fehlerhafte EOS- und InfluxDB-Antworten, Messwerte zusätzlicher Plugin-Werte, native Entitäten (eindeutige IDs, Übersetzungen, Einheiten, fehlende Werte), Gerätebefehle über Home-Assistant-Dienste (ungültige Befehle, Dienstfehler, Zeitüberschreitung) sowie Abbrüche und Fehler im Konfigurations- und Optionsdialog. Bestehende Home-Assistant-Tests nutzen eine gemeinsame Basis und HAs öffentliche Aktualisierung statt interner Methoden.

### Breaking Changes

- Plugin-API: Die öffentlichen Module für Geräte-Plugins liegen jetzt im Paket `energy/sdk/`; die bisherigen Module `contracts`, `domain`, `failures`, `sanitiser`, `clients`, `device_io`, `entity_wallbox`, `power_supply`, `plugin_parameters` und `plugin_diagnostics` direkt unter `energy/` entfallen ohne Weiterleitung. Eigene lokale Plugins importieren stattdessen `from ..sdk import …` (alle öffentlichen Namen stehen in `energy/sdk/__init__.py`) und gemeinsame Transporte aus `._transport` (z. B. `from ._transport.modbus_tcp import ModbusTCP`). `energy/control/drivers.py` exportiert nur noch die Plugin-Listen der Registry, nicht mehr einzelne Plugin- und Vertragsklassen. Die Plugin-API-Version (2), Konfigurationen, Entitäten und gespeicherte Daten bleiben unverändert; mitgelieferte Plugins sind angepasst. Siehe `docs/PLUGINS.md`, Abschnitt „Eigenes Plugin entwickeln“.

### Security

- Keine.

## 0.38.3 - 2026-12-06

### Features

- Keine.

### Bugfixes

- Tests und CI: Einige Tests sprachen bisher über die Standard-EOS-Adresse `homeassistant.local:8503` einen im lokalen Netz erreichbaren EOS-Server an. Die Testumgebung lässt jetzt jede Namensauflösung außer `localhost` und Loopback scheitern. Die Python-Tests laufen in der CI parallel (`pytest-xdist` 3.8.0, neu in `requirements-dev.txt`) und mit pip-Cache. Panel- und Frontendprüfungen laufen in einem eigenen Job „Panel and frontend“ parallel dazu; er installiert für den echten Backend-Vertrag der Panel- und Komponententests nur die HA-Testumgebung. Der Folgelauf nach der Changelog-Bereinigung übernimmt auch dessen Ergebnis. Lange Bestätigungswartezeiten in den Tests sind über Modulkonstanten verkürzt. Dafür nutzen go-e (HTTP-Timeout 3 s) und OCPP (Befehlstimeout 10 s) benannte Konstanten; die Werte bleiben gleich. Neue Tests decken die Ablehnungen der Plugin-Schnittstelle, ungültige Einstellungen und Abfahrtszeiten, beschädigte gespeicherte Einstellungen, ungültige Fahrzeuglisten, nicht bestätigte OCPP-Befehle, das Semgrep-Regelwerk und die Schutzprüfungen der Release-Pipeline ab. Ein doppelter NRGkick-Test ist zusammengeführt. Der Semgrep-Regelkatalog wird nur noch bei Änderung neu eingelesen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.38.2 - 2026-12-06

### Features

- Keine.

### Bugfixes

- Changelog: Der Quellbranch enthält wieder die vollständige nummerierte Release-Historie. Bisher stand sie nur im Changelog der Release-Tags; auf `main` endete sie bei 0.19.0. Die Bereinigung des Entwurfs (`tools/release.py clean-draft` lokal und der Bot-Commit der CI auf Arbeitsbranches) übernimmt jetzt zusätzlich die Historie aus dem letzten stabilen Release-Tag. Mit jedem Merge gelangt sie nach `main`. Der Folgelauf übernimmt die Prüfergebnisse des Elterncommits auch dann, wenn nur veröffentlichte Abschnitte vor der unveränderten Historie ergänzt wurden. Versionsplanung und Release-Notes sind unverändert.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.38.1 - 2026-12-06

### Features

- Keine.

### Bugfixes

- Plugin „Schaltbare Steckdose (Ein/Aus, fester Ladestrom)“: Das Speichern einer Wallbox mit diesem Plugin schlug immer mit „Adressen, Grenzen und Treiberparameter prüfen“ fehl, weil die Entitätszuordnung nicht dem Wallbox-Vertrag entsprach. Schalter, Leistungssensor und optionaler Stecker-Sensor werden jetzt als Freigabe, Leistung und Status zugeordnet; leere optionale Felder werden akzeptiert.
- EOS-Assistent: Für ein Fahrzeug an der schaltbaren Steckdose schreibt der Assistent jetzt die maximale Ladeleistung aus festem Ladestrom und Phasen sowie `charge_rates: [0, 1]` in die EOS-Konfiguration. EOS plant damit nur „aus“ oder volle Leistung, wie es das Ladegerät kann; zuvor musste das in EOS von Hand eingestellt werden, und ein neu angelegtes Fahrzeug erhielt `charge_rates: [0]`, sodass EOS kein Netzladen plante.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.38.0 - 2026-12-06

### Features

- Spät laden: Ladeziele lassen sich mit „Spät laden“ markieren. Das Backend berechnet den spätesten Ladebeginn aus fehlender Energie, Ladeleistung, 15 % Reserve und 30 Minuten Puffer vor der Abfahrt und hält vorher von EOS geplantes Netzladen zurück; PV-Überschuss lädt weiterhin jederzeit. Ab dem spätesten Beginn lädt das Auto mit voller Leistung bis zum Ziel, auch ohne aktuellen EOS-Plan. Die Fahrzeugansicht zeigt den spätesten Ladebeginn. Schont den Fahrzeugakku, vor allem ohne dynamischen Strompreis.
- Neues Wallbox-Plugin „Schaltbare Steckdose (Ein/Aus, fester Ladestrom)“ (`switched_socket`) für mobile Ladegeräte an einer schaltbaren Steckdose, etwa einen Juice Booster hinter einem Sonoff POWR320D: Schalter, Leistungssensor, fester Ladestrom und Phasenzahl, optional Stecker-Sensor und Fahrzeug-SoC. Die Regelung kennt dafür Ladegeräte mit festem Strom und schaltet nur ein, wenn die volle Leistung gewünscht und möglich ist (PV-Überschuss mit der ganzen Leistung, EOS-Netzladen ab der Hälfte), sonst aus; ein kleinerer Maximalstrom hält die Steckdose aus.

### Bugfixes

- Diagnose der Fahrzeugplanung: Das Log nennt jetzt, warum das Ladeziel oder das Ladeprofil an EOS geschickt wird (z. B. Ziel gelöscht, weil die Wallbox nach einer Zeitüberschreitung keinen Leistungswert lieferte) und welche EOS-Planvorgabe das Laden gerade freigibt oder beendet. Damit lassen sich kurze Ladefenster durch häufige Neuplanung nachvollziehen. Jede Meldung erscheint nur bei einer Änderung und enthält keine Messwerte, Ziel-SoC oder Abfahrtszeiten; das Regelverhalten ist unverändert.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.37.0 - 2026-12-06

### Features

- Übersicht anordnen: Die Startseite lässt sich direkt auf der Übersicht zusammenstellen (Stift-Symbol oben rechts wie bei Home-Assistant-Dashboards oder **Einstellungen → Übersicht**). Im Anordnungsmodus bleiben Kacheln und Bereiche mit echten Werten sichtbar und lassen sich mit Pfeiltasten oder per Ziehen verschieben, entfernen und hinzufügen; neue Kacheln zeigen ihren Wert schon vor dem Speichern. Energiefluss und EOS-Plan bleiben Bereiche in voller Breite. Kacheln mit fester Größe zeigen aktuelle Werte (PV heute, Netzanschluss, Speicher, Strompreis jetzt, Verbrauch jetzt) oder Werte für heute, diesen Monat oder dieses Jahr: Energiemenge, Kosten und Ersparnis für das ganze Haus oder einen Verbraucher (Haushalt, Wärmepumpe, E-Auto), Energiemenge und Kosten des Netzbezugs, durchschnittlicher Strompreis, Energiemenge und Kosten der Speicherentladung, PV-Erzeugung, Autarkie, Eigenverbrauchsquote, Einspeisevergütung, Netto-Stromkosten, Ersparnis aufgeteilt nach Auto und Rest, Kosten im Vergleich zum ganzen Vorzeitraum und eine als Schätzung gekennzeichnete Kostenprognose für Monat und Jahr. Weitere Kacheln zeigen das günstigste Netzfenster der nächsten 24 Stunden, die PV-Prognose für morgen, das nächste EOS-Ereignis, wann der Speicher laut Plan voll oder leer ist, die aktuelle Leistung der Wärmepumpe sowie je Fahrzeug Ladestand, Reichweite und Ladeziel. Elemente lassen sich verschieben, hinzufügen und entfernen. Das Backend prüft und speichert die Anordnung (`overview.json`) und berechnet alle Werte aus denselben Auswertungen wie die Verbrauchsseiten; Monats- und Jahreswerte werden fünf Minuten zwischengespeichert. Ohne eigene Anordnung bleibt die Übersicht wie bisher. Eine unlesbare Anordnung fällt auf den Standard zurück und wird protokolliert.
- Kachelwerte als native Sensoren: Jeder Wert, den eine Kachel der Übersicht anzeigen kann, steht je Zeitraum, Verbraucher und Fahrzeug auch als Sensor in Home Assistant bereit (deutsche und englische Namen), dazu „Haus gesamt“ als aktuelle Leistung. Eine Auswahl gängiger Werte ist aktiviert, die übrigen werden deaktiviert angelegt. Summen eines Zeitraums setzen zu Beginn des Tages, Monats oder Jahres zurück; Nebenwerte stehen als Attribute. Monats-, Jahres- und Vergleichswerte berechnet das Backend nur für aktivierte Sensoren alle 15 Minuten im Hintergrund.
- CO₂-Einsparung: Neue Kachel und Sensoren je Tag, Monat und Jahr. Selbst erzeugte Energie aus PV und PV-geladenem Speicher wird stundenweise mit der CO₂-Intensität des Netzstroms bewertet, aus einem optionalen Sensor (z. B. Electricity Maps, neue Quelle „CO₂-Intensität Netzstrom“) oder mit dem neuen festen „CO₂-Faktor Netzstrom“ in den Kosteneinstellungen (Standard 380 g/kWh). Die Kachel zeigt die Grundlage der Bewertung.

### Bugfixes

- Fahrzeug-Ladeplan: Ein geplanter Ladeabschnitt ohne nennenswerten Netzbezug wurde immer als „PV-Überschuss“ angezeigt, auch wenn EOS das Auto ohne PV, etwa am Abend, aus dem Hausspeicher laden wollte. Das Backend teilt jeden Abschnitt jetzt in Netz, prognostizierten PV-Überschuss über dem Hausverbrauch und Hausspeicher auf. Abschnitte mit überwiegendem Speicheranteil heißen im Zeitstrahl, in der Liste und in der Zusammenfassung „Hausspeicher“. Auch die PV-Seite meldet „lädt mit PV-Überschuss“ nur noch für den prognostizierten PV-Anteil. Die Kostenbewertung bleibt unverändert: Speicherstrom wird wie PV-Strom mit der Einspeisevergütung bewertet. Nur die Anzeige ändert sich, die Regelung nicht.
- Abhängigkeit `homeassistant` der Testumgebung (`requirements-test.txt`) von 2026.11.3 auf 2026.12.0 aktualisiert. Tests, CI-Job (jetzt „Tests Home Assistant 2026.12“) und Entwicklungsdoku laufen gegen Home Assistant 2026.12.0. Die Integration nutzt keine der in 2026.12 geänderten oder entfernten Schnittstellen: Die Konfigurationsdialoge verwenden keine Neuladen-Methoden neben dem Update-Listener, alle Formulare setzen `step_id`, `DeviceInfo` wird nicht als Dictionary verwendet, und das Panel nutzt keine der entfernten `ha-list`-Elemente. Python-Mindestversion (3.14.2) und `PyYAML` (6.0.3) bleiben unverändert. Die Mindestversion für Installationen bleibt Home Assistant 2026.11.0.
- GitHub Action `actions/setup-node` von 7.1.0 auf 7.2.0 aktualisiert (CI); automatisch erfasst.
- Abhängigkeit `vue` von 3.5.45 auf 3.5.46 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.36.1 - 2026-12-04

### Features

- Keine.

### Bugfixes

- Einphasiges Fahrzeug (`Ladephasen des Fahrzeugs` = 1) an einer Wallbox ohne Phasenumschaltung: Meldete die Wallbox selbst drei Phasen, etwa ein go-e Charger, während das Auto nach einer Pause keinen Strom zog, lehnte das Plugin jeden Ladebefehl als „nicht bereit“ ab. Der go-e wurde dabei sogar gestoppt, und die Ladung startete nach einer Pause nicht wieder. Die Regelung rechnet weiterhin mit der einen genutzten Phase, prüft den Ladebefehl im Plugin aber gegen die von der Wallbox gemeldeten Phasen. Eine echte Phasenänderung der Wallbox zwischen Messung und Befehl wird weiterhin abgelehnt. Betrifft auch NRGkick ohne Phasenumschaltung.
- Dokumentation: PLUGINS.md zeigt den Teststand aller Plugins in einer Übersicht (Emulator, Praxistest, an echter Hardware bestätigt). Fronius GEN24 direct Modbus TCP, NRGkick Gen2 local JSON API und Victron GX direct Modbus TCP sind als an echter Hardware bestätigt vermerkt. Laufende Praxistests, auch einer Anlage mit mehreren Speichern, Wallboxen und Fahrzeugen, sind aufgeführt.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.36.0 - 2026-12-03

### Features

- Die Gesamtbilanz zeigt die geschätzte Ersparnis durch die Energiezentrale. Verglichen wird mit einem nachgerechneten Haus mit gleichem Verbrauch, gleicher PV-Erzeugung und gleichen Preisen, aber ohne Steuerung: Vom echten Haus werden nur die Leistungskurve aller Verbraucher und die PV-Erzeugung übernommen. PV versorgt zuerst die Verbraucher, der Überschuss lädt einen gleich großen virtuellen Akku, der beim Mindest-SoC startet, nie aus dem Netz lädt und bis zu seiner maximalen Entladeleistung entlädt, und das Auto lädt ab dem Anstecken sofort mit voller Leistung bis zum aktuellen Ladeziel. Maßgeblich sind der SoC beim Anstecken sowie das aktuelle Ladeziel und die Akkugröße, sodass ein später angelegter oder geänderter Ladeplan sofort wirkt. Hat das Vergleichsauto beim Abstecken (mindestens fünf Minuten gemeldet), beim Löschen oder Ablauf des Ladeziels oder beim Erreichen des Ladeziels durch den tatsächlichen SoC mehr geladen als das echte, wird der Überschuss aus seinen letzten simulierten Ladestunden entfernt, mit Energie und Kosten, sodass beide Häuser auch über Mitternacht in jedem Zeitraum dieselbe Energie laden; bis dahin ist der Vergleich als vorläufig gekennzeichnet. Ein kurz fehlender Ladeleistungswert beendet die Sitzung nicht. Beginn, Zieländerung und Ende einer Vergleichssitzung werden als INFO protokolliert, ohne Messwerte. Beide Häuser werden wie in der Bilanz bewertet: Strom aus dem virtuellen Akku kostet die Einspeisevergütung seiner PV-Ladung einschließlich der leistungsabhängigen Lade- und Entladeverluste, die Kosten mit der Energiezentrale entsprechen dem Netto der Bilanz ohne Grundpreis, einschließlich Speicherstrom zum Speicherpreis. Jede Auswertung zeigt für Tag, Monat und Jahr die Ersparnis in € und % mit den Kosten ohne und mit Steuerung: die Gesamtbilanz, PV-Erzeugung und Netz & Einspeisung für das ganze Haus (die Gesamtbilanz zusätzlich aufgeteilt auf Auto und übrige Verbraucher), Auto und jedes Fahrzeug ihren eigenen Wert, Haus und Wärmepumpe ihren Anteil nach Verbrauch. In der Übersicht ersetzt die Kennzahl „Ersparnis heute“ (in €, darunter die Prozentangabe) die Kennzahl „Strompreis jetzt“. Die Ersparnis wird ab dem Update in der vorhandenen Bilanzdatenbank erfasst.
- Neue Auswertung „Simulation“: Sie stellt den Realbetrieb neben das simulierte Haus ohne Steuerung, mit Kennzahlen (Energiekosten beider Häuser, Ersparnis, Autarkie), einer Tabelle mit Realbetrieb, Simulation und Differenz für PV-Erzeugung, Verbrauch, Netzbezug, Einspeisung, Speicherladung und -entladung, Autarkie, Eigenverbrauchsquote, Speicher-SoC und Energiekosten sowie Diagrammen je Stunde, Tag oder Monat für Energiekosten, aufgelaufene Ersparnis, Netzbezug und Einspeisung und den Speicher-SoC beider Häuser. Ladeenergie, SoC und Ladekosten des Fahrzeugs sowie die Energiekosten ohne Fahrzeug stehen getrennt in der Tabelle; ein eigenes Diagramm zeigt die geladene Energie beider Häuser als Balken und den Fahrzeug-SoC als Linien.

### Bugfixes

- Fahrzeugreichweite: Das gelernte Verhältnis Kilometer je SoC-Prozent bleibt je Fahrzeug über einen Neustart erhalten (`range_factors.json`). Bisher fehlte nach einem Neustart beim Einstellen eines Ziel-SoC die erwartete Reichweite, bis das Auto wieder einen gemessenen SoC ab 10 % meldete.
- Geräte-Plugins: Die 30-Sekunden-Frist für kurze Lese- und Befehlsfehler (Timeout, Verbindungsabbruch, verspätete Rückmeldung) beginnt neu, wenn der vorige Fehlschlag desselben Abrufs oder Befehls mehr als 150 Sekunden zurückliegt. Bisher galt der Beginn des ersten Fehlschlags weiter, bis derselbe Befehl wieder gelang; ein einzelner Timeout z. B. von `apply` oder `release`, Stunden nach einem früheren, erschien deshalb sofort als `plugin_operation_failed`.
- Huawei SUN2000: Der aus AC-Leistung und Netzzähler berechnete Hausverbrauch gilt bei einer leicht negativen Summe bis −200 W (Leistungsänderung zwischen den beiden Abrufen) als 0 W statt als ungültig. Eine stärker negative Summe wird mit dem Grund `out_of_range` statt `invalid_value` gemeldet.
- Wallbox-Lesefehler stoppen keine Ladung mehr: Liefert eine zum Laden freigegebene Wallbox mit angestecktem Fahrzeug kurzzeitig keine Ladeleistung, bleibt der zuletzt bestätigte Befehl bis zu 120 Sekunden bestehen (bisher 30 Sekunden und nur bei ladendem Fahrzeug). Das gilt auch, wenn der Status dabei nur zwischen „verbunden“ und „lädt“ wechselt, etwa wenn ein Fahrzeug nach einer Pause neu startet. Bisher pausierte die Regelung bei jedem solchen Aussetzer (`wallbox_power_missing`) und gab danach wieder frei; manche Fahrzeuge beenden dabei ihre Ladesitzung und laden erst nach erneutem Anstecken. Geänderte Freigabe, Grenzen oder Phasen sowie ein abgestecktes Fahrzeug wirken weiter sofort, und überschreitet der Netzbezug in dieser Zeit die Netzbezugsgrenze, wird die Wallbox trotzdem gestoppt (`grid_limit_during_wallbox_hold`). Hinweise erscheinen wie bisher nach 30 Sekunden.
- go-e Charger (`goe_http_v2`): Ein Lesefehler unmittelbar vor einem Ladebefehl stoppt die Wallbox nicht mehr selbst; das Plugin sendet nichts, und die Regelung behält den letzten Befehl. Eine schnell fehlgeschlagene oder unvollständige Statusabfrage wird einmal sofort wiederholt, eine leicht negative Gesamtleistung bis −50 W gilt als 0 W. Fehlt die Leistung, nennt `plugin_measurements_incomplete` die Ursache (`not_reported`, `invalid_value`, `out_of_range`, Stufe `nrg`) ohne den Messwert.
- Abhängigkeit `vitest` von 5.1.0 auf 5.1.1 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.35.2 - 2026-12-02

### Features

- Keine.

### Bugfixes

- Mehrere Hausspeicher: Lade- und Entladeleistung des zusammengefassten Speichers sind jetzt die Summe der je Gerät eingetragenen Leistungen, wie bereits die Kapazität. Bisher erhielten EOS, Regelung und Anzeige die Werte aus „Technische Grenzen“ (Vorgabe 4760 W), sodass EOS z. B. bei zwei Speichern mit zusammen 18 kWh nur mit der Leistung eines Speichers plante. Bei einem einzelnen Speicher gelten weiterhin die Werte aus „Technische Grenzen“.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.35.1 - 2026-12-02

### Features

- Keine.

### Bugfixes

- Abhängigkeit `ocpp` von 2.1.0 auf 2.2.0 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.35.0 - 2026-12-02

### Features

- Protokollierung: Pausiert die Regelung eine Wallbox, steht der Grund einmal je Ursachenwechsel im Log (`Vehicle charging paused by control: reason=…`), etwa `battery_discharge_missing`, `wallbox_phases_missing` oder `no_charge_demand`, mit Modus, Ort und ob gerade geladen wurde. Fehlende Geräte- oder Messdaten sind eine Warnung, reguläre Pausen INFO; die anschließende Freigabe wird als INFO protokolliert. Das Fronius-Plugin `fronius_modbus` nennt bei fehlender MPPT-Leistung die Ursache (`not_implemented`, `scale_invalid`, `out_of_range`) samt Registeradresse in `plugin_measurements_incomplete`. Messwerte werden nicht protokolliert.

### Bugfixes

- Fronius GEN24 direkt per Modbus (`fronius_modbus`): Skalierungsfaktoren im SunSpec-Bereich −10 bis +10 akzeptieren statt nur −4 bis +4. Der GEN24 meldet kleine DC-Leistungen, etwa nachts, zeitweise mit Skalierung −5; bisher fielen dann PV-, Batterielade- und Batterieentladeleistung gleichzeitig weg. Das löste wiederholte Warnungen `plugin_measurements_incomplete` aus, und die Regelung pausierte währenddessen eine laufende Fahrzeugladung. Unplausible skalierte Werte bleiben weiterhin unbekannt; die Skalierung von Steuerbefehlen ist unverändert.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.34.2 - 2026-12-01

### Features

- Keine.

### Bugfixes

- EOS-Assistent: Wetteranbieter mit den von EOS verwendeten Kennungen `ClearOutside`, `BrightSky` und `OpenMeteo` anbieten statt der nicht existierenden Namen `WeatherClearOutside` und `WeatherBrightSky`. Bisher war die Auswahl leer, wenn EOS noch keinen Wetteranbieter hatte (z. B. nach EOS Connect), und das Speichern scheiterte mit einem unverständlichen Fehler. Ohne in EOS konfigurierten Anbieter bieten Wetter-, Strompreis- und Lastprognose „Beibehalten“ nur noch an, wenn EOS keine Auswahl meldet; ein trotzdem übermittelter Wert wird mit dem neuen Grund `provider_missing` und einer verständlichen Meldung abgelehnt und protokolliert. Das Feld heißt jetzt „Wetteranbieter in EOS (keine Home-Assistant-Entität)“.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.34.1 - 2026-11-30

### Features

- Keine.

### Bugfixes

- CI: Der Folgelauf nach der automatischen Changelog-Bereinigung eines Arbeitsbranches wiederholt Tests und Home-Assistant-/HACS-Prüfung nicht mehr, wenn der Bot-Commit nachweislich nur veröffentlichte Stichpunkte aus `New Version` entfernt und dieselben Prüfungen für den Elterncommit erfolgreich waren; Security und Release-Metadaten laufen weiter. Neu ist `python tools/release.py clean-draft`, das die Bereinigung vor dem ersten Push lokal erledigt, sodass gar kein Bot-Commit entsteht.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.34.0 - 2026-11-30

### Features

- Feste Phasenzahl ohne Phasenautomatik: Ist die automatische Phasenwahl eines Fahrzeugs aus und kann die Wallbox Phasen umschalten, lässt sich in der Fahrzeugansicht unter „Phasen ohne automatische Wahl“ zwischen „Wallbox-Einstellung beibehalten“ (Standard, bisheriges Verhalten), „Fest 1-phasig“ und „Fest 3-phasig“ wählen. Die Energiezentrale schaltet die Wallbox dann auf die gewählte Phasenzahl, regelt Strom und Leistung dafür und übergibt EOS das passende Ladeprofil. Ein Fahrzeug mit einphasigem Ladegerät (`max_phases` = 1) lädt weiterhin immer einphasig.
- Fahrzeuge und Wallboxen zuordnen: Ein Fahrzeug kann ohne eigene Wallbox in die Fahrzeugliste aufgenommen werden und an jeder Wallbox laden. Beim Einstecken ordnet die Energiezentrale das Fahrzeug zu, dessen optionaler Sensor „Fahrzeug eingesteckt“ innerhalb eines einstellbaren Zeitfensters (Standard 5 Minuten) vor oder nach der Wallbox „eingesteckt“ meldet. Ohne eindeutige Meldung gilt das einzige Fahrzeug, das einzige nicht ausgeschlossene Fahrzeug oder das Fahrzeug der Wallbox; bei mehreren gleichzeitigen Meldungen bleibt die Wallbox ohne Fahrzeug und ohne SoC-Anzeige, bis eine Auswahl getroffen wird. In der Fahrzeugansicht lässt sich das Fahrzeug an der Wallbox bis zum Abstecken von Hand wählen, auch ein Gastfahrzeug. SoC-Sensor, Kapazität und Ladegrenzen kommen vom zugeordneten Fahrzeug; mit mehreren Fahrzeugen erhält EOS die Kapazität des zugeordneten Fahrzeugs. Die Zuordnung übersteht einen Neustart.
- Laden ohne Fahrzeug-SoC: Für ein Gastfahrzeug, ein nicht zugeordnetes Fahrzeug oder ein Fahrzeug ohne SoC-Sensor sind Schnellladen und PV-Überschussladen jetzt ohne Ziel-SoC möglich, bis das Fahrzeug selbst aufhört. Ladeziele und EOS-Ladeplanung ruhen dann, und ein fehlender SoC-Sensor ist keine Warnung mehr. Bisher lud ein Fahrzeug ohne SoC-Sensor gar nicht. Liefert das Wallbox-Plugin einen SoC, gelten alle Lademodi; das generische Wallbox-Plugin kann dafür einen SoC-Sensor der Wallbox lesen. Ein eingetragener, aber fehlender SoC-Sensor sperrt das Laden weiterhin.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.33.3 - 2026-11-29

### Features

- Keine.

### Bugfixes

- Huawei SUN2000 mit LUNA2000: Ein verzögert antwortender SDongle bricht die Steuerung nicht mehr ab (Issue #98). Bisher galt ein Speicherbefehl als fehlgeschlagen, wenn der SDongle den geschriebenen Wert nicht innerhalb von 1 Sekunde zurückmeldete, obwohl der Wert bereits gesetzt war; die Steuerung wurde dann mit „Gerätebefehl fehlgeschlagen“ ausgeschaltet. Das Plugin wartet jetzt bis zu 10 Sekunden auf eine Antwort und liest einen geschriebenen Wert bis zu 15 Sekunden lang zurück. Nach einem Verbindungsabbruch prüft es die Geräteidentität nur noch, wenn die letzte Prüfung mehr als 15 Minuten zurückliegt, und ein Befehl verwendet SoC, Akkustatus und Leistungshöchstwerte aus dem laufenden Zyklus bzw. der letzten 10 Minuten. Das entlastet den SDongle um mehrere Anfragen je Regelzyklus.
- Ein Speicherbefehl, der kurz keine Bestätigung erhält, beendet die Steuerung nicht mehr sofort. Bei Zeitüberschreitung, abgebrochener Verbindung oder verspäteter Rückmeldung des geschriebenen Werts bleibt die Steuerung an, und der nächste Regelzyklus sendet den Befehl erneut; erst nach 30 Sekunden ohne Bestätigung wird die Steuerung wie bisher ausgeschaltet bzw. pausiert. Der Hinweis `plugin_operation_failed` erscheint in diesen Fällen erst nach 30 Sekunden, abgewiesene Befehle weiterhin sofort.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.33.2 - 2026-11-29

### Features

- Keine.

### Bugfixes

- Eine Wallbox, die beim Laden kurz keine Ladeleistung meldet, stoppt die Ladung nicht mehr. Bisher wertete die Energiezentrale eine Antwort mit Status „lädt“, aber ohne gültigen Leistungswert, sofort als ungültige Messung und stoppte die Wallbox; beim go-e Charger trat das gehäuft auf. Jetzt gilt in diesem Fall wie bei einem Kommunikationsfehler bis zu 30 Sekunden die letzte gültige Ablesung weiter, und der Hinweis `plugin_measurements_incomplete` erscheint erst nach 30 Sekunden. Ändern sich dabei Status, Grenzen oder Phasen, oder fehlt die Leistung einer nicht ladenden Wallbox, reagiert die Energiezentrale wie bisher sofort. Bei länger fehlender Leistung beginnt die bestehende Überbrückung des Fahrzeugprofils erst nach diesen 30 Sekunden.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.33.1 - 2026-11-29

### Features

- Keine.

### Bugfixes

- Kurze Kommunikationsprobleme mit Speicher oder Wallbox beeinflussen die Regelung nicht mehr. Bisher stoppte schon eine einzelne Zeitüberschreitung, etwa des go-e Chargers bei schwachem WLAN, eine laufende Ladung, auch eine Schnellladung. Ein einzelner Lesefehler beim Speicher pausierte sogar die ganze Steuerung (`control_resume`). Außerdem verwarf die Energiezentrale bei direkt angebundenen Wallboxen das EOS-Ladeziel, weil das Fahrzeug kurz als abgesteckt galt. Antwortet ein Gerät nicht oder liefert es keinen Messwert, gilt jetzt bis zu 30 Sekunden der letzte gültige Abruf weiter. In dieser Zeit erhält das Gerät keinen neuen Befehl, der zuletzt bestätigte Ladestrom bzw. Speicherbefehl bleibt bestehen, und die Steuerung wird weder übernommen noch ausgeschaltet. Längere Ausfälle wirken wie bisher; während einer Notstrompause wird nichts überbrückt. Lesefehler mit kurzer Ursache (Zeitüberschreitung, abgebrochene Verbindung, vorübergehender HTTP-Status) erscheinen erst nach 30 Sekunden als Hinweis und im Log; andere Lesefehler wie bisher sofort.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.33.0 - 2026-11-28

### Features

- OCPP-1.6J-Wallboxen direkt anbinden (Plugin `ocpp`): Die Energiezentrale betreibt einen eigenen WebSocket-Server mit Pflicht-Anmeldung (HTTP Basic, mindestens 16 Zeichen) und optionaler TLS-Verschlüsselung; eine zusätzliche OCPP-Integration ist nicht nötig. Geregelt wird über ein Standard-Ladeprofil: Laden setzt den Zielstrom, Pausieren 0 A, ein laufender Ladevorgang bleibt dabei geöffnet. Ein wartendes Fahrzeug wird mit bestätigtem Fernstart gestartet, von der Wallbox selbst gestartete Ladevorgänge (RFID, freies Laden) werden angenommen und geregelt. Das Plugin liest nach jeder Verbindung die Fähigkeiten der Wallbox (Profilebene, Ampere oder Watt, Remote Trigger), richtet fehlende Leistungsmesswerte auf Wunsch selbst ein und fordert ausbleibende Messwerte an. Das Alter von Messwerten bemisst es an der eigenen Empfangszeit, Ladeprofile beginnen eine Minute früher; eine falsch gehende Uhr der Wallbox verhindert die Regelung damit nicht. Ohne Erneuerung fällt der Strom nach 180 Sekunden auf 0 A. Nach Abstecken oder Neustart der Wallbox wird ein gemerkter Ladevorgang verworfen. Der Hinweis „Fahrzeug lädt trotz Freigabe nicht“ nennt die Ursache aus dem OCPP-Status. Neue Laufzeitabhängigkeit `ocpp` (ab 2.1.0, unter 3). Nur mit einem Simulator getestet, noch nicht an realer Hardware.
- Huawei SUN2000 mit LUNA2000 direkt über den SDongle per Modbus TCP anbinden (Plugin `huawei_modbus`, als Speicher oder als reiner PV-Wechselrichter): SoC, Lade-/Entladeleistung, PV-Leistung aus den Strings, AC-Leistung sowie Netz- und Hausleistung aus dem Huawei-Netzzähler ohne zusätzliche HA-Integration. Die optionale Akkusteuerung setzt im Arbeitsmodus „Maximaler Eigenverbrauch“ die maximale Lade- und Entladeleistung und nutzt für Netzladung und, nur nach ausdrücklicher Freigabe, Netzeinspeisung eine erzwungene Ladung bzw. Entladung von 5 Minuten, die jeder Befehl erneuert. Jeder Schreibbefehl wird zurückgelesen; die Rückgabe beendet eine eigene erzwungene Ladung und setzt die Leistungsgrenzen auf die Höchstwerte des Akkus zurück. Bisher nur mit einem Geräteemulator getestet.

### Bugfixes

- Fronius über Modbus: Die Notstromerkennung über die Solar API verwarf gültige Antworten mit `plugin_read_failed` (`backup_status`, „Solar API backup timestamp is invalid“), wenn der Abruf erst einige Sekunden nach Beginn des Regelzyklus lief, etwa nach langsamen EOS-Anfragen oder bei mehreren Fahrzeugen. Der Netzstatus galt dann bis zum nächsten Abruf als unbekannt, und die Regelung pausierte die Wallbox; laufende Ladungen, auch Schnellladungen, wurden dadurch wiederholt unterbrochen. Der Zeitstempel des Wechselrichters wird jetzt gegen den tatsächlichen Abschluss des Abrufs geprüft. Unplausible, veraltete oder vorauseilende Zeitstempel bleiben weiterhin „unbekannt“.
- Fahrzeugplanung: Lieferte die Wallbox (z. B. NRGkick) bei angeschlossenem Fahrzeug einmal keine Ladeleistung, galt das Fahrzeug als nicht ladebereit. Die Energiezentrale löschte daraufhin das Ladeziel in EOS, verwarf die laufende Planentscheidung und nahm die geplante Ladung erst mit einem vollständig neuen EOS-Plan wieder auf. Bestätigte Ladegrenzen, EOS-Ladeziel und Plan bleiben jetzt bis zu 120 Sekunden gültig, solange nur der Leistungswert fehlt; danach läuft die Ladung mit dem bestehenden Plan weiter. Ohne Leistungswert wird weiterhin kein Ladebefehl gesendet, und geänderte Ladegrenzen, Abstecken oder längere Ausfälle wirken wie bisher.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.32.2 - 2026-11-28

### Features

- Keine.

### Bugfixes

- GitHub Action `github/codeql-action/upload-sarif` von Commit `1bd86f2fdb4b86187fa4059f16f31a3202acc9ea` auf Commit `915412ff23e8b7659517e607487dbeae018f2934` aktualisiert (CI); automatisch erfasst.
- Abhängigkeit `@vitejs/plugin-vue` von 6.0.10 auf 6.0.11 aktualisiert (`frontend/package.json`); automatisch erfasst.
- Abhängigkeit `jsdom` von 31.0.0 auf 31.0.1 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.32.1 - 2026-11-28

### Features

- Keine.

### Bugfixes

- Abhängigkeit `homeassistant` von 2026.11.2 auf 2026.11.3 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.32.0 - 2026-11-27

### Features

- Neuer Hinweis „Fahrzeug lädt trotz Freigabe nicht“: Gibt die Wallbox seit drei Minuten bestätigt frei, will die Energiezentrale laden und nimmt das angeschlossene Fahrzeug höchstens 30 W auf, erscheint eine Warnung mit eigener Kennung (`vehicle_idle`) im Panel, im Log und in den Diagnosedaten. Wallbox-Plugins können die Ursache über die neue optionale Methode `idle_reason()` angeben; der go-e nennt seine eigene Begründung, etwa Zugangskontrolle, Lastmanagement, Mindestpause, „Fahrzeug meldet fertig“ oder „Fahrzeug fordert keinen Strom an“. Die Regelung bleibt unverändert.
- Fahrzeugplanung: Plant EOS nach geänderten Fahrzeugvorgaben neu, läuft eine bereits laufende planbasierte Ladung bis zu 15 Minuten mit der letzten Planentscheidung weiter, statt bis zum neuen Plan zu pausieren. Fahrzeuge, die nach einer Ladepause nicht weiterladen, bleiben so in Betrieb. Eine pausierte Wallbox startet dadurch nicht, das Ende einer Schnellladung wird nie überbrückt.
- go-e Charger (lokale HTTP-API v2): `simulate_unplugging` erkennt neben „fertig“ (`car=4`) auch ein freigegebenes Fahrzeug, das ohne Stromanforderung wartet (`car=3`), versucht je Fahrzeugsitzung bis zu zwei Neustarts und erlaubt nach einer bestätigten Phasenumschaltung einen weiteren. Eine Freigabe gilt außer beim simulierten Ausstecken auch während Phasenumschaltung, Mindestpause und Wiederzuschaltverzögerung des go-e als bestätigt.

### Bugfixes

- go-e Charger (lokale HTTP-API v2): Mit eingeschalteter go-e-Einstellung „Ausstecken immer simulieren“ (`sua`) scheiterte fast jede neue Ladefreigabe. Während der go-e das Ausstecken simuliert, meldet er die Freigabe als noch nicht erlaubt (`modelStatus` 22) und antwortet mitunter langsam; die Energiezentrale wartete nur 4 Sekunden, meldete einen Wallbox-Fehler und pausierte die Wallbox wieder. Eine Freigabe gilt in diesem Zustand jetzt als bestätigt, die Bestätigung wartet bis zu 10 Sekunden und wiederholt langsame Statusabfragen. Stopps werden weiterhin nur mit zurückgelesener Sperre bestätigt.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.31.0 - 2026-11-26

### Features

- Kostenbilanz: Mit Wirkungsgrad-Quelle EOS gelten jetzt leistungsabhängige Wirkungsgrade aus den EOS-Profilen. Die Energiezentrale liest die Kurven des Batterieprofils (über der C-Rate) und des dem Speicher zugeordneten Wechselrichters (über der Auslastung) und verrechnet jede Lade- und Entladeleistung mit Wechselrichter- × Akkuwirkungsgrad bei der gemessenen Wechselstromleistung, ausgewertet wie in EOS. Kleine Leistungen verlieren damit mehr Energie als mittlere. Ohne Profil oder Profil-API bleiben die bisherigen festen EOS-Werte, ohne zugeordneten Wechselrichter gilt die Akkukurve allein; der Grund steht in den Kosteneinstellungen und einmalig im Log. Die Einstellungen zeigen den verwendeten Bereich, z. B. 83,9–94,1 % beim Laden. Bereits gebuchte Akkuinhalte bleiben unverändert.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.30.1 - 2026-11-26

### Features

- Keine.

### Bugfixes

- EOS-Assistent, Schritt „Tarif & Verbrauch“: Nutzt EOS bereits einen festen Tarif (`ElecPriceFixed`) mit lesbaren Preiszonen und ohne zusätzliche Aufschläge, ist er beim Laden vorausgewählt und zeigt seine Zonen. Bisher stand der Anbieter auf „Beibehalten“, und die Preiszonen blieben verborgen, bis `ElecPriceFixed` ausdrücklich gewählt wurde. Unverändert übernommen erscheint der Tarif nicht als Änderung in der Vorschau. Feste Tarife mit Aufschlägen oder nicht als Zonen lesbaren Zeitfenstern bleiben auf „Beibehalten“.
- EOS-Assistent: Ganztägige Aufschläge, Umsatzsteuer und feste Einspeisevergütung werden nach dem Speichern wieder mit ihren Werten angezeigt. EOS liefert Startzeiten als `00:00:00.000000`; der Assistent erkannte diese Schreibweise nicht und zeigte stattdessen Vorgabewerte (0 ct, 19 %, 8,2 ct).
- Kosten → Stromtarif: Die Auswahl „Dynamisch (Preissensor)“ heißt jetzt „Zeitabhängig (Sensor, Plugin oder EOS)“, der Hinweis nennt die Preisquelle: Sensor „Bezugspreis“, sonst Plugin, sonst EOS, ohne Sensor also auch ein Tarif mit Preiszonen aus dem EOS-Assistenten. Das Verhalten ist unverändert; README angepasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.30.0 - 2026-11-26

### Features

- EOS-Assistent, Schritt „Tarif & Verbrauch“: Ein fester Netzpreis kann jetzt aus bis zu 12 täglichen Preiszonen bestehen, z. B. für Tarife mit günstigem Nachtstrom wie Octopus Go. Jede Zone gilt ab ihrer Uhrzeit bis zur nächsten, die letzte über Mitternacht. Der Assistent schreibt die Zonen als EOS-Zeitfenster (`ElecPriceFixed`), ohne dass ein Fenster über Mitternacht läuft, und zeigt sie in der Vorschau mit Uhrzeiten. Beim Laden erkennt er vorhandene Zeitfenster wieder als Zonen; bisher erkannte er einen Tarif mit mehreren Fenstern nicht und ersetzte ihn, wenn `ElecPriceFixed` gewählt war, beim Speichern durch einen einzigen Tagespreis. Feste Tarife mit einer Zone verhalten sich wie bisher. Ohne eigenen Preissensor übernimmt die Kostenbilanz den jeweils gültigen Zonenpreis aus den EOS-Preisprognosen.
- go-e Charger (lokale HTTP-API v2): Neue Plugin-Option `simulate_unplugging` (Vorgabe aus) für Fahrzeuge, die ihren Ladevorgang bei einer Ladepause beenden und danach trotz Freigabe nicht weiterladen. Meldet der go-e bei bestätigter Freigabe 60 Sekunden lang „fertig“ (`car=4`) ohne Leistung, schaltet die Energiezentrale einmal die go-e-Einstellung „Ausstecken immer simulieren“ (`sua`) ein und startet den Ladevorgang mit bestätigter Pause und Freigabe neu. Höchstens ein Versuch je Fahrzeugsitzung; jeder Versuch steht als INFO-Eintrag `go-e simulated unplugging` im Log. Dafür ruft die Regelung bei unverändert weiterlaufender Ladefreigabe die neue optionale Wallbox-Plugin-Methode `_hold(self, amps, state)` auf; vorhandene Plugins senden dabei weiterhin nichts.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.29.0 - 2026-11-26

### Features

- go-e Charger (lokale HTTP-API v2): Die Energiezentrale liest bei jeder Abfrage auch die eigene Ladeentscheidung der Wallbox mit (Fahrzeugzustand, erzwungener Zustand, Freigabe, Begründung `modelStatus`, Zugangskontrolle, Logikmodus, Fehlercode, Firmware). Jede Änderung steht als INFO-Eintrag `go-e charger status` im Log, der letzte Stand in den Diagnosedaten unter `wallbox_status`. Damit lässt sich ohne manuelle API-Abfrage klären, warum ein freigegebenes Fahrzeug nicht lädt. Ladeleistung, Ladestrom und Adressen werden nicht protokolliert.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.28.0 - 2026-11-26

### Features

- EOS-Verbindung: Neue Option „Wartezeit auf EOS-Antworten“ (`eos_timeout_s`, 3–60 Sekunden, Standard 10 statt bisher fest 5 Sekunden). EOS antwortet während der Optimierung auf ausgelasteten Home-Assistant-Hosts oft verzögert. InfluxDB und Fronius Solar API behalten 5 Sekunden.
- Hinweise: Kurze Kommunikationsfehler mit EOS (Zeitüberschreitung, abgewiesene oder abgebrochene Verbindung, vorübergehende HTTP-Fehler wie 503) erscheinen erst als Hinweis und Log-Warnung, wenn sie zwei Minuten anhalten. Das gilt für Plan, Preise, Messwertübertragung, Ladeziel, Speicher- und Fahrzeuggrenzen sowie EOS-Werte der Kostenrechnung. Die Regelung reagiert weiterhin sofort; andere Fehler wie HTTP 404 erscheinen ohne Verzögerung.

### Bugfixes

- Dokumentation: Die Screenshots von Übersicht (Desktop und mobil), Hausspeicher, E-Auto, PV & Wetter, Hausverbrauch und Gesamtbilanz durch aktuelle Aufnahmen einer echten Anlage ersetzen. Einstellungen und EOS-Assistent zeigen weiterhin Beispieldaten. README und Screenshot-Beschreibung nennen die Herkunft je Bild; Bildbeschreibungen von E-Auto- und Handyansicht an den tatsächlichen Inhalt angepasst.
- Abhängigkeit `vite` von 8.3.7 auf 8.3.8 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.27.2 - 2026-11-24

### Features

- Keine.

### Bugfixes

- Dependabot schlägt `PyYAML` nicht mehr einzeln vor. Home Assistant 2026.11.2 (wie auch 2026.11.3) pinnt `PyYAML==6.0.3`; ein eigenständiges Update der Entwicklungsabhängigkeit auf 6.0.4 war deshalb neben `homeassistant` nicht installierbar, und die Pflichtprüfungen `tests` und `security` schlugen fehl. `PyYAML` bleibt auf 6.0.3 und wird künftig im selben PR wie ein `homeassistant`-Update an dessen Pin angepasst; Vorgehen in `CI.md` beschrieben.
- GitHub Action `github/codeql-action/upload-sarif` von Commit `33d7b85da1a04171e211befe2c739303b9a4c066` auf Commit `1bd86f2fdb4b86187fa4059f16f31a3202acc9ea` aktualisiert (CI); automatisch erfasst.
- Abhängigkeit `vite` von 8.3.6 auf 8.3.7 aktualisiert (`frontend/package.json`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.27.1 - 2026-11-23

### Features

- Keine.

### Bugfixes

- Modbus-TCP: Eine Leseanfrage, deren Antwort nicht rechtzeitig kommt, einmal über eine neue Verbindung wiederholen, bevor der Timeout als Fehler gilt. Einzelne verpasste Antworten eines ausgelasteten Geräts, etwa eines von mehreren Programmen abgefragten Victron GX, führen so nicht mehr zu Quellenwarnungen, einer Steuerpause und einer fehlgeschlagenen Gerätefreigabe. Schreibbefehle werden nach einem Timeout nicht wiederholt; die Rückbestätigung geschriebener Werte profitiert jedoch mit. Nach der neuen Verbindung prüft das Victron-Plugin die GX-Kennung erneut. Bleibt das Gerät länger stumm, pausiert die Steuerung wie bisher und übernimmt danach automatisch wieder (Issue #33). Gilt für alle Modbus-Plugins (Victron, Fronius, Deye).

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.27.0 - 2026-11-23

### Features

- Unter Einstellungen einen EOS-Einrichtungsassistenten für Erstinbetriebnahme und Hardwareänderungen anbieten: vorhandene Konfiguration lesen, Standort optional einmalig per Smartphone-Geolocation oder aus Home Assistant übernehmen, PV-Flächen, Geräteprofile, Tarife, Verbrauch und GENETIC-Planung prüfen und nach Vorschau ausdrücklich in EOS übernehmen und dauerhaft speichern. Gerätezuordnungen und bekannte Hardwaregrenzen aus der Integration übernehmen; andere EOS-Geräte, Profilanpassungen und Zugangsdaten erhalten. Unterstützte Schreibfelder am EOS-Schema prüfen, wirksame Gerätegrenzen und Speicherung zurücklesen und veraltete Vorschauen ablehnen. Die Einrichtung benötigt freigegebene Geräte, aktiviert keine Steuerung und sperrt alte EOS-Pläne auch nach einem Neustart. GPS bleibt optional und benötigt einen sicheren Browserkontext; Deutsch, Englisch, Anleitung und Verhaltenstests ergänzen.

### Bugfixes

- Die Release-Freigabe auf das geschützte GitHub-Environment `release` umstellen. Nach erfolgreichen Pflichtprüfungen wartet der Publish-Job vor Release-Build und Veröffentlichung auf **Review deployments → Approve and deploy** durch einen im Environment eingetragenen Required reviewer. Issue-Erstellung, Kommentarabfrage, Warte-Runner und `issues: write` entfernen; Beta-/Stable-Kanäle, Quellcommitbindung und Sperren für PRs, Forks, manuelle und Bot-Folgeprüfungen erhalten. Eine native Ablehnung lässt den Job fehlschlagen; ein erfolgreiches Nein per Issue entfällt. Einrichtung der Freigeber und Schutzregeln sowie Workflow-Regressionstests aktualisieren.
- Den aktuellen Netzbezugspreis automatisch aus Akkudoktor EOS lesen, wenn weder ein Strompreis-Sensor noch ein Plugin mit Preiswert zugeordnet ist. Die EOS-Preisprognose einschließlich der in EOS konfigurierten Aufschläge verwenden, €/Wh einmalig in ct/kWh umrechnen und jede Minute unabhängig vom Optimierungsplan abrufen. Dieselbe Quelle für Anzeige, Steuerung, Mehrfahrzeugbetrieb, Messhistorie und neue Kostenbuchungen nutzen. Nur tatsächlich abgedeckte Preisintervalle und weniger als zwei Minuten alte Abrufe akzeptieren; Lücken, fehlende Preise und abgelaufene Intervalle weder interpolieren noch als kostenlosen Strom behandeln. Sensor-/Plugin-Vorrang erhalten und EOS-Ausfälle als Verfügbarkeitsproblem statt als fehlende Sensorkonfiguration melden; Quellendiagnose, Hinweise und Einrichtungstexte auf Deutsch und Englisch ergänzen.
- Die hassfest-Action für die Home-Assistant-Metadatenprüfung von `home-assistant/actions/hassfest@86d4564712fa02543c808e3a693dd04f9d3f8361` auf `07f46fd2e19967768b5fd3000f91f857452b767c` (2026.11.0) aktualisieren. Action-Eingaben, Composite-Schritte, Docker-Aufruf und Problem-Matcher sind zwischen diesen Pins unverändert; das Update enthält Änderungen an den Workflows und Versionshilfen des Upstream-Repositories. Die CI-Releaseplanung erkennt nun auch SHA-gepinnte Actions ohne Versionskommentar und erzeugt für reine Commit-Updates automatisch neutrale Bugfix-Notizen mit alter und neuer SHA. `.yml` und `.yaml`, unveränderte Versionskommentare bei geändertem Commit, Versionskommentar-Übergänge und Mehrfachverwendungen berücksichtigen; reine Kommentaränderungen und bewegliche Referenzen nicht als Updates werten. Die Pflicht zu eigenen Einträgen für erkennbare Major-Updates und die Quellcommit-/Release-Schutzprüfungen erhalten; Regressionstests und Anleitung ergänzen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.26.0 - 2026-11-22

### Features

- Die Grundgebühr für den Netzbezug als Liste mit „gültig ab“ sowie Monats- oder Tagesbetrag pflegen. Auch Eingaben mit mehr als fünf Nachkommastellen akzeptieren; nur die Tarifanzeige auf sechs Nachkommastellen runden, die Berechnung ohne diese Anzeigerundung ausführen. Rückwirkende und zukünftige Tarifwechsel je lokalem Kalendertag berechnen und in Gesamtbilanz und Netz & Einspeisung nach Tarifabschnitten aufschlüsseln. Bestehende Monatswerte ab Aufzeichnungsbeginn übernehmen; ohne gültigen Eintrag fällt keine Grundgebühr an.
- Je Tarifeintrag zwischen dynamischem Preissensor und festem Brutto-Arbeitspreis in ct/kWh wählen. Festpreise für Netzbezug sowie verbleibende und bereits entladene Netzanteile des Speichers rückwirkend nach dem Ladetag und einschließlich Ladeverlusten verwenden; PV-Anteile und Energiemengen erhalten. Neue Speicherbuchungen halten Ladeanteile je Tag fest. Ältere Anteile aus Stundenbuchungen rekonstruieren und deren Neubewertung als Schätzung markieren; ohne rekonstruierbaren Ladetag keinen später beginnenden Tarif unterstellen. Berichte ändern die Messhistorie nicht; die Neubewertung des aktuellen Bestands wird mit den Einstellungen gespeichert. Die Tarifkonfiguration der EOS-Planung bleibt separat in EOS.
- Das Panel ist vollständig auf Vue.js 3 (TypeScript, Vite) umgestellt; die Quellen liegen unter `frontend/`. Alle Seiten – Übersicht mit Kennzahlen, Energiefluss, EOS-Plan und Tagesbilanz, PV & Wetter, alle Geräte- und Auto-Seiten, die Auswertungen (PV, Haus, Fahrzeuge, Wärmepumpe, Netz und Gesamtverbrauch je Tag, Monat und Jahr mit Leistungs-, Energie- und Kostendiagramm, Preisen, Herkunft und Fakten), „Hinweise“ und die Einstellungen (Speicher, Auto, Feiertage, Kosten, Steuerfreigaben, Verbindungen und Messquellen-Diagnose) – sowie Titelleiste, Navigation und Statusband sind Vue-Komponenten mit unverändertem Aussehen und Verhalten. Die Skripte `app.js`, `accounting.js`, `bootstrap.js`, `status.js` und `chart-data.js` entfallen; `index.html` enthält nur noch den Einhängepunkt und die Startmeldung, und das neue `loader.js` lädt Stylesheet und Bundle mit der Build-Version, sodass ein zwischengespeicherter alter Loader keine Dateien verschiedener Versionen mischt. `panel.js` bleibt die einzige Stelle mit der Home-Assistant-Anmeldung; Anfragen nimmt die App weiterhin nur vom Panel desselben Ursprungs an. Die Tagesbilanz der Übersicht kommt mit dem Snapshot; die zusätzliche minütliche Abfrage der Tagesauswertung entfällt. Zeitraum und Einheit der Auswertungen merkt sich der Browser wie bisher. Das Sonnensymbol im Energiefluss verwendet dieselbe Zeichnung wie PV & Wetter. Ein angetippter Abschnitt der EOS-Moduszeitleiste bleibt bei der Aktualisierung alle 5 Sekunden ausgewählt. Die Ladeziele übernehmen ohne ungespeicherte Änderungen auch Änderungen aus dem Backend, etwa aus den Einstellungen, statt bis zum Seitenwechsel den beim Öffnen geladenen Stand zu zeigen; Ladegrenzen folgen dem Backend, solange sie nicht bearbeitet werden. Ein geändertes, noch nicht gespeichertes Ladeziel zeigt „Noch nicht gespeichert“ statt des bisherigen nächsten Termins. Das gebaute Bundle `energy/web/vue/eos-vue.js` steckt in jedem HACS-Release und Release-Tag; wer die Integration direkt aus einem Quellbranch kopiert, baut es vorher mit `npm ci` und `npm run build` in `frontend/` (Node.js 24). Fehlt das Bundle, protokolliert Home Assistant einmalig eine Warnung, und das Panel nennt die fehlende Datei mit „Erneut versuchen“. Die CI prüft Typen, Komponententests (Vitest), Build und `npm audit`; Dependabot aktualisiert die npm-Abhängigkeiten, deren Patch- und Minor-Updates automatisch in die Release-Notes eingehen.

### Bugfixes

- Den TypeScript-Wechsel von 5.9.3 auf den nativen Compiler 7.0.2 für das Vue-Frontend kompatibel ausführen: TypeScript 7.0.2 als exakt gepinnten npm-Alias `@typescript/native` bereitstellen und die von `vue-tsc` 3.3.14 benötigte JavaScript-Compiler-API über `typescript` als Alias auf Microsofts `@typescript/typescript6` 6.0.2 erhalten (Compiler 6.0.3 im Lockfile). Typprüfung und Build prüfen TypeScript-Dateien sowie Vue-Skripte und Templates weiterhin mit TypeScript 6; der bisherige Abbruch wegen des fehlenden Exports `typescript/lib/tsc` entfällt. Beide Compiler bleiben reine Entwicklungsabhängigkeiten. Die Releaseplanung erkennt auch exakt gepinnte npm-Aliase, ergänzt Patch-/Minor-Updates automatisch und verlangt für Major-Updates weiterhin einen eigenen Changelog-Eintrag.
- Die Dokumentation mit acht aktuellen Browseraufnahmen auf synthetischer Datengrundlage aktualisieren, einschließlich Gesamtbilanz, zeitabhängiger Monats-/Tagesgebühr, festem Arbeitspreis und mobiler Ansicht. Den Hilfetext zur Kostenkonfiguration auf Deutsch und Englisch präzisieren: Netztarif und Grundgebühr gelten ab dem jeweiligen Eintragsdatum auch rückwirkend; die bisherige pauschale Beschränkung auf künftige Intervalle entfällt.
- In „Preise & Kosten“ bei Haus, Wärmepumpe, Fahrzeugen und Gesamtbilanz im Preisfeld und über der Aufschlüsselung den energiegewichteten Durchschnittspreis aus PV, Speicher und Netz statt des Netzbezugspreises anzeigen. Tag, Monat und Jahr verwenden den bereits im Backend berechneten Mittelwert der bewerteten Energiemenge einschließlich Schätzungskennzeichnung; Grundpreis und Einspeisevergütung bleiben separate Bilanzposten. Die einzelnen Quellenpreise und die Netzbezugsauswertung bleiben erhalten.
- Push-/Merge-Läufe nach den erfolgreichen Pflichtprüfungen vor dem Release auf eine Ja/Nein-Antwort im automatisch angelegten GitHub-Issue warten lassen. Nur die erste eindeutige Antwort `ja`/`yes` von `szech77` gibt den konkreten Quellcommit, Lauf und Versuch frei; `nein`/`no`, Schließen ohne Antwort oder 60 Minuten ohne Entscheidung überspringen das Release mit erfolgreichem Lauf. Technische Fehler bleiben Fehler, und die Anfrage wird auch nach Fehlern oder Abbruch durch einen Aufräumschritt geschlossen. Arbeitsbranches veröffentlichen nach Freigabe eine Beta, `main` ein stabiles Release; PRs, manuelle Prüfläufe und Bot-Folgeprüfungen fragen keine Freigabe an. Die bisherige Environment-Freigabe entfällt, sodass ein Nein keinen fehlgeschlagenen Deployment-Job mehr erzeugt.
- Unbekannte Quellenanteile in der Auswertung nachträglich zwischen den bekannten PV-, Akku- und Netzanteilen davor und danach zeitlich interpolieren, wenn die Stützpunkte höchstens sechs Stunden auseinanderliegen. Im kW-Verlauf einzelne Messpunkte vor der Zusammenfassung ergänzen und die Quellenleistungen im Tooltip mit „≈“ markieren; in der dauerhaften lokalen Bilanz nur unbekannte Verbraucherenergie anhand benachbarter Stunden desselben Verbrauchers ergänzen, einschließlich geschätzter Kosten und Akkuherkunft. Bekannte Anteile und Verbrauch erhalten; ohne beidseitige Grundlage bleibt die Herkunft unbekannt. Angrenzende Tage als Stützpunkte einbeziehen und Stunden vor der Tages-, Monats- und Jahresaggregation bearbeiten. Gespeicherte Aggregate, Akku-Kostenbestand und Steuerungsmesswerte bleiben erhalten; Speicherladung, Einspeisung und Influx-Rekonstruktion werden nicht umverteilt.
- Die Auto-Seite ist über das Menü und den Energiefluss dieselbe. Bisher öffnete „Auto“ im Menü bei einer Fahrzeugliste eine Mischung aus Fahrzeugübersicht und den Lade-Einstellungen eines über eine Auswahlliste gewählten Fahrzeugs, der Energiefluss dagegen die Seite des Fahrzeugs. Mit einem Fahrzeug öffnet „Auto“ jetzt direkt dessen Seite. Mit mehreren Fahrzeugen wählt eine Leiste oben zwischen „Alle Fahrzeuge“ und jedem einzelnen Fahrzeug: „Alle Fahrzeuge“ zeigt je Fahrzeug Leistung, Ladestand, Modus, Ladeziel und Abfahrt sowie die gesamte Ladeleistung und die SoC-Verläufe; Ladeziel, Ladeplan, Lade-Einstellungen und Ladeziele stehen nur auf der Seite des jeweiligen Fahrzeugs. Die Auswahlliste im Bereich „Laden“ entfällt. Fahrzeugkennungen mit Sonderzeichen öffnen über Fahrzeugkarten und Energiefluss dieselbe Seite.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.25.2 - 2026-11-22

### Features

- Keine.

### Bugfixes

- Die Modbus-Plugins (Victron GX direkt, Fronius GEN24 direkt, Deye) halten jetzt eine TCP-Verbindung je Gerät offen, statt für jede Registerabfrage eine neue aufzubauen; eine vom Gerät geschlossene ruhende Verbindung wird einmal neu aufgebaut. Das Victron-Plugin braucht außerdem nur noch drei Abfragen pro Lesezyklus statt sieben bis neun: Verbrauch, Netz und aktiver AC-Eingang kommen in einem Block, Kennung und Firmware werden nur bei Verbindungsaufbau, nach Fehlern und alle fünf Minuten geprüft, ESS-Modus und Dynamic ESS vor der Steuerung nach Fehlern oder Neuverbinden und sonst einmal pro Minute. Der Netzbetrieb wird weiterhin bei jedem Regelbefehl frisch geprüft. Das entlastet den Modbus-Dienst des GX, den oft weitere Programme mitbenutzen und der bei vielen kurzen Verbindungen ins Stocken kommen kann (Issue #33).

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.25.1 - 2026-11-21

### Features

- Keine.

### Bugfixes

- Meldet ein Victron GX per Modbus, dass er das Gerät hinter der Unit-ID nicht erreicht (Ausnahme 10 „Gateway Path Unavailable“ oder 11 „Gateway Target Device Failed to Respond“), pausiert die Steuerung jetzt wie bei einem Verbindungsausfall und übernimmt automatisch wieder (bis zu 30 Minuten). Bisher galt das als Ablehnung durch das Gerät und schaltete die Steuerung dauerhaft aus, etwa als ein hängender Cerbo kurz nicht antwortete (Issue #33). Andere Modbus-Ablehnungen schalten die Steuerung weiterhin sofort aus.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.25.0 - 2026-11-21

### Features

- Neue Option **Ladephasen des Fahrzeugs** (`max_phases`, 1 oder 3, Standard 3) für Fahrzeuge mit einphasigem Ladegerät, in den Grenzen und je Fahrzeug in der Fahrzeugliste. Bei `1` regelt die Energiezentrale eine Wallbox mit Phasenumschaltung fest einphasig, auch bei eingeschalteter Phasenautomatik und großem PV-Überschuss; bei einer Wallbox ohne Umschaltung rechnet sie Leistung und Strom für die eine Phase, die das Auto nutzt. Das Ladeprofil für EOS und die Anzeige der möglichen Ladeleistung enthalten nur einphasige Leistungen. Bisher meldete die Energiezentrale einem einphasigen Auto an einer dreiphasigen Wallbox bis zu dreifache Ladeleistung an EOS, sodass EOS zu kurze Ladezeiten plante, und PV-Überschuss wurde für drei Phasen berechnet (Issue #33).

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.5 - 2026-11-21

### Features

- Keine.

### Bugfixes

- Ein einzelner fehlgeschlagener Abruf des Victron GX (oder eines anderen Speichers, der den Netzstatus meldet) pausiert die Steuerung nicht mehr sofort als möglichen Notstrom. Bisher gab die Energiezentrale dann den Speicher frei und stoppte die Wallbox, sodass ein Auto mitten im Laden stehen blieb (Issue #33). Jetzt gilt der zuletzt bestätigte Netzbetrieb bis zu 60 Sekunden weiter; meldet das Gerät Notstrom oder einen anderen ausdrücklichen Status, oder ist es länger nicht lesbar, pausiert die Steuerung wie bisher. Eine laufende Pause endet weiterhin nur mit einer frischen Meldung des Netzbetriebs.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.4 - 2026-11-21

### Features

- Keine.

### Bugfixes

- Ein kurzer Verbindungsausfall zu Speicher oder Wallbox schaltet die Steuerung nicht mehr dauerhaft aus. Bisher deaktivierte eine Zeitüberschreitung beim Cerbo die Steuerung bis zum manuellen Einschalten, und der Speicher lief über Nacht ohne EOS-Vorgaben (Issue #33). Jetzt gibt die Energiezentrale die Geräte so weit wie möglich frei, zeigt den Hinweis „Gerät nicht erreichbar“ (`control_resume`) und übernimmt die zuvor gesteuerten Bereiche jede Minute wieder, erst mit gültigen Messwerten und EOS-Plan. Nach 30 Minuten ohne Verbindung bleibt die Steuerung wie bisher aus. Ablehnungen oder falsche Bestätigungen eines Geräts sowie ein manuelles Ausschalten beenden die Steuerung weiterhin sofort.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.3 - 2026-11-21

### Features

- Keine.

### Bugfixes

- Abhängigkeit `holidays` von 0.108 auf 0.109 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.2 - 2026-11-20

### Features

- Keine.

### Bugfixes

- Mit einer Fahrzeugliste überträgt die Energiezentrale jetzt auch den Ladestand sowie die Lade- und Entladeleistung des gemeinsamen Speichers an den Messwertspeicher von EOS; bisher gingen nur die Fahrzeugwerte dorthin (Issue #33). Ohne Speicher-SoC rechnete EOS mit einem leeren Speicher und gab ihn nicht zur Entladung frei, sodass etwa ein Victron GX nachts dauerhaft mit Entladegrenze 0 (ESS #7) lief. Der Speicher wird einmal für die ganze Flotte gesendet.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.1 - 2026-11-20

### Features

- Keine.

### Bugfixes

- Victron GX direkt (Modbus TCP): Die Speichersteuerung brach ab, weil Venus OS einen geschriebenen Netzsollwert bzw. eine Entladegrenze quittiert, beim sofortigen Zurücklesen aber noch den alten Wert meldet (Issue #33). Das Plugin liest jetzt bis zu einer Sekunde lang alle 100 ms zurück und akzeptiert weiterhin nur den angeforderten Wert. Schlägt die Bestätigung fehl, nennen Hinweis, Log und Diagnosedaten die Ursache als feste Kennung (`reason`: z. B. `readback_mismatch` oder `not_acknowledged`); das gilt für alle Modbus-Plugins.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.24.0 - 2026-11-20

### Features

- Die Energiezentrale überträgt ihre gemessenen Werte automatisch an den Messwertspeicher von EOS: Ladestand (als Faktor 0–1) sowie Lade- und Entladeleistung des Speichers, Ladestand und Ladeleistung jedes Fahrzeugs. EOS nimmt den Start-Ladestand für die Optimierung aus diesen Messwerten und rechnete ohne eigenen Messeingang mit 0 % – etwa mit einer vollen Netzladung für ein fast volles Auto (Issue #33). Gesendet wird mindestens einmal pro Minute und bei einer SoC-Änderung ab einem Prozentpunkt sofort, nur für Schlüssel, die EOS anbietet, und nie ein Ersatzwert für einen fehlenden Messwert. Fehler erscheinen als Hinweis `eos_measurements`; die Diagnosedaten zeigen gesendete und in EOS fehlende Schlüssel. EOS-Versionen ohne Mess-API bleiben unverändert.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.23.0 - 2026-11-20

### Features

- Panel-Redesign, Teil 1: Ein Statusband auf jeder Seite zeigt den Steuerzustand mit Ursache, Folge und der passenden Aktion. „Steuerung übernehmen“ und „Steuerung zurückgeben“ werden direkt im Band bestätigt, statt über einen Browser-Dialog bzw. ohne Rückfrage; der Schalter liegt nicht mehr unten in den Einstellungen. Die bisher zu einem Absatz verketteten Meldungen erscheinen als eine Karte pro Hinweis, nach Schwere sortiert, mit Backend-Kennung, Zeitpunkt seit Auftreten und Link zur betroffenen Geräteseite; die neue Seite „Hinweise“ zeigt zusätzlich die in den letzten 24 Stunden behobenen Hinweise. Kurze Meldungen wie „Ladeziel“ oder „Gerätefreigabe“ sind ganze Sätze mit Folge und nächstem Schritt. Die Navigation enthält „Auto“ und „Hinweise“ mit Zähler und liegt auf dem Smartphone unten. Die Vorlage liegt unter `docs/redesign/`.
- Panel-Redesign, Teil 2: Im Energiefluss stehen Name und Wert zentriert unter dem Symbol; die Knoten sitzen näher an der Mitte. Geräte mit offenem Hinweis tragen ein Warnzeichen; die Zuordnung von Hinweis zu Gerät bzw. Fahrzeug liefert das Backend (`node_problems`). Haus und Wärmepumpe öffnen ihre Verbrauchsauswertung, das EOS-Symbol die Gesamtbilanz; der Leistungsverlauf bleibt über einen Link erreichbar. Unter dem Energiefluss zeigt die Übersicht in voller Breite den EOS-Speicherplan der letzten 3 und nächsten 12 Stunden als bedienbaren Zeitstrahl sowie die einklappbare Liste „Was als Nächstes passiert“ (`plan_events`, mit Anzahl der Einträge; auf- oder zugeklappt merkt sich der Browser): Moduswechsel von Speicher und Fahrzeugen in Alltagssprache (Wechsel unter 30 Minuten werden ausgelassen; bei Speicherwechseln steht die Wirkung laut EOS-Prognose, z. B. „hält seinen Ladestand“ statt „lädt mit PV-Überschuss“ in der Nacht, der EOS-Modus steht darunter), der erwartete Zeitpunkt für vollen Speicher und erreichtes Ladeziel aus der EOS-Prognose, jeweils mit dem Netzstrompreis zu diesem Zeitpunkt. Sie ersetzt die Kacheln „Nächster EOS-Modus“. Eine vierte Kennzahl zeigt den Speicher-Ladestand.
- Panel-Redesign, Teil 3: Die Einstellungen sind in die Bereiche Speicher, E-Auto, Kalender, Kosten und System gegliedert; Expertenwerte sowie Wirkungsgrade und Anfangspreis sind eingeklappt. Statt drei getrennter Speichern-Knöpfe erscheint nur bei ungespeicherten Änderungen eine Leiste mit Änderungszahl, „Verwerfen“ und „Speichern“, die alle Bereiche gemeinsam speichert. Abgelehnte Werte werden direkt am Feld markiert: Das Backend liefert dafür Grund und Feldnamen aus festen Listen (`translation_placeholders` der HA-Fehlermeldung, ohne eingegebene Werte); auch die Kosteneinstellungen melden ihre Fehler jetzt so. Ohne lokale Änderungen übernimmt das Formular Änderungen aus dem Backend, etwa über native Entitäten.
- Panel-Redesign, Teil 4: Die Verbrauchsbilanz schreibt Einspeisung (bewertet mit der EOS-Einspeisevergütung bzw. dem manuellen PV-Kostenansatz) und Speicherladung (nach PV und Netz) stündlich mit. Der Bericht enthält eine im Backend berechnete Bilanz (`balance`) mit Verbrauch, Autarkie, Eigenverbrauchsquote, physischem Netzbezug, Ø-Netzstrompreis, Einspeisung und Vergütung, anteiligem Grundpreis, Ersparnis und Netto; netzgeladene Speicherenergie wird nicht doppelt gezählt. Neu unter Einstellungen › Kosten ist ein Grundpreis gesamt in €/Monat (Standard 0), der tageweise verteilt wird. Einspeisung wird ab diesem Update erfasst.
- Panel-Redesign, Teil 5: Die Auswertungen sind neu aufgebaut. Chips wechseln zwischen Haus, Auto, Wärmepumpe, Netz & Einspeisung und Gesamt; Tag/Monat/Jahr mit ‹ › zum Blättern. Jede Auswertung zeigt eine Kernaussage, vier Kennzahlen, den Verlauf, Preise & Kosten, Herkunft bzw. „Wohin ging der PV-Strom?“ und „Was auffällt“; Kennzahlen, Ersparnis und auffällige Zeitabschnitte berechnet das Backend. Neu ist die Auswertung Netz & Einspeisung mit Bezug nach oben und Einspeisung nach unten, Grundpreis und Saldo; der Netz-Knoten im Energiefluss öffnet sie. Die Heute-Kacheln enthalten Einspeisung und Gesamtbilanz mit Netto. Das separate Kostendiagramm und die Datumswahl entfallen. Auf dem Smartphone sind die unteren Bereiche eingeklappt.
- Panel-Redesign, Teil 6: Die Auto-Ansicht zeigt zuerst das Ziel (Ladestand-Ring, Abfahrt, fehlende Energie und was EOS plant). PV-Überschussladen, Schnellladen, Phasenautomatik und die Ladegrenzen speichern sofort. Neu ist der EOS-Ladeplan bis zur Abfahrt mit Ladestandskurve, Zeitstrahl (PV-Überschuss, Pause, Netzladen, Ziel erreicht), Abschnittsliste mit Leistung, Phasen, kWh, Preis und Kosten sowie einem Kostenvergleich mit sofortigem Laden. Das Backend berechnet die Abschnitte aus der EOS-Prognose (Netzstrom zum Intervallpreis, PV-Strom zur Einspeisevergütung) und den Zustand „überstimmt“ (Schnellladen), „ausgesetzt“ (Wallbox-Fehler), „nur Anzeige“ (Lesemodus) oder „nicht verbunden“. Abschnitte unter 10 Minuten zwischen zwei gleichartigen Abschnitten werden mit diesen zusammengefasst, ohne die kWh-Summen nach PV und Netz zu ändern. Ladeziele erscheinen als kompakte Zeilen; Bearbeiten öffnet die Details.
- Panel-Redesign, Teil 7: Die neue Ansicht PV & Wetter ersetzt den Wetter-Dialog und öffnet sich über den PV-Knoten oder das Wettersymbol. Sie zeigt PV jetzt, heute erzeugt, Rest und morgen, das aktuelle Wetter mit Bewölkung und „PV jetzt ≈ x % der Prognose“, eine stündliche Leiste bis Ende morgen mit Wetter über dem erwarteten PV-Ertrag (Nachtstunden zusammengefasst) und Tageskarten für drei Tage ohne Spanne. „Was EOS daraus macht“ nennt weniger/mehr Sonne morgen, Speicher voll per PV, Netzladen des Speichers, Einspeisung und Fahrzeug-Netzladen; das Backend berechnet Stunden, Tage und diese Aussagen. Die Wetterabfrage liefert dafür die Bewölkung und reicht 72 statt 24 Stunden voraus. Die nicht mehr genutzte 24-Stunden-PV-Zusammenfassung des Dialogs entfällt.
- Speicher und E-Auto-Laden lassen sich unter Einstellungen › System › Gerätesteuerung getrennt übernehmen und zurückgeben, jeweils mit Bestätigung im Panel; dazu gibt es die Schalter „Speichersteuerung“ und „E-Auto-Ladesteuerung“. Ein Bereich wird nur angeboten, wenn ein passendes steuerbares Gerät konfiguriert ist: ein Speicher-Plugin mit Lade- und Entladegrenzen (z. B. nicht Victron ohne aktivierte ESS-Steuerung) bzw. eine Wallbox. Ein nicht gesteuerter Bereich erhält keine Befehle; ohne Speichersteuerung entfällt die Speicherunterstützung beim PV-Laden. „Steuerung übernehmen“ im Statusband und der Schalter „Energiesteuerung“ schalten weiterhin alle steuerbaren Bereiche gemeinsam; die Bestätigung im Band nennt nur die vorhandenen bzw. gesteuerten Geräte, und bei nur einem gesteuerten Bereich sagt das Band, welcher es ist. Bestehende Freigaben gelten für alle steuerbaren Bereiche; die Auswahl wird zusätzlich in `control_scope.json` gespeichert, `control.json` behält ihr bisheriges Format für ältere Versionen.
- Einstellungen › System enthält die Diagnose „Messquellen“: alle konfigurierten Quellen mit Quelle, aktuellem Zahlenwert, Alter und Status, die abgeleiteten Hausverbrauchswerte, die Energiebilanz mit Bilanzrest und erlaubter Abweichung sowie die Einzelwerte der Geräte (einschließlich Lade- und Entladeleistung je Speicher) und Fahrzeuge. Die Bilanzregel ist dieselbe wie in der Auswertung; ein großer Rest erklärt dort verbuchte „Unbekannt“-Anteile. Mit „Messwerte kopieren“ landen die Werte als Text in der Zwischenablage, mit „Messwerte exportieren“ als Textdatei für eine Analyse.
- Ohne passende EOS-Fahrzeugprognose zeigt die lokale Schätzung jetzt auch die erwartete Ladeleistung in der Zukunft: 0 kW, solange keine Ladung zu erwarten ist (Fahrzeug getrennt, Ladeziel erreicht oder zu wenig PV-Überschuss), sonst die geschätzte PV-Überschussleistung. Neu ist die Schätzung beim Schnellladen mit maximaler Ladeleistung bis zum Ladeziel, samt SoC-Verlauf. Die Gesamtladeleistung mehrerer Fahrzeuge summiert diese Werte, sofern für alle Fahrzeuge ein Wert vorliegt. Geschätzt wird nur bei freigegebener E-Auto-Ladesteuerung; im Lesemodus wird der aktuelle SoC weiterhin fortgeschrieben. Die Schätzung bleibt reine Anzeige und fließt nicht in die Regelung ein.
- Unter „Preise & Kosten“ wird der bisherige Posten „Eigenstrom“ aufgeschlüsselt in PV direkt, Speicher PV-geladen und Speicher netzgeladen, jeweils mit Energiemenge, Preis und Kosten. Netzgeladener Speicherstrom gilt damit nicht mehr als Eigenstrom. Der Speicher erfasst dafür ab diesem Update, welcher Anteil seines Inhalts aus PV bzw. dem Netz stammt; Speicherstrom aus der Zeit davor oder bei unvollständigen Messwerten steht als „Herkunft unbekannt“. Der Hinweis zur Ersparnis spricht von „PV- und Speicherstrom“.
- Optionaler Reichweitensensor je Fahrzeug (`car_range_entity` bzw. `range_entity` in der Fahrzeugliste, km oder mi; bei genau einem Fahrzeug in der Liste gilt ohne eigenen Fahrzeugsensor der Sensor aus den Quellsensoren): Das Backend bildet aus Reichweite und gemessenem SoC (ab 10 %) das Verhältnis Kilometer je Prozent. Die Auto-Ansicht zeigt die aktuelle Reichweite (ohne aktuelle Fahrzeugmeldung aus dem SoC geschätzt), und PV-Ladeziel, Schnellladeziel und die Ladeziele haben je einen SoC-Schieberegler, der schon während des Verschiebens oder Eintippens SoC und erwartete Reichweite zeigt (z. B. „70 % · ≈ 294 km“). PV- und Schnellladeziel werden beim Loslassen gespeichert. Ohne gelerntes Verhältnis zeigt der Regler nur den SoC. Die Diagnose „Messquellen“ zeigt den Sensor. Regelung und Planung nutzen die Reichweite nicht.
- Neue Auswertung **PV-Erzeugung**, erreichbar über den PV-Knoten im Energiefluss: Sie zeigt je Stunde, Tag oder Monat oberhalb der Nulllinie, wohin der PV-Strom fließt (Haus, E-Auto, Wärmepumpe, Akku laden, Netzeinspeisung), und darunter den Verbrauch, den PV nicht gedeckt hat, nach Herkunft (Akku PV-geladen, netzgeladen oder unbekannt, Netz, unbekannte Quelle). Dazu Eigenverbrauchsquote, Einspeisung und die EOS-Prognose für den Rest des Zeitraums als umrandete Balken. Die Tagesansicht in kW zeigt dieselbe Aufteilung als Flächen mit Prognoselinie und allen Werten am Mauszeiger. Das Backend liefert dafür `pv_flow` und `pv_gap` je Abschnitt, je Leistungspunkt und als Summe sowie `pv_forecast`. Das Wettersymbol öffnet weiterhin PV & Wetter.
- Die Tagesansicht der Auswertungen bietet zusätzlich die Darstellung **kW**: den Leistungsverlauf über die Uhrzeit als farbig gefüllte, gestapelte Flächen je Energiequelle (bei Netz & Einspeisung Bezug nach oben, Einspeisung nach unten). Beim Überfahren mit der Maus oder Antippen zeigt eine Anzeige am Zeiger Uhrzeit, Gesamtleistung und Anteile. Das Backend berechnet den Verlauf aus den minütlichen Messwerten des lokalen Verlaufs mit derselben Aufteilung wie die Abrechnung, als 2-Minuten-Mittel, und liefert ihn im Tagesbericht als `power_profile`. Für Tage außerhalb des lokalen Verlaufs (etwa zwei Tage) zeigt kW die Stundenbalken. kWh und € bleiben Balken je Stunde mit Details zum angeklickten Balken; Monat und Jahr bieten kWh und €.
- Die Auswertungen haben im Verlauf einen Umschalter **kWh / €** (in der Tagesansicht zusätzlich kW): Verbraucher und Gesamtbilanz zeigen dann die Kosten je Energiequelle, Netz & Einspeisung die Bezugskosten (einschließlich Speicherladung aus dem Netz) nach oben und die Einspeisevergütung nach unten. Die Bilanz liefert dafür je Zeitabschnitt `grid_import_eur`, `export_eur` und `cost_partial`. Die Auswahl merkt sich der Browser. Überlappende Achsenbeschriftungen bei sehr kleiner Einspeisung oder kleinem Bezug entfallen.
- Die Titelleiste mit Logo und Navigation bleibt beim Scrollen oben sichtbar. Die Bereichsliste der Einstellungen und Sprungziele wie „Zum Ladeplan“ halten dabei Abstand zur Titelleiste; auf schmalen Bildschirmen bleibt die Navigation wie bisher unten.
- Autarkie, Eigenversorgung, „aus eigener Erzeugung“ und „Bester Tag/Stunde/Monat“ zählen netzgeladenen Speicherstrom nicht mehr als eigene Versorgung, sondern nur PV-Direktstrom und Speicherstrom ohne Netzladung. Speicherstrom ohne erfasste Herkunft zählt wie bisher als eigene Versorgung. Die Ersparnis gegenüber Netzstrom bewertet weiterhin allen PV- und Speicherstrom.

### Bugfixes

- Victron GX direkt (Modbus TCP): Liest das Plugin Netzleistung und System-AC-Verbrauch, ergibt sich die angezeigte und abgerechnete Lade- bzw. Entladeleistung jetzt aus der AC-Bilanz des GX (PV + Netz − Verbrauch) statt aus der DC-Akkuleistung mit geschätztem Wirkungsgrad. Bisher landeten die tatsächlichen Wandlungsverluste beim Laden als Hausverbrauch, bei 5 kW Netzladung mehrere hundert Watt (Issue #33). Weicht die Bilanz um mehr als 500 W bzw. 25 % von der Näherung ab, etwa weil eine PV-Quelle nicht gelesen wird, gilt wie bisher die Näherung. Die Steuerung rechnet unverändert mit der Näherung; die Diagnose zeigt die verwendete Methode.
- Während EOS einen neuen Plan berechnet, springen Diagramme und Plananzeigen nicht mehr auf einen Zwischenstand: Die EOS-Prognose wird in dieser Zeit nicht neu abgerufen, die zuletzt fertige bleibt sichtbar, und die neue wird direkt nach Ende der Berechnung geholt. Meldet EOS länger als 15 Minuten eine laufende Berechnung, gilt wieder der normale Abruf jede Minute.
- Eine Neuinstallation startet ohne vorbelegte Quellsensoren. Bisher waren für PV, Hausverbrauch, Netz, Wärmepumpe, Strompreis und Fahrzeug-SoC Entitätsnamen einer Beispielanlage vorbelegt, die bei anderen Anlagen nicht existieren. Bestehende Installationen behalten ihre gespeicherte Zuordnung. README und DOCS zeigen neutrale Beispielnamen.
- Energiefluss einheitlich gestaltet: PV hat ein Liniensymbol wie die übrigen Knoten statt eines Emojis, alle Knoten zeigen denselben Kreis in ihrer Farbe (bei vorhandener Referenz mit Auslastungsbogen), Erzeuger und Verbraucher stehen auf gleichen Höhen und die Leitungen laufen spiegelbildlich ins Zentrum. Auf schmalen Bildschirmen rücken die Spalten nach außen, damit die Darstellung die Breite nutzt.
- Rechnet EOS gerade oder antwortet kurz nicht, zeigt das Statusband nicht mehr eine Warnung „EOS-Ersatzplan“, sondern wie im Normalbetrieb „Steuerung aktiv“. Dass bis zu fünf Minuten der letzte gültige Plan gilt und auf den neuen Plan gewartet wird, steht als Information im Text. Auch „EOS berechnet“ bzw. „Warte auf aktuellen EOS-Plan“ steht nicht mehr in der Überschrift, sondern im Text.
- PV & Wetter flackert nicht mehr: Die Stundenleiste lud bei jeder Aktualisierung (alle 5 s) neu und war dabei kurz leer, weil sich die Rest-PV für heute und die E-Auto-Schätzung ständig ändern. Sie lädt jetzt nur bei geänderter PV-Prognose bzw. spätestens alle 15 Minuten neu und behält währenddessen die bisherige Anzeige. „Jetzt“ zeigt das aktuelle Wetter statt des Symbols für unbekanntes Wetter, wenn die stündliche Prognose erst mit der nächsten vollen Stunde beginnt.
- Die Zeitstrahlen (EOS-Plan in der Übersicht, Lademodi in der Geräteansicht, Auto-Ladeplan) platzieren jeden Abschnitt nach seiner Zeit. Bisher reihte das Layout die Abschnitte aneinander und gab jedem einige Pixel Rand dazu; bei vielen kurzen EOS-Wechseln verschob sich der Plan dadurch vor die „Jetzt“-Linie. Verlauf und Plan werden zudem an der Messzeit des Snapshots getrennt, an der auch „Jetzt“ steht.
- Die Verbrauchs- und Kostenbilanz fällt nicht mehr aus („vorübergehend nicht verfügbar“, PV heute „—“), wenn zuvor eine neuere Version zusätzliche Abrechnungseinstellungen wie den Grundpreis gespeichert hat. Solche Einstellungen werden beim Laden übersprungen und beim Speichern unverändert erhalten; unbekannte Eingaben aus dem Panel werden weiterhin abgelehnt.
- Die Diagnose „Messquellen“ zeigt beim Fahrzeug-SoC den Wert des konfigurierten Sensors. Bisher stand dort bei mehreren Fahrzeugen bzw. Ladepunkten „—“, obwohl der Sensor einen gültigen Wert lieferte; eine SoC-Schätzung ersetzt den Sensorwert dort nicht.
- Der Hausverbrauch folgt jetzt aus der Energiebilanz der Quellen (PV + Netz + Speicherentladung − Speicherladung) statt aus dem gemessenen Gesamtverbrauch. Dadurch entstehen in der Auswertung keine „Unbekannt“-Anteile mehr durch zeitversetzte Sensoren oder einen falsch messenden Zähler (z. B. Victron-GX-Verbrauch beim Entladen, Issue #33). Fahrzeug und Wärmepumpe werden in den Gesamtverbrauch eingepasst; melden sie nach einem Schaltvorgang noch den alten Wert, schätzt das Backend höchstens 120 Sekunden lang (befohlene Ladeleistung dieser Integration, Einbruch um den letzten Gerätewert, sonst anteilig). Kurz fehlende Werte werden gehalten, eine einzelne fehlende Quelle folgt aus dem gemessenen Hausverbrauch. Die Auswertung verbucht diese Anteile als geschätzt; Übersicht und lokaler Verlauf zeigen keine geschätzten Hausverbräuche, die Regelung nutzt weiter nur Messwerte. Der gemessene Hausverbrauch bleibt Rückfall und Kontrolle: Eine Abweichung über 15 Minuten wird einmalig als `house_total_deviation` protokolliert und in der Diagnose angezeigt. Im Notstrombetrieb gilt weiter die Wechselrichterleistung. „Unbekannt“ bleibt nur, wenn mehrere Quellen länger als 120 Sekunden fehlen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.22.4 - 2026-11-20

### Features

- Keine.

### Bugfixes

- Release-Prozess: Patch- und Minor-Updates gepinnter Abhängigkeiten (`requirements-dev.txt`, `requirements-test.txt`, GitHub Actions) erhalten in den Release-Notes automatisch einen Eintrag, wenn kein eigener Stichpunkt sie nennt. Reine Dependabot-PRs scheitern damit nicht mehr an der Versionsplanung. Major-Updates und unlesbare Versionen verlangen weiterhin einen eigenen Eintrag.
- Abhängigkeit `homeassistant` von 2026.11.1 auf 2026.11.2 aktualisiert (`requirements-test.txt`); automatisch erfasst.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.22.3 - 2026-11-18

### Features

- Keine.

### Bugfixes

- Einen nicht bestätigten Stopp einer nicht erreichbaren HA-Wallbox (Status unbekannt) als sichtbaren Fehler `wallbox_stop` melden und in jedem Zyklus wiederholen, statt die Steuerung dauerhaft auszuschalten. Bei unverfügbarer Ladefreigabe nur kurz auf die Bestätigung warten; eine bereits gemeldete Pause benötigt keine zusätzliche Abfrage. Erreichbare Wallboxen ohne Stoppbestätigung bleiben Steuerfehler.
- Den ausdrücklich gemeldeten Netzbetrieb einer konfigurierten HA-Statusentität nicht mehr wegen eines alten Meldezeitpunkts als unbekannt pausieren. Nicht verfügbare oder unerwartete Zustände pausieren weiterhin; die Netzwiederkehr nach einer Pause verlangt weiterhin einen frischen Netzbetriebsstatus. Bei unbekanntem Status schalten gleichzeitige Lesefehler von Speicher oder Wallbox die Steuerung nicht mehr dauerhaft aus, auch im Mehrfahrzeugbetrieb.
- Während der Wiederanlauf auf EOS oder Messwerte wartet, einen lesbaren Speicher auch bei noch nicht lesbarer Wallbox freigeben; die Wallbox wird freigegeben, sobald sie lesbar ist. Im Mehrfahrzeugbetrieb gibt ein noch wartendes Fahrzeug nur seine eigene Wallbox frei und pausiert keine bereits regelnde Wallbox mehr.
- Nach dem Ausschalten fehlgeschlagene Gerätefreigaben in jedem Zyklus wiederholen, bis sie bestätigt sind.
- Die Quelldiagnose bewertet den Fahrzeug-SoC mit derselben 36-Stunden-Grenze wie die Regelung, auch für Plugin-Werte.

### Breaking Changes

- Keine.

### Security

- Stoppbefehle der Plugins `nrgkick_local` und `goe_http_v2` auch dann senden, wenn eine abgebrochene Abfrage noch offen ist; dafür ist genau eine zusätzliche Anfrage reserviert. Ohne Bestätigung bleibt der Stopp ein Fehler.
- EOS-, InfluxDB- und Fronius-Solar-API-Anfragen zusätzlich zur Inaktivitätsfrist von 5 s mit einer Gesamtfrist von 30 s je Anfrage begrenzen. Solange eine abgebrochene Anfrage an denselben Dienst offen ist, scheitern weitere Anfragen dorthin sofort; so können auch verspätet abgeschlossene Konfigurationsschreibvorgänge keine neueren überholen.

## 0.22.2 - 2026-11-17

### Features

- Keine.

### Bugfixes

- Generische und HA-basierte NRGkick-Wallboxen melden einen Stopp nur noch als erfolgreich, wenn die Ladefreigabe `off` bestätigt. Bei nicht verfügbarer oder fehlender Freigabe-Entität den Stopp trotzdem anfordern; eine fehlende Bestätigung bleibt ein sichtbarer Steuerfehler, auch bei Sicherheitsstopps und beim Ausschalten.
- Einen konfigurierten oder vom Gerät gemeldeten, aber nicht verfügbaren, veralteten oder fehlenden Netzbetriebsstatus wie Notstrom behandeln: Speicher und Wallboxen freigeben, keine neuen Regelbefehle senden und erst nach frischem Netzbetriebsstatus fortsetzen, auch beim Start und im Mehrfahrzeugbetrieb. Der gespeicherte Steuerungswunsch bleibt erhalten.
- Nach einem Neustart mit gespeicherter Steuerfreigabe die Geräte als möglicherweise noch angesteuert behandeln. Ausschalten vor dem Wiederanlauf gibt Speicher und alle Wallboxen frei. Sind die Geräte lesbar, fehlen aber EOS-Plan oder Messwerte, werden sie während des Wartens freigegeben; fehlgeschlagene Freigaben bleiben sichtbar und werden wiederholt.
- Fahrzeug-SoC-Werte, deren letzte Meldung mehr als 36 Stunden zurückliegt, nicht mehr als Regelgrundlage oder Startwert der SoC-Schätzung verwenden und nach fünf Minuten ohne gültigen Wert als nicht verfügbar melden.

### Breaking Changes

- Keine.

### Security

- Lokale HTTP-Anfragen der Plugins `nrgkick_local` und `goe_http_v2` zusätzlich zur Socket-Inaktivitätsfrist mit einer Gesamtfrist begrenzen (NRGkick 5 s, go-e Inaktivitätsfrist plus 2 s). Tröpfelnd gesendete Header oder Antworten können Abfragen, Ausschalten und das Entladen der Integration nicht mehr über die Regelungssperre blockieren; solange eine abgebrochene Anfrage offen ist, scheitern weitere Anfragen an dasselbe Gerät sofort als Gerätefehler.

## 0.22.1 - 2026-11-17

### Features

- Keine.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Semgrep CE 1.185.0 als zusätzlichen verpflichtenden Python-/JavaScript-Scanner im CI-Job `security` mit sieben versionierten, vor jedem Scan getesteten Projektregeln integrieren. Nur die native Engine aus dem exakt gepinnten offiziellen PyPI-Wheel nach Größen- und SHA-256-Prüfung verwenden; bestehende Scanner erhalten. Befunde mit stabilen Regel-IDs, CWE-Zuordnung, Priorität, Behebungshinweisen und Fundstellen über geschwärzte SARIF-Berichte in GitHub Code Scanning bewertbar machen. Rohcode, expandierte Variablen und private Inhalte nicht hochladen; `nosemgrep`-Unterdrückungen nicht akzeptieren. Unvollständige Scans, fehlgeschlagene Regeltests, kaputte Berichte, Scanner-, Installations- oder Uploadfehler blockieren. PyYAML 6.0.3 explizit als Entwicklungsabhängigkeit für den Regelkatalog aufnehmen.

## 0.22.0 - 2026-11-17

### Features

- Security Policy für das melden von Verwundbarkeiten wurde hinzugefügt

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.21.0 - 2026-11-17

### Features

- Im bestätigten Notstrombetrieb die frische, summierte AC-Ausgangsleistung der konfigurierten Wechselrichter als Gesamtverbrauch verwenden. Gemessene Wallbox- und Wärmepumpenleistungen weiter separat abziehen; ungültige oder veraltete AC-Werte nicht ersetzen und nach Netzwiederkehr die normale Verbrauchsquelle verwenden. Notstrom als nativen Home-Assistant-Binärsensor mit nicht verfügbarem Zustand bei unbestätigtem Status bereitstellen. E-Auto-Laden während der aktiven Notstrompause standardmäßig auch nach erneutem Start stoppen; manuelles Laden optional über die technischen Grenzen erlauben, während EOS pausiert bleibt.
- Bestätigten Notstrom im Energieflussdiagramm zusätzlich mit einem roten Haus-/Blitz-Piktogramm am ausgegrauten Netzsymbol kennzeichnen. Bei Netzwiederkehr oder unbestätigtem Status das Piktogramm ausblenden.
- Notstrombetrieb anhand bestätigter, aktueller Gerätestatus im Backend erkennen und im Panel anzeigen. Im Energiestrom-Diagramm das öffentliche Netz ausgrauen und dessen Flussanimation unterdrücken, ohne Messwerte umzuschreiben. Fronius automatisch über den zugehörigen HA-Notstromsensor oder beim direkten Modbus-Plugin ergänzend über die lokale Solar API erkennen; Victron GX über den Inselstatus und weitere Systeme über eine optionale HA-Statusquelle unterstützen. Unbekannte/veraltete Zustände, Speichergruppen, Rückkehr zum Netz und deduplizierte Backend-Meldungen berücksichtigen; Deutsch und Englisch ergänzen.
- Beim Push auf Arbeitsbranches nach erfolgreichen Tests, Sicherheits- und Integrationsprüfungen bereits stabil veröffentlichte Stichpunkte aus `New Version` durch einen Bot-Commit entfernen und dessen Stand vollständig erneut prüfen. Neue Einträge und die vorhandene Historie erhalten; parallele Pushes nicht überschreiben. Die stabile Release-Historie auch nach bereinigten Quellständen zur Vermeidung doppelter Release-Einträge berücksichtigen.

### Bugfixes

- Stabile Releases nach einem Merge nach `main` trotz absichtlich übersprungener Branch-Changelog-Bereinigung veröffentlichen. Den Publish-Job mit einer expliziten Statusfunktion und erfolgreichem `required`-Ergebnis freigeben; bei fehlgeschlagenen/übersprungenen Pflichtprüfungen, Abbruch oder nicht vorgesehenem Auslöser weiterhin keine Veröffentlichung starten. Regression für stabile Releases und Beta-Branches ergänzen.
- Bestätigten Notstrom als normalen Pausenzustand statt als Messwertfehler darstellen. Netz-/Hausmesswertwarnungen nur für erwartbare Ausfälle im bestätigten Notstrom unterdrücken; andere Fehler sichtbar lassen. Speicher und Wallboxen freigeben/pausieren, den Steuerungswunsch auch bei mehrtägigen Ausfällen erhalten und erst nach bestätigter Netzwiederkehr, gültigen Messwerten und gültigem Plan automatisch weiterregeln. Unbestätigte Freigaben und unbekannter Netzstatus verhindern den Wiederanlauf; manuelles Ausschalten bleibt bestehen. Auch mehrere Wallboxen berücksichtigen.
- Bei aktivierter Fronius-Modbus-Notstromerkennung ein fehlendes Solar-API-Feld `BackupMode` als unbestätigten Status anzeigen und im Backend protokollieren. Die Statusquelle nicht mehr still als nicht unterstützt behandeln; Erkennung bei ausgefallenem Smart Meter durch Regressionstests absichern.
- Die CI-Versionsplanung nach Squash-Merges oder Rebases auch für weitergeführte Branches mit identischem vollständigem stabilem Quellstand ermöglichen. Wirklich veraltete Branches weiterhin zurückweisen. Den Unterschied zwischen `New Version` im Quellbranch und nummeriertem Changelog im veröffentlichten Release-Tag dokumentieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.20.0 - 2026-11-17

### Features

- Versionen aus den neuen Changelog-Einträgen automatisch berechnen. Arbeitsbranches nach erfolgreichen Pflichtprüfungen als Beta veröffentlichen; stabile Versionen ausschließlich auf main erzeugen. Versionsnummer, Datum und archiviertes Changelog in unveränderlichen Release-Snapshots generieren, ohne Bot-Push auf geschützte Branches.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.19.0 - 2026-11-16

### Features

- Allgemeine Einstellungen für Kosten, Hausspeicher und E-Auto-Regelparameter von der Ladeplanung in der Autoansicht trennen. Je Fahrzeug bis zu 32 aktivierbare Ladeziele mit einmaliger oder wiederkehrender Abfahrt, Wochentagen, zusätzlichen Feiertagen und eigenem Ziel-SoC speichern. Hinzufügen und Löschen mit Bestätigung unterstützen; bestehende Einzelpläne übernehmen. Auswahl des nächsten Ziels, Zeitzonenbehandlung und Übergabe an EOS vollständig im Backend ausführen.
- Deutsche Feiertage lokal anhand von Bundesland, Augsburger Sonderregelung und örtlich geltenden katholischen Feiertagen bestimmen. Dafür die neue Laufzeit- und Testabhängigkeit `holidays==0.108` verwenden. Deutsch und Englisch pflegen.
- Ohne passende EOS-Fahrzeugkurve den gültigen aktuellen SoC für 24 Stunden fortschreiben. Bei aktiviertem PV-Laden mit bekannten Ladegrenzen und Prognosen für PV und Hauslast den möglichen SoC-Anstieg im Backend abschätzen, Ladeeffizienz, PV-Ziel, prognostizierte Speicherladung und weitere Fahrzeuge berücksichtigen. EOS-Kurve und lokale Schätzung in der Anzeige unterscheiden; lokale Schätzungen ausschließlich zur Visualisierung verwenden.

### Bugfixes

- Eine dauerhafte EOS-Fahrzeug-Nullkurve bei bekanntem positivem SoC als Platzhalter zurückweisen. In diesem Fall den aktuellen SoC fortschreiben oder bei aktiviertem PV-Laden den lokalen PV-Ersatzverlauf verwenden; reguläre EOS-Kurven und reale 0-%-Ausgangswerte erhalten. Rohdaten, Messwerte und Steuerpläne nicht verändern.
- Gemeinsame E-Auto-Regelparameter und Feiertagsregion unmittelbar an alle Fahrzeugregler weitergeben. Ungültige Ladeziele und Feiertagseinstellungen mit strukturiertem Fehlergrund im Backend protokollieren.
- In der gemeinsamen Autoansicht für jedes Fahrzeug ein eigenes SoC-Diagramm einschließlich Zukunftskurve anzeigen, auch bei nur einem Fahrzeug. Historie, Prognose und interaktive Diagrammmodelle je Fahrzeug trennen.
- Unveränderte PV-Messwerte von 0 bis einschließlich 2 W bis zu 12 Stunden als gültig behandeln, einschließlich generischer HA-Plugins und der Quelldiagnose. Sensorwerte in kW vorher umrechnen. PV-Werte über 2 W und andere Leistungswerte weiterhin zeitnah auf Veraltung prüfen.
- Zeitweise fehlende PV-Messwerte getrennt von ihrer Regelgültigkeit behandeln: Quellenwarnung nach fünf Minuten ohne gültigen Wert, nach zuletzt 0–2 W spätestens 12 Stunden nach diesem Messwert. Wiederholte Fehlversuche verlängern die Frist nicht. Den kleinen letzten Wert im Backend nur für die Anzeige mit Altersangabe erhalten; Modbus-N/A, fehlende Werte und ungültige Messungen nicht als frische Regelwerte verwenden. Auch die gemeinsame Fahrzeugansicht berücksichtigt diese PV-Warnfrist.
- EOS-Health vor dem Planabruf abfragen und Berechnungen beziehungsweise das Warten auf einen aktuellen Plan mit Laufzeit im Kopfbereich anzeigen. Bei erreichbarem EOS temporäre Plan-, Prognose- und transportbedingte Synchronisationsfehler höchstens fünf Minuten zurückstellen; wiederholte Abfragen verlängern das Fenster nicht. Gerätestörungen, Konfigurationsfehler und explizite Plangültigkeitsgrenzen erhalten. Zustandswechsel im Backend protokollieren.

### Breaking Changes

- Nach dem ersten Speichern der Ladezielliste werden die bisherigen nativen Entitäten für Einzelzeitplan und Abfahrtsdatum/-zeit als nicht verfügbar markiert; Ladeziele werden im Fahrzeugpanel bearbeitet. Der bisherige Standard-Ziel-SoC bleibt als Schnellladeziel erhalten. Bis dahin funktionieren bestehende Einzelpläne und native Zeitplaneinstellungen weiter.

### Security

- Keine.

## 0.18.2 - 2026-11-16

### Features

- Keine.

### Bugfixes

- Fahrzeug-SoC- und Ladeleistungsprognosen aus EOS auch in der Fahrzeugverwaltung anzeigen, einschließlich Anlagen mit nur einem E-Auto. Die EV-Kurve anhand der in der Optimierung gespeicherten `device_id` exakt der konfigurierten EOS-Fahrzeugressource zuordnen; auch nach Umordnung oder Wechsel der prognostizierten Ressource keine Kurve einem anderen Fahrzeug zuweisen. Fehlende, widersprüchliche oder fremde IDs bleiben ohne Fahrzeugprognose. Messwerte und gemeinsame PV-Prognosen erhalten; ungültige SoC-Werte bleiben Lücken, Leistungswerte benötigen gültige Kapazität und Ladeeffizienz. Deutsche und englische Hinweise aktualisieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.18.1 - 2026-11-16

### Features

- Victron-Firmwarediagnose in den Einstellungen und im HA-Diagnoseexport anzeigen: verwendete, automatisch erkannte und manuell konfigurierte Venus-OS-Version, Herkunft der Version, Registerstatus und rohe Firmwarewörter. Für Geräte ohne Versionsregister eine optionale manuelle Versionsangabe ergänzen; Deutsch und Englisch pflegen.

### Bugfixes

- Victron-GX-Messwerte auch mit Venus OS vor 3.50 lesen, sofern die ausgewählten Systemregister verfügbar und gültig sind. Das Firmwarefeld vollständig über Register 834/835 lesen und ungültige Versionscodierungen mit `firmware_invalid` von Kommunikationsfehlern unterscheiden.
- Das erst mit Venus OS 3.70 eingeführte Firmware-Register 834/835 nicht mehr als Voraussetzung für Messwerte behandeln. Reservierte Wörter `0xFFFF/0xFFFF` oder ein ausdrücklich nicht unterstütztes Register erlauben weiterhin gültige Messungen. Bei fehlender Version gilt die Reihenfolge automatische Erkennung, manuelle Angabe, Standardannahme 3.50–3.69; damit werden ohne weitere Konfiguration 2716/2717 statt des Legacy-Sollwerts verwendet. Die Standardannahme ausdrücklich in Einstellungen, Diagnosedaten und INFO-Log kennzeichnen. Kommunikationsfehler und beschädigte Versionsdaten bleiben Abbruchgründe; automatisch gelesene Versionen haben Vorrang vor der manuellen Ersatzangabe.
- ESS-Mode-2-Steuerung auf älterem Venus OS nach zusätzlicher Legacy-Freigabe über Register 2700 ermöglichen; ab 3.50 weiterhin den flüchtigen 32-Bit-Sollwert 2716/2717 verwenden. Alte Sollwerte auf den vorzeichenbehafteten 16-Bit-Bereich prüfen, bevor Leistungsgrenzen verändert werden; unveränderte Sollwerte nicht erneut schreiben und jeden Schreibzugriff bestätigen. Bei alten Servern darf ausschließlich ein ausdrücklich als nicht vorhanden gemeldetes Dynamic-ESS-Register durch die manuelle Bestätigung „Dynamic ESS ausgeschaltet“ ersetzt werden. Aktives Dynamic ESS, sonstige Modbus-Fehler und moderne Server mit fehlendem Prüfregister verhindern weiterhin Befehle. Dauerhafte Legacy-Schreibzugriffe und die manuelle Schutzprüfung im Backend protokollieren; Hinweise und Freigabe auf Deutsch und Englisch dokumentieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.18.0 - 2026-11-16

### Features

- Gesamtverbrauch in der Tagesübersicht als eigene Karte mit Verbrauch, Kosten und gewichtetem Durchschnittspreis anzeigen. Die Karte öffnet eine Tages-, Monats- oder Jahresauswertung mit Energie- und Kostendiagrammen sowie Quellenaufteilung. Haus, Wärmepumpe und die gemeinsame Fahrzeugbilanz im Backend zusammenführen; einzelne Fahrzeuge nicht doppelt zählen. Bestehende Messwerte, historische Rekonstruktion, Schätzungen und unbekannte Kostenanteile einbeziehen. Deutsche und englische Beschriftung ergänzen.

### Bugfixes

- GitHub-Sponsoring aus `szech77-patch-1` integrieren und `.github/FUNDING.yml` korrigieren: Für GitHub Sponsors den Benutzernamen `szech77` statt der vollständigen Profil-URL hinterlegen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.7 - 2026-11-15

### Features

- Keine.

### Bugfixes

- Geräteübersicht mit beschrifteten Messwerten für PV-Leistung, Wechselrichter-AC-Leistung, Hausverbrauch und Netzanschluss verständlicher darstellen. Nur vom jeweiligen Plugin angebotene Werte anzeigen; fehlende unterstützte Messwerte weiterhin als unbekannt kennzeichnen. Victron zeigt dadurch keinen irreführenden AC-Platzhalter mehr.
- Bei ungültiger Victron-Modbus-Konfiguration das betroffene Feld mit konkreten Vorgaben auf Deutsch und Englisch anzeigen, etwa fehlende Rückgabewerte bei aktivierter ESS-Steuerung, ungültige Wirkungsgrade, Portnummern oder Leistungsgrenzen. Geräteverwaltung und Plugin-Einstellungen nutzen dieselben sicheren Meldungen; Fehler weiterhin im Backend protokollieren.
- Dezimalwerte in nativen Plugin-Einstellungen zulassen. Die von Home Assistant vorbelegte Ganzzahl-Schrittweite durch freie Dezimaleingabe ersetzen, damit etwa Victron-Wirkungsgrade von 0,95 gespeichert werden können. Fachliche Wertebereiche und Ganzzahlvorgaben werden weiterhin unverändert im Backend geprüft.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.6 - 2026-11-15

### Features

- Keine.

### Bugfixes

- Betrieb ohne E-Auto mit leerer oder fehlender EOS-Fahrzeugressource ermöglichen. Neue Einrichtungen starten ohne vorgegebene Fahrzeugressource; Konfiguration und Laufzeit verlangen sie nur für konfigurierte Fahrzeuge. Ohne E-Auto keine Fahrzeugplanung, Ladezielabgleiche oder SoC-Veröffentlichung ausführen; die Speicherregelung bleibt unabhängig.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.5 - 2026-11-14

### Features

- Den zuletzt gewählten Zeitraum der Kostenauswertung (Tag, Monat oder Jahr) lokal im Browser merken und beim erneuten Öffnen wiederherstellen. Auch der Wechsel über Diagrammbalken wird gespeichert; ohne verfügbaren Browserspeicher bleibt die Bedienung möglich.

### Bugfixes

- Beim Speichern von Fahrzeugvorgaben die Bestätigung unveränderter Speichergrenzen und laufende Abgleiche erhalten. Ein neues Ladeziel löst keinen zusätzlichen Speicherabgleich aus; die erstmalige Übernahme und tatsächlich geänderte Grenzen werden weiterhin synchronisiert.
- Die Übertragung neuer Fahrzeugvorgaben und das Warten auf eine aktualisierte EOS-Fahrzeugplanung als eigenen Status anzeigen. Die bestehende Freigabe anhand des Plan-Erzeugungszeitpunkts bleibt erhalten; echte API-Fehler, Ersatzplan-Warnungen und fehlende Messwerte bleiben sichtbar. Wartezeiten und Wiederholungsintervalle dokumentieren.
- Fehlgeschlagene EOS-Abgleiche von Ladeziel, Fahrzeug- und Speichergrenzen mit Vorgang und Fehlerklasse im HA-Protokoll festhalten. Gleiche laufende Fehler nicht bei jedem Wiederholungsversuch erneut protokollieren; private Fehlermeldungen, Adressen und Konfigurationswerte ausschließen.
- Warnungen, Steuerungsstatus, Quellenbewertung, PV-Energiesummen, Bilanzzusammenführung, gewichtete Preise und Modusintervalle im Backend ermitteln. Das Panel stellt die gelieferten Werte und Meldungen dar; lokale Abfahrtsvorgaben in der Anlagenzeitzone auswerten und nicht existierende Sommerzeit-Uhrzeiten ablehnen.
- Alle Backend-Warnungen unabhängig vom geöffneten Panel mit gemeinsamen Kennungen, sicheren Fehlerursachen, HTTP-Status und begrenztem Aufrufpfad protokollieren. Ursachenwechsel und Behebungen festhalten, unveränderte Fehler deduplizieren und die letzten 50 Übergänge in Diagnosedaten bereitstellen. HTTP-Abrufzeiten bei DEBUG erfassen. Browserfehler ausschließlich lokal behandeln; keine Nachlieferung nach HA-Neustarts. Bereits gepufferte Meldungen alter Panels ohne Logeintrag verwerfen.
- Plugin-Lesefehler, intern abgefangene Teilfehler, unvollständige oder ungültige Rückgaben und fehlende Wallbox-Steuerdaten an der gemeinsamen Leseschnittstelle protokollieren, auch bei anderweitig ausgewählten HA-Messquellen. Plugin und Geräteposition, betroffene Messwerttypen, Fehlerklasse und gegebenenfalls Modbus-Registerkontext ausgeben; Nullwerte und abgewählte optionale Quellen erhalten. Native Konfigurationsdialoge und fehlgeschlagene Integrationseinrichtung mit sicheren Ursachen und Parameterbezeichnungen protokollieren; keine Werte, Adressen oder Zugangsdaten übernehmen.

- Alle drei Victron-Plugins gezielt auf Fehlerprotokollierung prüfen und ergänzen: fehlende HA-Entitäten, falsche Einheiten und veraltete Messungen unterscheiden; Fehler beim Ermitteln von Leistungsgrenzen, bei ESS-Prüfungen, Schreibbestätigungen und Gerätefreigaben mit Plugin, Vorgang und sicherem Register- bzw. Parameterkontext protokollieren. Steuerfehler erst nach erfolgreichem entsprechenden Vorgang auflösen; Konfigurationsfehler mit betroffenen Feldnamen kennzeichnen.

- Deye-Modbus, Generic-Speicher/-Wechselrichter/-Wallbox und Fronius über HA um konkrete Lese-, Konfigurations- und Steuerfehlerkontexte ergänzen. Deye-Registerfehler und abgelehnte Teilwerte sowie fehlgeschlagene Aktivierung und Rücksetzung getrennt erfassen. HA-Quellenursachen und feste Steuerparameter erhalten; Fronius-Wartefristen und noch unbestätigte Phasenumschaltungen korrekt im Fehlerverlauf berücksichtigen. Gültige Nullwerte und abgewählte optionale Quellen weiterhin akzeptieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.3 - 2026-11-13

### Features

- Keine.

### Bugfixes

- Lesefehler einzelner Anlagengeräte in den HA-Diagnosedaten ausgeben. Für Victron GX zusätzlich Phasenzahl, ausgewählte Messquellen, Steuerungsfreigabe und den fehlgeschlagenen Leseabschnitt mit Registerbereich und gegebenenfalls Modbus-Ausnahmecode erfassen. Gerätenamen, Adressen, Seriennummern, Messwerte und rohe Fehlermeldungen bleiben ausgeschlossen; erfolgreiche Abfragen löschen den Lesefehler. Die Ablehnung unvollständiger Messungen und die Steuerungsprüfungen bleiben erhalten.
- Fehlersuche für dreiphasige Victron-Anlagen mit Fronius am AC-Ausgang dokumentieren; die vorbelegte DC-PV-Quelle ist nur bei tatsächlich vorhandenen DC-Ladereglern geeignet.
- Dynamische Plugin-Felder und Auswahllisten für alle mitgelieferten Speicher-, Wechselrichter- und Wallbox-Plugins lokalisieren. Übersetzte Beschriftungen auch direkt im Formular mitsenden, damit der innere Dialog „Plugin-Einstellungen“ ohne eigene Übersetzungsauflösung lesbar bleibt; native HA-Übersetzungsschlüssel erhalten. Sprache aus dem HA-Dialogkontext übernehmen, ersatzweise die HA-Sprache und Englisch nutzen. Übersetzungsdateien ausschließlich im Executor laden. Gilt für Einrichtung, Gerätebearbeitung, Fahrzeug-/Wallbox-Dialoge und die bisherige Hardwarekonfiguration.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.2 - 2026-11-13

### Features

- Keine.

### Bugfixes

- EOS-Konfiguration mit Batterieprofilen (u. a. `0.3.0.dev2611122196862169`) neben der bisherigen flachen Struktur unterstützen. Kapazität und Lade-/Entladegrenzen in `profile_adjustment` zusammenführen; ausgewählte Profile, zusätzliche Anpassungen und andere Geräte erhalten. Berechnete `effective_*`- und Messschlüssel-Felder nicht in Schreibanfragen zurücksenden, auch beim Aktualisieren von Fahrzeug-Ladezielen.
- Ladegrenzen erst nach bestätigter Konfiguration und passenden aufgelösten Profilwerten freigeben. Nicht auflösbare Profile oder abweichende wirksame Leistungen bleiben Fehler. Für abwesende Fahrzeuge Ladefaktoren auf null setzen und Ziele entfernen, ohne die technische Profilspanne mit einer maximalen SoC-Grenze von null zu blockieren. Nicht darstellbare Null-Leistungsgrenzen im neuen Profilmodell vor dem Schreiben ablehnen.
- Kapazität und Wirkungsgrade für die Akkukostenschätzung aus aufgelösten EOS-Profilwerten lesen. Fehlende Werte bleiben unbekannt und werden nicht durch erfundene Nullwerte ersetzt. Einrichtung und Einschränkungen der neuen Struktur dokumentieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.1 - 2026-11-12

### Features

- Keine.

### Bugfixes

- HTTP-Clients für go-e HTTP API v2 und NRGkick Local erst beim ersten API-Zugriff im Executor erzeugen und anschließend wiederverwenden. Plugin-Konstruktion und Konfigurationsprüfung laden damit keine TLS-Zertifikate mehr im Home-Assistant-Eventloop, auch bei HTTP-Adressen. TLS-Prüfung, Redirect-Sperre und Proxy-Verzicht bleiben erhalten; fehlgeschlagene Initialisierungen werden als Gerätefehler behandelt und beim nächsten Zugriff erneut versucht.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.17.0 - 2026-11-12

### Features

- Direktes Speicher-Plugin „Victron GX direct Modbus TCP“ für Venus OS ab 3.50 hinzufügen. Akku-SoC, Spannung, Lade-/Entladeleistung, Netzanschluss, Hausverbrauch und ausgewählte AC-/DC-PV-Quellen ohne zusätzliche HA-Integration oder Sensoren lesen. Anlagen mit einer oder drei Phasen unterstützen; eine GX-Anlage als ein Gerät konfigurieren.
- Optionale ESS-Mode-2-Steuerung mit bestätigten DVCC-Ladestrom- und Entladeleistungsgrenzen sowie flüchtigem 32-Bit-Netzsollwert. SoC-/Leistungsgrenzen berücksichtigen, Dynamic ESS bzw. Inselbetrieb vor neuen Befehlen abweisen und explizite native Rückgabewerte nach Neustarts bestätigen. Standardmäßig lesend, erzwungene Einspeisung zusätzlich freigeben. Registerskalierungen, Einrichtung und Grenzen auf Deutsch und Englisch dokumentieren.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.16.0 - 2026-11-12

### Features

- Eigenes Speicher-Plugin „Victron GX (Home Assistant official)“ für die offizielle Home-Assistant-Integration hinzufügen. Messwerte und optionale ESS-Mode-2-Steuerung über auswählbare Entitäten; standardmäßig lesend. Gemeinsame Victron-Logik erhält bestätigte Befehle, SoC-/Leistungsgrenzen, Frischeprüfungen und explizite Rückgabewerte auch nach Neustarts. Die HACS-Auswahl bleibt unverändert verfügbar. Einrichtung und Wechsel zwischen den Integrationen dokumentiert.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.15.0 - 2026-11-12

### Features

- Speicher-Plugin „Victron Venus MQTT / HACS (Home Assistant)“ mit auswählbaren SoC-, DC-Leistungs-, Spannungs-, PV-, Netz- und Hausverbrauchsentitäten. Lesender Betrieb als Vorgabe; optionale ESS-Mode-2-Steuerung mit bestätigten Lade-/Entladegrenzen, Netzsollwert, SoC-Grenzen und expliziten nativen Rückgabewerten für Neustarts. Erzwungene Einspeisung separat freigeben. DC/AC-Wirkungsgrade konfigurierbar; Einrichtung und Grenzen auf Deutsch und Englisch dokumentiert.
- Direkt gemeldeten Hausverbrauch der gewählten Geräte-Netzquelle auch ohne vollständige AC-Einzelmessungen nutzen. Victron-SoC-Berichte bis 360 Sekunden akzeptieren, ohne Zeitstempel zu erneuern oder die Leistungsfristen anderer Plugins zu verändern.

### Bugfixes

- SoC- und Verteilungskontext beim Neutralisieren mehrerer Speicher erhalten, damit Plugins mit notwendigen SoC-Grenzen auch im gemeinsamen Speicherpool funktionieren.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.14.0 - 2026-11-12

### Features

- Verbrauchs- und Akkukostenschätzung über Messlücken und Neustarts fortsetzen. Letzten Messpunkt, gewichteten Akkupreis und gültige Speicherparameter gemeinsam mit dem Kostenbestand speichern. Lücken bis sechs Stunden zwischen Messpunkten interpolieren, geschätzte Bestände mit dem beobachteten SoC abgleichen und Haus, Wärmepumpe sowie Fahrzeuge mit derselben Akkubewertung versorgen.
- Interpolierte Energiemengen und angenäherte Kosten einschließlich Influx-Rekonstruktion mit „≈“ kennzeichnen. Bei längeren Ausfällen den Akkupreis erhalten und den Bestand am neuen SoC ausrichten, ohne tagelange Verbräuche aus Momentanwerten zu erfinden. Bestehende unbewertete Akkuanteile in Berichtskopien schätzen, ohne gespeicherte historische Kosten zu überschreiben.

### Bugfixes

- Messlücken und fehlende Akku-Leistungswerte löschen nicht mehr den bekannten Kostenbestand. Fehlenden Akku-Leistungsfluss bei vollständiger AC-Bilanz daraus ableiten; bei unzureichendem rechnerischem Bestand den zuletzt bewerteten Preis als Schätzung fortführen. Ohne jede Preisgrundlage bleiben Kosten unbekannt; echte Null- und Negativtarife bleiben gültig.
- Kleine bewertete Verbrauchsanteile erhalten ebenfalls einen Preis je kWh. Datenbankfehler rollen Kostenbestand und Messpunkt gemeinsam zurück, damit ein erneuter Versuch keine Energie doppelt zählt. Vorhandene Datenbankeinträge ohne Schätzfelder bleiben lesbar.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.13.0 - 2026-11-12

### Features

- Das Wettersymbol im Stromflussdiagramm öffnet eine Wetter-/PV-Vorhersage für die nächsten 24 Stunden. Oben stehen stündliche Wetterlage, Temperatur und Niederschlagsmenge aus Home Assistant, darunter die EOS-PV-Prognose mit Ertrag und Spitzenleistung. Beide Diagramme verwenden denselben Zeitraum und eine gemeinsame Auswahl per Maus, Touch oder Tastatur. Responsiver Dialog mit hellem/dunklem Design, Escape und Rückkehr des Tastaturfokus.
- Stündliche Prognosen derselben Wetterentität wie im Energiefluss über `weather.get_forecasts` abrufen und fünf Minuten zwischenspeichern. Wetterabfragen laufen unabhängig von der Gerätesteuerung. Fehlende Stunden, nicht unterstützte Quellen und Ausfälle bleiben sichtbar; der PV-Bereich bleibt unabhängig verfügbar. Teilweise PV-Prognosen kennzeichnen und Erträge nur aus vorhandenen, überlappungsfrei auf 24 Stunden begrenzten Intervallen berechnen.

### Bugfixes

- Das Wettermodul bei Bedarf mit der Version des laufenden Panels nachladen, wenn ein älteres zwischengespeichertes Startskript es noch nicht kennt. Lade- und Dialogfehler abfangen, damit ein Klick auf das Wettersymbol die Energieübersicht nicht ausblendet. JavaScript-Ausführungsfehler von fehlenden Dateien unterscheiden und technische Details ohne rohe Fehlertexte anzeigen.

### Breaking Changes

- Keine.

### Security

- Neue reine Leseaktion hinter der bestehenden Home-Assistant-Administratorprüfung; Wetterquelle ausschließlich aus der Integrationskonfiguration bestimmen. Anbieter-Rohfehler nicht an das Panel weitergeben; Quellenbezeichnungen als Text darstellen.

## 0.12.0 - 2026-11-12

### Features

- Unter „Inbetriebnahme → EOS-Verbindung“ alle konfigurierten Fahrzeuge mit Name und stabiler ID anzeigen und ihre individuellen EOS-Ressourcen bearbeiten. Die Zuordnung wird direkt in der bestehenden Geräteliste gespeichert; alle Fahrzeuge verwenden weiterhin eine gemeinsame EOS-Verbindung. Ohne Fahrzeugliste bleibt die bisherige Einzelzuordnung verfügbar. Deutsche und englische Einrichtungshinweise ergänzen.

### Bugfixes

- Bei einer Fahrzeugliste nicht länger die ungenutzte einzelne Fahrzeugressource prüfen oder als aktive Zuordnung anzeigen. Unvollständige, doppelte, ungültige und mit der Speicherressource kollidierende Zuordnungen ohne Teiländerungen ablehnen; Fahrzeugeinstellungen und Plugin-Konfiguration erhalten.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.11.0 - 2026-11-11

### Features

- Bis zu acht konfigurierte Fahrzeuge einzeln im Stromflussdiagramm mit Name, eigener Ladeleistung, fünf SoC-Balken und eigener Flusslinie darstellen. Ein Klick öffnet die jeweilige Fahrzeug-Detailseite. Die Diagrammhöhe passt sich der Anzahl sichtbarer Verbraucher an. Unterhalb der Übersicht zeigen eigene Modus-Kacheln für jedes Auto den aktuellen EOS-Modus und den nächsten geplanten Moduswechsel; Name und Detailverknüpfung bleiben erhalten.

### Bugfixes

- Auch bei genau einem Fahrzeug aus der Geräteliste dessen SoC im Diagramm anzeigen. Messwerte, gehaltene Anzeigen und Bezugsleistungen der Leistungsringe je Fahrzeug verwenden, statt sie aus der Flottensumme zu übernehmen.
- Nicht angeschlossene oder nicht verfügbare Fahrzeuge einzeln ausgrauen; Status nur im Tooltip und für Screenreader anzeigen, ohne Hinweismeldung im Diagrammknoten. Unbekannte Leistungen und SoC-Werte nicht durch Werte anderer Fahrzeuge ersetzen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.10.0 - 2026-11-11

### Features

- Neues Wallbox-Plugin „go-e Charger – lokale HTTP-API v2“ (`goe_http_v2`) für die direkte lokale Anbindung ohne zusätzliche HA-Mess- und Steuerentitäten. API-Version im auswählbaren Namen kennzeichnen; Ladestatus, Leistung und Strom-/Phasengrenzen aus gefilterten API-v2-Abfragen lesen und an EOS weitergeben. Gerätevariante, eingestellte Maximalstromgrenze, Typ-2-Kabel und 16-A-Adapter berücksichtigen.
- Bestätigte Ladestromvorgabe, Ladefreigabe und Pause sowie optional freigegebene 1-/3-Phasenumschaltung mit stromfreiem Zwischenzustand unterstützen. Nicht angeschlossenes Fahrzeug und nicht erreichbarer Charger deaktivieren den optionalen Ladepunkt, ohne unbekannte Leistungen als 0 zu melden.

### Bugfixes

- Keine.

### Breaking Changes

- Keine. go-e HTTP-API v1 und Cloud-API sind nicht Teil dieses zusätzlichen Plugins.

### Security

- Schreibbefehle auf `amp`, `frc` und `psm` begrenzen, API-Annahme und zurückgelesene Einstellungen prüfen. Vor dem Ladestart aktuelle Grenzen erneut lesen. Umleitungen und System-HTTP-Proxys deaktivieren; Rohantworten und Netzwerkadressen nicht in Fehlermeldungen ausgeben.

## 0.9.0 - 2026-11-11

### Features

- ESPHome Modbus Bridge von rosenrot00, Stand 2026.10.2, anhand von Protokoll und Quellcode als Gateway für das Deye-Plugin abgleichen. Anleitung und gepinntes ESP32-Beispiel mit RS485-Einstellungen, HA-Quell-IP-Freigabe und schrittweiser Inbetriebnahme ergänzen. Hardwaretest steht aus.
- Deye SUN-12K-SG04LP3-EU direkt über ein Modbus-TCP↔RTU-Gateway anbinden: SoC, Lade-/Entladeleistung, PV-Leistung, Netzanschlussleistung, AC-Leistung und nativen Hausverbrauch ohne zusätzliche HA-Sensorintegration lesen. Als Speicher oder ausschließlich lesenden Wechselrichter in der Geräteliste einrichten, auch gemeinsam mit Fronius und anderen Plugins.
- Optionalen Deye-Remote-Modus für kompatible Firmware mit bestätigten Leistungsvorgaben und 300-Sekunden-Watchdog unterstützen. Normale Eigenverbrauchsregelung, Entladesperre, Netzladung und ausdrücklich freigegebene Batterieeinspeisung berücksichtigen Geräte-/BMS-Stromgrenzen und frische individuelle SoC-Grenzen. Remote-Steuerung bleibt bei der Einrichtung zunächst ausgeschaltet.

### Bugfixes

- Keine.

### Breaking Changes

- Keine. Der Plugin-Vertrag erhält die optionale Kennzeichnung `uses_dispatch_context`, damit auch einzelne Speicher die aktuellen SoC-Grenzen und den Bedarf zur PV-Ladeunterstützung erhalten können.

### Security

- ESPHome-Gateway-Beispiel auf die eingetragene HA-Quell-IP begrenzen und WLAN-/OTA-Zugangsdaten über eine separate Secrets-Datei einbinden.
- Deye-Schreibzugriffe auf das geprüfte dreiphasige 12-kW-Niedervoltprofil und die Remote-Register begrenzen. Keine laufenden Schreibzugriffe auf Batterie-Grundeinstellungen oder Ladezeitpläne. Unbestätigte Vorgaben, fremde Remote-Steuerung und nicht unterstützte Firmware bleiben Fehler; reine PV-Plugins besitzen keine Schreibmethoden.

## 0.8.0 - 2026-11-11

### Features

- Unter Inbetriebnahme → Geräte alle bereits eingerichteten Speicher, Wechselrichter und Wallboxen mit ihrem Namen direkt als auswählbare Liste anzeigen. Neue Installationen starten ohne Geräte. „Gerät hinzufügen“ steht unter der Liste; bestehende Einträge öffnen ihre Bearbeitung und können dort mit Bestätigung entfernt werden.
- Allgemeine Geräteverwaltung mit Hinzufügen, Bearbeiten und Entfernen. Jeder Speicher und reine PV-Wechselrichter erhält ein eigenes Plugin mit eigenem Formular; Wallboxen sind über denselben Gerätedialog erreichbar und behalten die Plugin-Auswahl je Fahrzeug. Bestehende Fronius-Untergeräte werden beim Bearbeiten in eigenständige Geräte übernommen. Gemischte Speicher-Plugins, ein eigener Nur-Lese-Vertrag für PV-Wechselrichter sowie direkte Fronius- und generische HA-Wechselrichter werden unterstützt.
- Genau eine Gerätequelle für den gemeinsamen Netzzähler auswählen. PV-Leistung und vollständige AC-Hausbilanzen aus den Plugin-Messwerten bilden; vorhandene HA-Quellsensoren behalten Vorrang. Die Anzeige kennzeichnet die gemeinsame EOS-Speicherplanung bei mehreren Batterien als Näherung.
- Fronius-Modbus-Plugin um bis zu acht Wechselrichter mit eigenen IP-Adressen, Ports und Unit-IDs erweitern. Zusätzliche Geräte können reine PV-Wechselrichter oder weitere Batteriespeicher sein. PV-Leistung wird vollständig summiert; Hausverbrauch entsteht aus der gesamten AC-Leistung und genau einem gemeinsamen Netzanschlusszähler, dessen Gateway separat konfigurierbar ist.
- Mehrere Batterien als gemeinsame EOS-Speicherressource: kapazitätsgewichteter SoC, summierte Lade-/Entladeleistung und Verteilung des gemeinsamen Leistungsbudgets nach verfügbarem Energieinhalt beziehungsweise freier Kapazität. SoC-Grenzen gelten je Batterie; Richtungswechsel und geänderte Gerätesteuerungen werden vor einer neuen Verteilung neutralisiert. PV-Ladestart prüft die tatsächlich verfügbare Gruppenleistung vor der Fahrzeugfreigabe.
- Gesamtkapazität, konfigurierte Gesamtleistungsgrenzen und SoC-Grenzen der Speichergruppe mit Rückbestätigung an EOS übertragen. Die Kostenbilanz verwendet die konfigurierte Gesamtkapazität bereits vor der EOS-Bestätigung. Einstellungen zeigen Messwerte und Verfügbarkeit jedes Wechselrichters.

### Bugfixes

- Beschriftungen der Konfigurationsmenüs direkt mit der HA-Menüantwort ausgeben. Geräte-, Inbetriebnahme- und Fahrzeugmenüs zeigen damit auch ohne neu geladene Frontend-Übersetzungen lesbare Einträge; Deutsch und Englisch einschließlich Sprachrückfall bleiben unterstützt.

### Breaking Changes

- Keine. Bestehende Einzelwechselrichter-Konfigurationen bleiben gültig. Der Plugin-Vertrag wird um optionale Angaben für die Verteilung von Speicherbefehlen ergänzt.

### Security

- Reine PV-Geräte erhalten keine Schreibbefehle. Ungültige oder doppelte Gerätekonfigurationen werden ohne Netzwerkzugriff abgelehnt; unvollständige Messungen werden nicht als Nullleistung oder vollständige Anlagensumme ausgegeben.

## 0.7.4 - 2026-11-11

### Features

- Berechneten Durchschnittspreis in ct/kWh direkt bei den Kostensummen anzeigen: Tagesübersicht mit Gesamtsumme und Verbraucherkarten, Kosten-Kennzahl auf den Detailseiten sowie Diagramm-Hinweise je Zeitraum und Energiequelle. Quellentabellen behalten ihre eigene Preisspalte. Bei teilweise bekannten Kosten wird der Preis aus dem bewerteten Energieanteil geschätzt und mit ≈ gekennzeichnet; ohne bewertete Energiemenge oder Verbrauch bleibt er unbekannt. Bekannte Kostenteilsummen werden nicht als Kosten für die gesamte Energiemenge ausgegeben.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.7.3 - 2026-11-11

### Features

- Autosymbol in der Energieübersicht und den Fahrzeugkarten in Seitenansicht. Fünf vertikale SoC-Balken zeigen den Ladestand analog zum Speichersymbol in 20-%-Stufen; unbekannter SoC blendet die Balken aus und bleibt von 0 % unterscheidbar.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.7.2 - 2026-11-11

### Features

- Keine.

### Bugfixes

- Die Panel-Warnung „Daten oder Steuerung prüfen · Prognose“ erscheint erst nach fünf Minuten durchgehend fehlgeschlagenem EOS-Prognoseabruf. Eine erfolgreiche Antwort setzt die Frist zurück und entfernt die Warnung sofort. Kurzzeitige Ausfälle und die Startphase lösen die Meldung nicht mehr sofort aus.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.7.1 - 2026-11-11

### Features

- Keine.

### Bugfixes

- Keine SoC-Warnung bei einem vorhandenen, unveränderten Fahrzeug-Ladezustand. Die Warnung erscheint erst nach mehr als fünf Minuten durchgehend ohne gültigen Wert, verschwindet bei Wiederkehr sofort und wird je Fahrzeug getrennt ermittelt. Andere Messquellen behalten ihre bisherigen Altersprüfungen.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.7.0 - 2026-11-11

### Features

- Abschaltbarer, standardmäßig deaktivierter speichergestützter PV-Ladestart bei Überschuss unterhalb der minimalen Fahrzeugladeleistung. Speicher-Untergrenze (Standard 50 %), durchgängige Überschussdauer (Standard 60 s) und Überschuss-/Defizitschwelle (Standard 150 W) sind im Panel und als HA-Entitäten einstellbar. Start mit zwei Prozentpunkten SoC-Hysterese; die allgemeine Speicher-Untergrenze bleibt wirksam.
- Vor dem Ladestart bestätigte Sperre der Speicherladung und Freigabe der Eigenverbrauchsentladung. Die Regelung berücksichtigt ein- und dreiphasige Mindestleistung, verfügbare Entladeleistung und gemeinsame Netzleistungsreservierungen mehrerer Fahrzeuge. PV-Schwankungen während einer laufenden Ladung werden überbrückt: Stopp nach 60 Sekunden durchgehendem PV-Defizit ab der eingestellten Schwelle gegenüber allen übrigen Verbrauchern ohne dieses Auto. Erholung setzt die Stoppwartezeit zurück; Erreichen der SoC-Untergrenze und Sicherheitsfehler stoppen sofort.

### Bugfixes

- Gemeinsame Speicherregeln werden im Mehrfahrzeugbetrieb vor der Regelung an alle Fahrzeuge weitergereicht.

### Breaking Changes

- Keine. Ohne Aktivierung bleibt das bisherige PV-Startverhalten erhalten.

### Security

- Keine.

## 0.6.0 - 2026-11-11

### Features

- Neues Plugin `nrgkick_local` für die lokale NRGkick-Gen2-JSON-API ohne zusätzliche HA-Wallbox-Sensoren oder Steuerentitäten: Leistung, Status, Ladestrom und Gerätegrenzen direkt lesen; Laden pausieren/freigeben und Strom in 0,1-A-Schritten einstellen.
- Optional aktivierte Phasenumschaltung mit bestätigtem Ladestopp, zwei neuen Nullleistungsmessungen und Rückbestätigung der Phaseneinstellung. Hardware-/Adaptergrenzen werden zur Laufzeit berücksichtigt.
- Mehrere direkt angebundene NRGkicks mit gemeinsamer Leistungsreservierung und Erkennung doppelt konfigurierter Geräteadressen.
- Anschlussabhängige Phasenzahl und Ladeleistung aus Geräte-, Adapter- und Netzgrenzen lesen und mit der konfigurierten Stromgrenze als Leistungsgrenzen und Ladestufen an EOS übertragen; Änderungen werden separat rückbestätigt.
- Nicht erreichbare NRGkicks und nicht angeschlossene Fahrzeuge werden ausgegraut und aus der Fahrzeugplanung genommen. Speicher und erreichbare Fahrzeuge bleiben regelbar; unbestätigte Ladestopps bleiben sichtbar und fehlende Verbrauchsmessungen unbekannt. Wiederverbinden stellt die aktuellen Ladegrenzen und den konfigurierten Zeitplan wieder her.

### Bugfixes

- Keine.

### Breaking Changes

- Keine. Das bisherige Plugin `nrgkick` für HA-Entitäten bleibt verfügbar.

### Security

- Optionale Basic-Auth-Anmeldung mit Passwort aus einer HA-Prozess-Umgebungsvariable; keine Passwörter in Plugin-Parametern. Keine HTTP-Weiterleitungen oder Umgebungs-Proxys, begrenzte Antworten und Zeitüberschreitungen sowie bereinigte Fehlermeldungen. Schreibbefehle benötigen ein separates Rücklesen.

## 0.5.0 - 2026-11-11

### Features

- PV-Leistung und gesamter Hausverbrauch ebenfalls über `fronius_modbus`: PV aus den PV-Kanälen, Hausverbrauch aus AC-Wechselrichterleistung und Netzanschlussleistung. Die drei Sensorfelder für PV, Hausverbrauch und Netz können gemeinsam leer bleiben; fehlende Teilwerte bleiben unbekannt.
- Netzanschlussleistung über den Fronius-Smart-Meter-Gateway des GEN24, mit konfigurierbarer Unit-ID und Integer-/Float-SunSpec-Zählermodellen. Optionale Quellsensoren haben Vorrang vor deklarierten Plugin-Messwerten; fehlende Konfiguration und vorübergehend ungültige Quellen werden im Panel getrennt angezeigt. Gemeinsame Netzleistungsreservierung mehrerer Fahrzeuge nutzt dieselbe Quellenwahl.
- Eigenes Speicher-Plugin `fronius_modbus` für direkte Fronius-GEN24-Steuerung über Modbus TCP/SunSpec 124: Lade-/Entladelimits, Entladesperre, erzwungene Ladung und optional Netzentladung sowie Rückgabe an die Automatik. SoC und DC-Lade-/Entladeleistung werden aus SunSpec 124/160 direkt gelesen; zusätzliche HA-Speichersensoren und Steuerentitäten entfallen.
- Automatische SunSpec-Modellerkennung für int+SF und float sowie skalierte, atomar geschriebene Leistungsfenster mit Register-Rückbestätigung und 300 Sekunden Gültigkeit.

### Bugfixes

- Geleerte Quellsensor-Auswahlfelder übernehmen beim Speichern nicht erneut die alten Sensor-IDs; vorhandene Werte werden als löschbare Vorschläge angezeigt.

### Breaking Changes

- Keine. Das bisherige Plugin `fronius` bleibt unverändert verfügbar.

### Security

- Modbus-Antworten werden auf Transaktion, Protokoll, Unit-ID, Funktion und Länge geprüft; fehlende Bestätigungen brechen die Steuerung ab. Geräteerkennung und Parameterprüfung erfolgen vor Steuerbefehlen, Netzentladung benötigt eine zusätzliche Plugin-Freigabe. Modbus TCP bleibt ein unverschlüsseltes lokales Protokoll ohne Authentifizierung.

## 0.4.0 - 2026-11-11

### Features

- Anfänglicher Akkuinhalt ohne Anschaffungspreis wird als PV-Ladung zur Einspeisevergütung bzw. zum manuellen PV-Kostenansatz einschließlich Ladeverlusten geschätzt. Unbekannter Restbestand bestehender Installationen wird einmalig bewertet, bekannte Kosten und vergangene Auswertungen bleiben erhalten.
- PV-Tagesprognosen werden zentral im Backend berechnet, einschließlich lokaler Tagesgrenzen und Zeitumstellung.
- Optional kann das InfluxDB-Passwort aus einer Umgebungsvariable des Home-Assistant-Prozesses bezogen werden.

### Bugfixes

- Veraltete oder ungültig datierte Akkumesswerte werden nicht als aktuelle Werte für die Steuerung verwendet.
- Langsame InfluxDB-Historienabfragen blockieren keine Steuerungsänderungen mehr.
- EOS-Abfragen für Einspeisetarif und Akku-Kostenparameter blockieren die Steuerung nicht mehr; bei zwischenzeitlich geänderten Kosteneinstellungen werden veraltete Antworten verworfen.
- EOS-Plan und Prognose werden unabhängig vom Steuerungslauf abgerufen; geplante Stopps und die zeitlich begrenzte Nutzung des letzten gültigen Plans bleiben wirksam.
- Akku-SoC-Grenzen werden im Hintergrund an EOS übertragen. Zwischenzeitlich geänderte Grenzen bleiben unbestätigt und werden anschließend erneut übertragen.
- E-Auto-Ladeziele werden pro Fahrzeug im Hintergrund übertragen. Überholte Bestätigungen geben keine planbasierte Ladung frei; Änderungen und deaktivierte Planungen werden erneut an EOS gesendet.
- Parallele Konfigurationsänderungen derselben EOS-Instanz aus der Integration werden serialisiert, damit sich Geräteänderungen nicht gegenseitig überschreiben.
- Ein bereits gespeichertes InfluxDB-Passwort wird nicht als Vorgabe im Konfigurationsformular ausgegeben.

### Breaking Changes

- Hardware-Plugin-API 2: Drittanbieter-Plugins müssen die API-Version aktualisieren; Akkutreiber müssen die Zeitstempel ihrer einzelnen Messwerte liefern. Siehe PLUGINS.md.

### Security

- Der Hardwareadapter beschränkt Pluginzugriffe auf die zugeordneten Entitäten. Plugins bleiben vertrauenswürdiger Python-Code und laufen im Home-Assistant-Prozess.
- Für passwortgeschützte InfluxDB-Verbindungen über HTTP wird eine Warnung ausgegeben. Eine durch eine neuere Option überholte Passwortkopie wird bei der Einrichtung entfernt.

## 0.3.3 - 2026-11-11

### Features

- Repositoryweite Agent-Anweisungen für vollständige Pull Requests mit Release-Metadaten, Kompatibilitätsprüfung und Tests ergänzt, insbesondere für die Nachbearbeitung von Dependabot-Updates.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- `github/codeql-action/upload-sarif` für die Veröffentlichung der Sicherheitsberichte in GitHub Code scanning von Commit `5895b2c9be147bc7f1c75ce72c5cb577febb1907` auf `33d7b85da1a04171e211befe2c739303b9a4c066` aktualisiert.

## 0.3.2 - 2026-11-10

### Features

- Keine neuen Funktionen der Energieverwaltung.

### Bugfixes

- CI-Push-Prüfungen laufen auch für `bugfix/**`-Branches.

### Breaking Changes

- Keine.

### Security

- Bandit, pip-audit und Trivy veröffentlichen ihre Findings als SARIF in GitHub Code scanning.
- Secret-Inhalte und Codeausschnitte werden nicht in die Security-Berichte übernommen.
- Berichte werden auch bei Findings übertragen; Scanner- und Uploadfehler blockieren weiterhin die Pflichtprüfung.

## 0.3.1 - 2026-11-10

### Features

- Keine neuen Funktionen.

### Bugfixes

- Beträge unter einem Cent werden mit bis zu vier Euro-Nachkommastellen dargestellt, damit kleine PV-Anteile nicht wie kostenlose Energie wirken.
- Kostenaufteilung unterscheidet Gesamtbetrag in Euro und Preis pro kWh; unvollständige Kosten werden ausdrücklich als bekannter Anteil gekennzeichnet. Tageskosten ohne bekannte Anschaffungspreise erscheinen als unbekannt.
- Screenshot-Simulation nutzt 8,2 ct/kWh PV-Kosten und eine nachvollziehbare Netzladungsbewertung des anfänglichen Akkuinhalts.

### Breaking Changes

- Keine.

### Security

- Keine sicherheitsrelevanten Änderungen.

## 0.3.0 - 2026-11-10

### Features

- Eigenes EOS-Logo als themeabhängiges Home-Assistant-Seitenleistensymbol, global ohne vorheriges Öffnen des Panels geladen.

### Bugfixes

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine sicherheitsrelevanten Änderungen.

## 0.2.0

### Features

- Aktuelles Wettersymbol und Temperatur im Energieflussdiagramm mit optional auswählbarer Home-Assistant-Wetterquelle.

- Lokales Integrationslogo für Home Assistant Geräte & Dienste, mit transparenten hellen und dunklen PNG-Varianten in normaler und doppelter Auflösung.

- JavaScript-Tests im nativen VS-Code-Test-Explorer über node:test runner; Workspace-Empfehlung, begrenzte Test-Erkennung und ausführbare JavaScript-Testaufgabe.

- Eigenständiges SVG-Logo mit türkisem Energiering, zentralem E und Solar-Akzent im Kopfbereich und im klickbaren Zentrum des Energieflussdiagramms.

- Lineare Leistungsringe im Uhrzeigersinn für PV, Akku und Fahrzeuge; optionaler Wärmepumpenring über Prozent-/Faktor-Entität und konfigurierbare PV-Bezugsleistung.

- Versionierte, zur Laufzeit geprüfte Hardware-Interfaces mit Plugin-Namen, Fähigkeiten und dynamischer Erkennung im Plugin-Ordner; Fronius/NRGkick ausgelagert.
- Generische HA-Wallbox-/Speicher-Plugins für Sensoren, native Steuerentitäten und Helfer; zentrale Sanitiser-Grenze und Berücksichtigung fehlender Phasenumschaltung.
- Plugin-gesteuerte Konfigurationsfelder nach der Auswahl; wiederholbarer Hinzufügen-Ablauf für mehrere Wallboxen/Fahrzeuge.

- Tagesverbrauch und Energiekosten in der Übersicht; eigene Tag-/Monats-/Jahresauswertungen für Haus, Wärmepumpe und Fahrzeuge mit Quellenaufteilung, dauerhafter Bilanz und gekennzeichneter Influx-Rekonstruktion.
- Gewichteter Akku-Kostenbestand für gemischte PV-/Netzladung, einstellbarer PV-Kostenansatz sowie Lade-/Entladewirkungsgrad und Kapazität aus EOS oder manuellen Einstellungen.

- Proportionaler SoC-Balken im Autosymbol und in den individuellen Fahrzeugkarten; kein gemeinsamer SoC für mehrere Autos.

- Wärmepumpensymbol als größere SVG-Wärmelinien; Batterie mit fünf SoC-Füllbalken und roter Warnfarbe an der eingestellten SoC-Untergrenze.

- Konfigurierbarer Anzeigepuffer für letzte gültige Sensorwerte (Standard 15 Minuten), ohne veraltete Werte an Regelung oder Historie weiterzugeben.

- Bis zu acht Fahrzeug-/Wallbox-Paare mit eigener Planung, SoC-Verarbeitung, nativen Sensoren und gemeinsamer Reservierung von PV- und Netzanschlussleistung.

- E-Auto und Wärmepumpe optional; neue Einrichtungen ohne diese Verbraucher, ausgeblendete Stromflussknoten und passende Hausverbrauchsberechnung.

- PV-Detailansicht mit Tageserträgen in kWh für heute, morgen und übermorgen sowie Kennzeichnung unvollständiger Prognosen.

- Werteanzeigen per Maus, Touch und Tastatur; PV-Historie und Prognose in Speicher- und Autodiagrammen; gemeinsame Energieflussübersicht über die Mitte des Stromflussbilds.

- Eigene Batterie- und Auto-Symbole im Stromfluss sowie konfigurierbarer Fahrzeugname mit Standard E-Auto, auch für Detailseite, Zeitlinie und Fahrzeugsensoren.

- Steuerfreigabe bleibt über HA-Neustarts und Integrations-Reloads erhalten; Wiederaufnahme wartet auf gültige Eingangsdaten und EOS-Plan, während bewusstes Ausschalten und Regelfehler dauerhaft deaktivieren.

- Mindest- und Maximal-SoC des Hausspeichers als Alltagseinstellungen und native Zahlenentitäten; bestätigte EOS-Übergabe, persistente Wiederholungsversuche und identische lokale Regelgrenzen.

- Animierte Stromfluss-Punkte skalieren ihre Dicke und Länge mit der Leistung auf einer gemeinsamen, begrenzten Skala.

- Installation als HACS-Custom-Integration mit geführter Einrichtung in Home Assistant.
- Native Sensoren, Schalter, Ziel-SoCs, Regelparameter und Abfahrtsplanung.
- Eigenes Seitenleisten-Panel mit vorhandener Stromflussgrafik und Detailseiten.
- Inbetriebnahme-Optionen nach EOS-Verbindung, Sensoren, Hardware, Grenzen und Verlauf gegliedert.
- Native HA-Sprachdateien und Diagnosen ohne Zugangsdaten oder Haushaltsverlauf.
- Tests gegen Home Assistant 2026.11 für Lebenszyklus, Dienste, Einstellungen und authentifizierte Oberfläche.

### Bugfixes

- Deaktivierte Fahrzeugplanung entfernt EOS-Ladeziele auch nach einem Neustart ohne Fahrzeug-SoC; beide Terminformen werden gelöscht und die Abschaltung bestätigt.

- Einheitliche Inhaltsversion für Panel, HTML, JavaScript und CSS verhindert gemischte UI-Dateien nach Updates; aussagekräftige Meldungen für Sprach-, Verbindungs-, Datei- und Darstellungsfehler mit erneutem Ladeversuch und technischen Details.

- PV-Kosten standardmäßig aus der zur Laufzeit gelesenen EOS-Einspeisevergütung statt dem bisherigen Nullwert; manuelle Vorgabe und zeitabhängige Tarifintervalle bleiben berücksichtigt.

- Laufende Fahrzeugladung übernimmt geänderte EOS-Leistungsvorgaben auch ohne erneute Wallbox-Leistungsmeldung; die Messwert-Wartebedingung bleibt auf die reine PV-Nachregelung beschränkt.

- Fünf Minuten Überbrückung für ausgefallene oder unvollständige EOS-Pläne pro Fahrzeug; keine Fristverlängerung durch wiederholte Fehler. HA-Messwerte werden gegen den Zeitpunkt des eingelesenen Zustands statt gegen den Zeitpunkt vor einem langsamen EOS-Abruf geprüft.

- Allgemeine zeitliche Anzeigeausrichtung durch gezielte, auf 30 Sekunden begrenzte Verzögerung bei erwarteter Autoladung ersetzt; bewährte Regler-Warteprüfung bleibt erhalten.

- Asynchrone Netz-/Wallboxmeldungen: zeitlich abgeglichenes Stromflussbild und Prüfung neuer Messungen vor Phasen-, Strom- und PV-Stoppentscheidungen; begrenzte Wartefrist mit Pause bei ausbleibenden Meldungen.

- Fronius wartet bei vorübergehend nicht verfügbaren Leistungsentitäten bis zu 45 Sekunden über mehrere Polls; Freigabe bleibt erhalten, fehlende Bestätigungen geschriebener Sollwerte bleiben Fehler.

- Steuerfehler bleiben im Lesemodus diagnostizierbar; Regelschritt und betroffene Entität bei ausbleibender Bestätigung sowie vollständiger Stacktrace im HA-Log ergänzt.

- Steuerfreigabe wartet auch nach manuellem Aktivieren auf bereite Eingangsdaten und EOS-Plan; unvollständige EOS-Pläne werden als temporärer Abruffehler behandelt und löschen keine Freigabe.

- EOS-Modus- und Wallbox-Statussensoren bleiben Textsensoren; Sprachpakete werden ohne blockierenden Dateizugriff im HA-Eventloop geladen.

- HACS prüft Feature-Branch-Lizenzen lokal, während GitHub-Metadaten auf main validiert werden; Einrichtung von Beschreibung und Topics ergänzt und Energie-Kategorie im Manifest hinterlegt.

- Letzte gültige Wärmepumpenleistung bleibt mit Altersangabe in der Übersicht sichtbar; daraus geschätzter Hausverbrauch ist gekennzeichnet und wird nicht als frischer Regel- oder Verlaufswert verwendet.

- Frisch erneut gemeldete unveränderte Sensorwerte bleiben gültig; HA-Meldezeiten werden ohne veralteten Serialisierungscache gelesen. Speicher- und Hausleistungen bleiben dadurch auch bei inaktiven Verbrauchern sichtbar.

- Seitenleisten-Panel nutzt die volle Fensterhöhe und verfügbare Breite; kein Rückfall auf die iFrame-Standardhöhe.

- Gerätebefehle und Zustandsbestätigungen verwenden direkt die lokale HA-Dienst- und Zustandsverwaltung.
- Entfallene Altregler-Prüfung: vorhandene frühere Helper oder Automationen blockieren die neue Regelung nicht.
- Polling, Einstellungsänderungen und Stoppen werden serialisiert; blockierende Arbeit läuft im Executor.
- Unbestätigte Gerätefreigaben bleiben sichtbar und erneut versuchbar.

### Breaking Changes

- Eigenständiges Add-on, Supervisor-Zugriff, Ingress-Webserver und Docker-Auslieferung entfallen.
- Home Assistant ab 2026.11.0 ist erforderlich; die Entwicklung benötigt Python ab 3.14.2.
- EOS selbst bleibt als separater Dienst bestehen.
- Add-on-Optionen im Integrationsdialog erneut eintragen; native Entitäten besitzen eigene Registry-IDs.
- Lokale Verlaufs- und Alltagsdateien liegen nun unter .storage/eos_energiezentrale/<config-entry-id>.

### Security

- Panelzugriff und Paneländerungen über authentifizierte HA-WebSockets, ausschließlich für Administratoren.
- Kein eigener HTTP-Port und keine Supervisor-/HA-Zugriffstokens im Browser oder in der Integration.
- Herkunfts- und Fensterprüfung für die Panel-Kommunikation; keine beliebigen Serviceaufrufe.
- Bandit, pip-audit, Trivy-Geheimnisscan, hassfest und HACS-Validierung in der Pipeline.

## 0.1.3

### Features

- Automatische GitHub-Releases nach erfolgreichem Container-Publish auf main.
- Versionsgebundene Release-Notizen mit Features, Bugfixes, Breaking Changes und Security.
- CI-Prüfungen für Feature- und Bugfix-Branches, Pull Requests nach main und main.
- Containerbau für amd64 und arm64 sowie versionierte Image-Tags.
- Importierbarer main-Regelsatz und Skript für die Aktivierung des Branchschutzes.
- Tägliche Dependabot-Prüfungen für Docker, GitHub Actions und Entwicklungsabhängigkeiten.
- Zusätzliche fachliche Fehler- und Schnittstellentests für HTTP-Antworten, Gerätebestätigungen, Geräterückgabe und Releases.
- Beitragsleitfaden und Apache License 2.0 einschließlich Urheberhinweisen. Private und kommerzielle Nutzung sind unter den Lizenzbedingungen erlaubt.

### Bugfixes

- Fronius wartet bei vorübergehend nicht verfügbaren Leistungsentitäten bis zu 45 Sekunden über mehrere Polls; Freigabe bleibt erhalten, fehlende Bestätigungen geschriebener Sollwerte bleiben Fehler.

- Steuerfehler bleiben im Lesemodus diagnostizierbar; Regelschritt und betroffene Entität bei ausbleibender Bestätigung sowie vollständiger Stacktrace im HA-Log ergänzt.

- Steuerfreigabe wartet auch nach manuellem Aktivieren auf bereite Eingangsdaten und EOS-Plan; unvollständige EOS-Pläne werden als temporärer Abruffehler behandelt und löschen keine Freigabe.

- EOS-Modus- und Wallbox-Statussensoren bleiben Textsensoren; Sprachpakete werden ohne blockierenden Dateizugriff im HA-Eventloop geladen.

- Keine.

### Breaking Changes

- Keine.

### Security

- Bandit, pip-audit und Trivy prüfen Quellcode, Abhängigkeiten, Geheimnisse und Container in der CI.
- Nicht benötigtes pip einschließlich seiner gebündelten Abhängigkeiten aus dem Laufzeit-Image entfernt; die CI prüft weiterhin den vollständigen Container und dessen Laufzeitimporte.

## 0.1.2

### Features

- Fachliche Regressionstests für Ladeziele, Messwertalter, Phasenwechsel, Speicherfreigabe, Persistenz und Ingress-Grenzen.

### Bugfixes

- Fronius wartet bei vorübergehend nicht verfügbaren Leistungsentitäten bis zu 45 Sekunden über mehrere Polls; Freigabe bleibt erhalten, fehlende Bestätigungen geschriebener Sollwerte bleiben Fehler.

- Steuerfehler bleiben im Lesemodus diagnostizierbar; Regelschritt und betroffene Entität bei ausbleibender Bestätigung sowie vollständiger Stacktrace im HA-Log ergänzt.

- Steuerfreigabe wartet auch nach manuellem Aktivieren auf bereite Eingangsdaten und EOS-Plan; unvollständige EOS-Pläne werden als temporärer Abruffehler behandelt und löschen keine Freigabe.

- EOS-Modus- und Wallbox-Statussensoren bleiben Textsensoren; Sprachpakete werden ohne blockierenden Dateizugriff im HA-Eventloop geladen.

- Die Regelung bleibt nach einer fehlgeschlagenen Geräterückgabe deaktiviert. Eine ausstehende Rückgabe kann erneut versucht werden.
- Vor dem NRGkick-Phasenwechsel werden zwei frische Nullleistungsmessungen nach dem Abschaltbefehl verlangt.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.1.1

### Features

- Sprachpakete für Deutsch und Englisch.
- Automatische Übernahme der Home-Assistant-Sprache mit Englisch als Rückfall.
- Sprachauswahl in der Add-on-Konfiguration.

### Bugfixes

- Fronius wartet bei vorübergehend nicht verfügbaren Leistungsentitäten bis zu 45 Sekunden über mehrere Polls; Freigabe bleibt erhalten, fehlende Bestätigungen geschriebener Sollwerte bleiben Fehler.

- Steuerfehler bleiben im Lesemodus diagnostizierbar; Regelschritt und betroffene Entität bei ausbleibender Bestätigung sowie vollständiger Stacktrace im HA-Log ergänzt.

- Steuerfreigabe wartet auch nach manuellem Aktivieren auf bereite Eingangsdaten und EOS-Plan; unvollständige EOS-Pläne werden als temporärer Abruffehler behandelt und löschen keine Freigabe.

- EOS-Modus- und Wallbox-Statussensoren bleiben Textsensoren; Sprachpakete werden ohne blockierenden Dateizugriff im HA-Eventloop geladen.

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.

## 0.1.0

### Features

- Erste Energiezentrale mit animiertem Stromfluss und Detailseiten für PV, Netz, Haus, Speicher, Fahrzeug und Wärmepumpe.
- EOS-Planabruf, Leistungs- und SoC-Prognosen sowie Moduszeitleisten.
- Generische Speicher- und Wallbox-Schnittstellen mit Fronius- und NRGkick-Treibern.
- PV-Überschussregelung, Ladeziele, Phasenwahl und SoC-Schätzung.
- InfluxDB-Verlauf und lokaler Verlauf ab App-Start.
- Lesemodus, explizite Steuerungsübernahme und über Ingress erreichbare Oberfläche.

### Bugfixes

- Fronius wartet bei vorübergehend nicht verfügbaren Leistungsentitäten bis zu 45 Sekunden über mehrere Polls; Freigabe bleibt erhalten, fehlende Bestätigungen geschriebener Sollwerte bleiben Fehler.

- Steuerfehler bleiben im Lesemodus diagnostizierbar; Regelschritt und betroffene Entität bei ausbleibender Bestätigung sowie vollständiger Stacktrace im HA-Log ergänzt.

- Steuerfreigabe wartet auch nach manuellem Aktivieren auf bereite Eingangsdaten und EOS-Plan; unvollständige EOS-Pläne werden als temporärer Abruffehler behandelt und löschen keine Freigabe.

- EOS-Modus- und Wallbox-Statussensoren bleiben Textsensoren; Sprachpakete werden ohne blockierenden Dateizugriff im HA-Eventloop geladen.

- Keine.

### Breaking Changes

- Keine.

### Security

- Keine.
