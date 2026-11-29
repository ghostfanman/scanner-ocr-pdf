# Scanner mit E-Rechnung

Start: `bash start.sh`. Der Starter verwendet `scanner_ocr_improved.py`.
Die bisherige Datei `scanner_ocr.py` bleibt als ältere Fassung erhalten.

Die Oberfläche trennt Scan, Datei, Geräte und PDF-Infos. Vorschau, Scannen,
ADF, Schnellscan, PDF speichern, E-Rechnung, Datei öffnen und Abbrechen bleiben
unten links erreichbar.
Die Spalten lassen sich verschieben. Gerätenamen und Speicherordner können
vollständig gelesen werden. Auf einem 4K-Monitor startet die Oberfläche
automatisch mit mindestens 200 Prozent, sofern die Bildschirmhöhe ausreicht.
Oben bei „Oberfläche“ lässt sich die Größe von 100 bis 250 Prozent einstellen.
Schrift, Schaltflächen, Abstände und Seitenvorschauen werden zusammen angepasst.
Die Auswahl wird beim Beenden gespeichert. Auf kleineren Bildschirmen begrenzt
das Programm die Vergrößerung, damit die Bedienelemente erreichbar bleiben.

## Scannen und Seiten bearbeiten

### Scanbereich

„Vorschau“ liest das Flachbett mit 100 dpi. Ein mit der Maus gezogener Bereich
auf der Vorschau ist der Scanbereich. Er gilt für alle folgenden Scans, bis
„Ganze Seite“ im Tab „Scan“ gewählt oder eine neue Vorschau geladen wird. Der
Tab zeigt den aktuellen Bereich in Millimetern. Eine gedrehte Vorschau wird auf
die Lage des Scannerglases zurückgerechnet.

Eine Auswahl auf einer gescannten Seite ändert den Scanbereich nicht. Sie dient
zum Zuschneiden dieser Seite.

### Seiten

Die rechte Spalte zeigt alle Seiten. Die markierte Seite lässt sich mit ▲ und ▼
verschieben und mit „Seite entfernen“ löschen. „Datei öffnen“ übernimmt Bilder
(PNG, JPEG, TIFF, BMP, WebP) und PDF-Dateien als Seiten. Die Originaldateien
bleiben unverändert. Bilder ohne brauchbare Auflösung werden auf A4 gelegt.

Drehen und Zuschneiden ändern die Seite selbst und landen so im PDF. Schwärzen,
Radieren, Markieren und Text wandern beim Drehen und Zuschneiden mit. „Undo“
nimmt zuerst Markierungen und die Auswahl zurück, danach bis zu fünf Dreh- und
Zuschnittschritte je Seite.

„T+ Text“ setzt Text auf die Seite: auf das Bild klicken, tippen oder kopierten
Text mit Strg+V einfügen. Zeilenumbrüche, Leerzeilen und Einrückungen bleiben
erhalten, Tabulatoren werden zu vier Leerzeichen. Zeilen, die über den rechten
Seitenrand reichen würden, bricht das Programm an Wortgrenzen um. Enter
übernimmt den Text, Umschalt+Enter beginnt eine neue Zeile, Esc verwirft die
Eingabe. Schriftgröße und Farbe gelten für den ganzen Textblock. Fett, kursiv
und andere Auszeichnungen aus der Quelle werden nicht übernommen.

„🖼 Bild +“ legt eine Bilddatei (PNG, JPEG, TIFF, BMP, WebP, GIF) auf die
gewählte Seite, zum Beispiel eine Unterschrift, einen Stempel oder ein Logo.
Transparente Flächen bleiben durchsichtig. Das Bild erscheint in der Mitte des
sichtbaren Ausschnitts und ist sofort ausgewählt: Ziehen verschiebt es, die
vier Eckgriffe verkleinern oder vergrößern es im festen Seitenverhältnis, Entf
löscht es. „⤡ Bild anpassen“ schaltet später wieder in diesen Modus, ein Klick
wählt dann das gewünschte Bild. Farbige Bilder machen eine Graustufenseite im
PDF farbig. Die Originaldatei bleibt unverändert.

Die Auswahl lässt sich an Rand und Ecken ändern und im Inneren verschieben. Das
Mausrad zoomt auf die Stelle unter dem Mauszeiger. Mit gedrückter mittlerer oder
rechter Maustaste verschiebt man das vergrößerte Bild.

### Scan-Optionen

- S/W scannt in Graustufen und rechnet die Seite danach in Schwarzweiß um.
  Viele Netzwerkscanner bieten keinen eigenen S/W-Modus an.
- „Automatisch verbessern“ wendet Autokontrast und leichtes Schärfen an.
  Helligkeit, Kontrast und Verbesserung gelten für neue Scans.
- „Leere Seiten beim ADF-Scan weglassen“ überspringt Seiten ohne Inhalt, zum
  Beispiel leere Rückseiten.
- „ADF scannen“ verwendet Duplex, wenn Duplex als Einzug gewählt ist. Ist beim
  Mehrseitenscan eine Seitenzahl gesetzt, zieht der ADF höchstens die noch
  fehlenden Seiten ein.
- „Abbrechen“ oder Esc beendet einen laufenden Scan, die Texterkennung oder das
  Öffnen von Dateien. Bereits eingezogene ADF-Seiten bleiben erhalten.

### PDF

„PDF speichern“ erkennt den Text mehrerer Seiten gleichzeitig und fügt die
Seiten verlustfrei zusammen. Die Zieldatei entsteht erst, wenn alle Schritte
gelungen sind. Im Tab „Datei“ stehen dazu:

| Dateigröße | Wirkung |
| --- | --- |
| Original | Bilder bleiben verlustfrei |
| Hoch | Ghostscript rechnet auf 300 dpi herunter |
| Mittel | 150 dpi |
| Klein | 72 dpi |

Der erkannte Text bleibt in allen Stufen durchsuchbar. Auf Wunsch liegt er
zusätzlich als `.txt` neben dem PDF, und die Seitenliste wird nach dem
Speichern geleert.

„Schnellscan als PDF“ scannt eine Seite und speichert genau diese Seite unter
dem Präfix im Speicherordner. Vorhandene Dateien erhalten einen nummerierten
Zusatz. Bereits gesammelte Seiten kommen nicht in dieses PDF.

Das Präfix übernimmt automatisch das gewählte Scan-Datum, beim Programmstart
das heutige. Ein vorhandenes Datum im Präfix wird ersetzt, eigener Text bleibt
dahinter stehen (zum Beispiel `2026-11-15 Miete`). Wer das Datum im Feld von
Hand löscht, speichert ohne Datum, bis ein neues Datum gewählt wird.

### Tastenkürzel

| Taste | Wirkung |
| --- | --- |
| Strg+Z | Rückgängig |
| Strg+S | PDF speichern |
| Strg+O | Datei öffnen |
| Strg+Plus, Strg+Minus, Strg+0 | Zoom, Ansicht einpassen |
| Bild auf, Bild ab | Seite wechseln |
| Entf | Markierte Seite entfernen |
| Esc | Vorgang abbrechen, sonst Werkzeug oder Auswahl aufheben |

Die Kürzel greifen nicht, solange der Cursor in einem Eingabefeld steht.

Beim Beenden fragt das Programm nach, wenn Seiten noch nicht als PDF
gespeichert sind. Arbeitsdateien liegen in einem eigenen temporären Ordner und
werden beim Beenden gelöscht.

## E-Rechnung erstellen

1. Bei Bedarf die Papierrechnung scannen. Im Tab „Datei“ den Ausgabeordner wählen.
2. „E-Rechnung“ anklicken. Die mitgelieferte lokale Fassung von
   [Invoice Kit](https://github.com/ghostfanman/invoice-kit) öffnet sich im Browser.
3. „Scanvorlage und OCR-Text anzeigen“ aufklappen. „OCR-Text lesen“ liest die
   gescannten Seiten. Über „Vorlage aktualisieren“ werden weitere Scans angezeigt.
4. Absender, Empfänger, Rechnungsnummer, Datum, Positionen und Zahlungsdaten
   erfassen. Bereits vorhandene Invoice-Kit-Entwürfe lassen sich als JSON laden.
   Bei Behörden die vom Empfänger vorgegebene Leitweg-ID eintragen.
5. Angaben und Beträge mit dem Original abgleichen und die Prüfbestätigung setzen.
6. „XRechnung-XML prüfen und speichern“ oder „ZUGFeRD-PDF prüfen und speichern“ wählen.

Ohne Scan kannst du eine eigene Rechnung erfassen. Das Rechnungs-PDF entsteht
aus den eingegebenen Daten und enthält die dazugehörige XML. Der Originalscan
wird als Vorlage angezeigt und bleibt separat erhalten. OCR trägt keine
Rechnungsdaten automatisch ein. Bereits bezahlte Fremdrechnungen werden durch
die Aufbereitung nicht zu neu ausgestellten Rechnungen des Scanner-Benutzers:
Aussteller, Nummer, Datum und Inhalt müssen dem Original entsprechen.

Die Dateien landen im Ausgabeordner des Scanners. Ein vorhandener Dateiname
erhält einen nummerierten Zusatz. Neben jedem Export liegt eine
`.pruefung.json` mit Format, Prüfergebnis, Hinweisen und SHA-256 der Rechnung.
Fehlerhafte XML oder PDF-Dateien werden nicht gespeichert.

Der Scanner muss während der Bearbeitung geöffnet bleiben. Ein Entwurf lässt
sich mit „Sichern (JSON)“ aufbewahren und später wieder laden. Der lokale
Browser-Speicher wird für Scanner-Entwürfe nicht verwendet. Schließen ohne
JSON-Sicherung verwirft den Entwurf.

## Formate und Prüfungen

Stand der eingebundenen Regeln: 11.10.2026.

| Ausgabe | Regelwerk | Prüfung bei jedem Export |
| --- | --- | --- |
| CII-XML | XRechnung 3.0.2, Bundle 31.08.2026 | CII D16B XSD, EN 16931 1.3.16, XRechnung-Schematron 2.6.0 mit den Schweregraden der KoSIT-Konfiguration |
| PDF mit `factur-x.xml` | ZUGFeRD 2.5.2 / Factur-X 1.09.2, Profil EN 16931 | Aktuelle Factur-X-XSD und Schematron, Übereinstimmung des XML-Anhangs, Mustang 2.26.0 einschließlich veraPDF für PDF/A-3b |

Die Versionsangaben stammen von
[KoSIT](https://xeinkauf.de/xrechnung/versionen-und-bundles/) und
[FNFE-MPE](https://fnfe-mpe.org/factur-x/factur-x_en/).
Die Factur-X-Artefakte im Paket `factur-x==7.5` tragen die Release-Version
1.09.2 vom 04.08.2026, gültig ab 01.09.2026. Die PDF-Erzeugung stammt aus
Invoice Kit; die Scanner-Anbindung prüft sie gegen dieses Regelwerk.

Die Prüfungen laufen vollständig lokal. Der Rechnungseditor ist nur über
127.0.0.1 und eine zufällige Sitzungsadresse erreichbar. Scans, OCR und
Rechnungsdaten werden nicht an einen Webdienst geschickt. Eine technische
Validierung bestätigt Format und Rechenregeln. Die sachliche Richtigkeit der
Rechnung muss anhand des Originals beziehungsweise der Leistung geprüft werden.

Unterstützt werden die Steuer- und Zahlungsfälle von Invoice Kit, darunter
gemischte Steuersätze, Kleinunternehmer, steuerfreie Leistungen, Reverse Charge,
Ausfuhr, innergemeinschaftliche Lieferungen, Korrekturen, Skonto und Fremdwährungen.
Differenzbesteuerung, Reiseleistungen und Gutschriftverfahren sind nicht abgedeckt.

## Installation

Auf diesem Rechner sind die Abhängigkeiten und die lokale Java-Laufzeit bereits
eingerichtet. Für eine neue Installation unter Debian/Ubuntu/Linux Mint:

```bash
bash install.sh
```

Für eine bestehende virtuelle Umgebung:

```bash
venv/bin/python -m pip install -r requirements.txt
venv/bin/python setup_einvoice.py
```

Für die PDF-Prüfung wird Java 17 oder neuer benötigt. Falls kein System-Java
vorhanden ist, richtet `venv/bin/python setup_einvoice.py --with-java` eine
lokale Temurin-Laufzeit für Linux x86_64 unter `.tools/jre` ein. Die Downloads
für Mustang und Temurin werden anhand festgelegter SHA-256-Werte geprüft.
Die Installation benötigt Internetzugang; die spätere Rechnungserstellung nicht.

## Tests

```bash
venv/bin/python -m unittest discover -s tests -v
npm --prefix invoice_kit test
npm --prefix invoice_kit run check
```

Für die vollständigen Exporttests zunächst in einem separaten Terminal starten:

```bash
venv/bin/python tests/serve_invoice.py
```

Dann im Projektordner:

```bash
export INVOICE_KIT_TEST_ORIGIN="$(cat artifacts/test-url.txt)"
node invoice_kit/tools/export-samples.mjs artifacts/samples
venv/bin/python tests/validate_samples.py
node invoice_kit/tools/test-scanner.mjs artifacts/browser
```

Die Browser-Tests benötigen Chromium und Node.js ab Version 22. Die Tk-Tests
brauchen eine grafische Sitzung und verwenden isolierte Testeinstellungen.
`tests/test_scanner.py` prüft Scan, Seitenverwaltung, Drehen, Zuschneiden,
Datei öffnen, Abbrechen und die PDF-Erzeugung. `scanimage` ist dabei durch
erzeugte Testseiten ersetzt; Tesseract, Ghostscript und Poppler laufen echt.
Geprüft wurden 22 Rechnungsvarianten mit jeweils XML und PDF, einschließlich
mehrseitiger Rechnungen. Alle 22 Varianten bestanden die XML- und PDF/A-Prüfungen.
Zusätzlich wurden fehlerhafte Summen, fehlende Kontaktangaben, abweichende
XML-Anhänge, ungültige PDF/A-Dateien, Dateinamenkonflikte und Zugriffe außerhalb
der Sitzung geprüft. Die PDF/A-, XML- und Gesamtbewertung des Validators müssen
jeweils gültig sein.
Ein Test mit physischer Scannerhardware wurde nicht durchgeführt.

Die ursprüngliche automatische Metadaten-Speicherung schrieb schon während
des Programmstarts Einstellungen. Sie ist jetzt während des Ladens gesperrt
und fasst spätere Änderungen zusammen. Beim ersten Oberflächentest wurden die
vorhandenen Einstellungen durch Testwerte ersetzt. Scanneradresse,
Speicherordner und Dateipräfix wurden aus den Bildschirmfotos wiederhergestellt;
eventuell zuvor gesetzte PDF-Metadaten konnten nicht rekonstruiert werden.

## Herkunft

Invoice Kit: MIT-Lizenz, Revision in `invoice_kit/UPSTREAM.txt`.
Drittanbieter-Bibliotheken und Schriften: `invoice_kit/vendor/LIZENZEN.txt`.
Die originalen Prüfartefakte liegen unter `vendor/xrechnung` und im installierten
Python-Paket `facturx`. `.tools` enthält lokal installierte Prüfwerkzeuge und
die mitgelieferten Lizenzinformationen der Java-Laufzeit.
