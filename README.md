# Scanner mit E-Rechnung

Start: `bash start.sh`. Der Starter verwendet `scanner_ocr_improved.py`.
Die bisherige Datei `scanner_ocr.py` bleibt als ältere Fassung erhalten.

Der Ablauf geht von links nach rechts: links Seiten scannen oder Dateien öffnen,
in der Mitte bearbeiten, rechts die Reihenfolge ändern, links unten speichern.
Zwischen den Knöpfen liegen die Einstellungen in den Tabs „Scan“, „Speichern“,
„Scanner“ und „PDF-Infos“. Knöpfe, die gerade nichts bewirken, sind grau. Bleibt
die Maus auf einem Knopf stehen, erscheint eine kurze Erklärung. „Hilfe“ oder F1
zeigt Ablauf und Tastenkürzel. „Protokoll“ in der Statuszeile blendet alle
Meldungen ein. Während eines Vorgangs steht dort auch „Abbrechen“.

Die Spalten lassen sich verschieben. Auf einem 4K-Monitor startet die Oberfläche
automatisch mit mindestens 200 Prozent, sofern die Bildschirmhöhe ausreicht.
Oben bei „Oberfläche“ lässt sich die Größe von 100 bis 250 Prozent einstellen.
Die Auswahl wird beim Beenden gespeichert. Auf kleineren Bildschirmen begrenzt
das Programm die Vergrößerung, damit die Bedienelemente erreichbar bleiben.

Fehlt ein Hilfsprogramm wie `scanimage`, startet der Scanner trotzdem und nennt
die betroffene Funktion. Dateien lassen sich also auch ohne Scanner bearbeiten.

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

Die rechte Spalte zeigt alle Seiten samt Markierungen. Seiten lassen sich mit der
Maus an eine andere Stelle ziehen oder mit ▲ und ▼ verschieben. Ein Rechtsklick
bietet Drehen, Verschieben, Entfernen und das Speichern nur dieser Seite als PDF
oder Bild. „Leere Seite“ (Strg+N) fügt hinter der markierten Seite ein leeres
Blatt im selben Format ein, ohne Seiten ein A4-Blatt. Entfernte Seiten holt Strg+Z zurück (die letzten zehn Male).

„Datei öffnen“ lädt Bilder (PNG, JPEG, TIFF, BMP, WebP, GIF) und PDF-Dateien
als Seiten. Sind schon Seiten geladen, fragt das Programm, ob sie ersetzt oder
ergänzt werden sollen. „Datei hinzufügen“ fügt die Seiten hinter der markierten
Seite ein. Mehrere Dateien lassen sich auf einmal wählen. Bei geschützten PDFs
fragt das Programm nach dem Passwort. Farben bleiben erhalten, auch wenn der
Scanner auf Graustufen steht. Bilder ohne brauchbare Auflösung werden auf A4
gelegt.

Das Öffnen-Fenster hat ein Menü für Ansicht, Filter, Sortierung und häufige
Ordner. Ein Klick auf eine Spalte sortiert, ein zweiter dreht die Richtung. Größe,
Spaltenbreiten, Sortierung, Filter und Ordner bleiben für das nächste Mal
erhalten, auch nach einem Neustart. „Bild einfügen“ merkt sich einen eigenen Ordner.

Das Speichern-Fenster ist gleich aufgebaut und merkt sich seine eigene Größe und
Ansicht, bei Bildern auch das letzte Format. Ein Klick auf eine vorhandene Datei
übernimmt ihren Namen, vor dem Ersetzen fragt das Programm nach.

PDF-Seiten werden zum Bearbeiten in Bilder mit 300 dpi umgewandelt, sehr große
Formate mit weniger. Die Auflösung des Scanners spielt dabei keine Rolle.
Vorhandener Text lässt sich deshalb überdecken und ergänzen, aber nicht direkt
umschreiben. Beim Speichern als PDF erkennt die OCR den Text neu. Links und
Formularfelder gehen dabei verloren. Die Originaldatei bleibt unverändert,
solange beim Speichern kein vorhandener Name überschrieben wird.

„Als Bild speichern“ schreibt alle Seiten samt Bearbeitung als PNG, JPEG oder
TIFF. Bei mehreren Seiten erhält jede Datei eine Nummer.

Dateien lassen sich auch beim Start übergeben: `bash start.sh Brief.pdf Foto.jpg`.
Nach `install.sh` steht das Programm im Dateimanager unter „Öffnen mit“.

### Bearbeiten

| Werkzeug | Wirkung |
| --- | --- |
| Auswahl | Bereich ziehen, dann „Zuschneiden“. Auf der Vorschau wird er zum Scanbereich |
| Bearbeiten | Texte, Bilder und Flächen anklicken, verschieben, in der Größe ändern, löschen |
| Text | Auf die Seite klicken und schreiben |
| Markieren, Schwärzen, Radieren | Bereich ziehen |
| Bild einfügen | Unterschrift, Stempel oder Logo auf die Seite legen |
| Gerade richten | Richtet schief eingezogene Seiten bis 5° an den Textzeilen aus |
| Rand erkennen | Wählt den Inhalt ohne leeren Rand aus |

Die Leiste darunter zeigt die Optionen des gewählten Werkzeugs. Drehen,
Zuschneiden und Geraderichten ändern die Seite selbst. Schwärzungen, Texte und
Bilder wandern mit, auch die Schrift dreht sich mit der Seite.

Rückgängig (Strg+Z) und Wiederholen (Strg+Y) gelten je Seite und in der
Reihenfolge, in der bearbeitet wurde. Der Verlauf bleibt beim Seitenwechsel
erhalten: bis zu 40 Schritte, davon höchstens fünf, die die Seite selbst ändern.

„Text“ setzt Text auf die Seite: auf das Bild klicken, tippen oder kopierten
Text mit Strg+V einfügen. Zeilenumbrüche, Leerzeilen und Einrückungen bleiben
erhalten, Tabulatoren werden zu vier Leerzeichen. Zeilen, die über den rechten
Seitenrand reichen würden, bricht das Programm an Wortgrenzen um. Enter
übernimmt den Text, Umschalt+Enter beginnt eine neue Zeile, Esc verwirft die
Eingabe. Ein Doppelklick öffnet vorhandenen Text wieder. Schriftgröße und Farbe
gelten für den ganzen Textblock. Fett, kursiv
und andere Auszeichnungen aus der Quelle werden nicht übernommen.

„Bild einfügen“ legt eine Bilddatei (PNG, JPEG, TIFF, BMP, WebP, GIF) auf die
gewählte Seite, zum Beispiel eine Unterschrift, einen Stempel oder ein Logo.
Transparente Flächen bleiben durchsichtig. Das Bild erscheint in der Mitte des
sichtbaren Ausschnitts und ist sofort ausgewählt: Ziehen verschiebt es, die
vier Eckgriffe verkleinern oder vergrößern es im festen Seitenverhältnis, Entf
löscht es. „Bearbeiten“ schaltet später wieder in diesen Modus, ein Klick wählt
dann das gewünschte Bild. Farbige Bilder machen eine Graustufenseite im
PDF farbig. Die Originaldatei bleibt unverändert.

Die Auswahl lässt sich an Rand und Ecken ändern und im Inneren verschieben. Das
Mausrad zoomt auf die Stelle unter dem Mauszeiger. Mit gedrückter mittlerer oder
rechter Maustaste verschiebt man das vergrößerte Bild.

### Scan-Optionen

- Der blaue Hauptknopf richtet sich nach der Papierquelle. „Flachbett“ scannt eine
  Seite, „Einzug“ und „Beidseitig“ den ganzen Stapel. F5 tut dasselbe. Quellen,
  die der Scanner nicht anbietet, sind nach dem Start grau.
- S/W scannt in Graustufen und rechnet die Seite danach in Schwarzweiß um.
  Viele Netzwerkscanner bieten keinen eigenen S/W-Modus an.
- Helligkeit, Kontrast und „Automatisch verbessern“ gelten für neue Scans. „Auf
  Seite anwenden“ ändert einmalig die angezeigte Seite, auch eine geöffnete Datei.
- „Leere Seiten beim Einzug weglassen“ überspringt Seiten ohne Inhalt, zum
  Beispiel leere Rückseiten.
- „Seitenzahl begrenzen“ stoppt den Einzug, sobald das Dokument so viele Seiten hat.
- „Abbrechen“ oder Esc beendet einen laufenden Scan, die Texterkennung oder das
  Öffnen von Dateien. Bereits eingezogene Seiten bleiben erhalten.

### PDF

„PDF speichern“ erkennt den Text mehrerer Seiten gleichzeitig und fügt die
Seiten verlustfrei zusammen. Die Zieldatei entsteht erst, wenn alle Schritte
gelungen sind. Im Tab „Speichern“ stehen dazu:

| Dateigröße | Wirkung |
| --- | --- |
| Original | Bilder bleiben verlustfrei |
| Hoch | Ghostscript rechnet auf 300 dpi herunter |
| Mittel | 150 dpi |
| Klein | 72 dpi |

Der erkannte Text bleibt in allen Stufen durchsuchbar. Auf Wunsch liegt er
zusätzlich als `.txt` neben dem PDF, und die Seitenliste wird nach dem
Speichern geleert. Eine fremde `.txt` mit gleichem Namen wird nicht überschrieben.
Ohne „Text erkennen“ entsteht das PDF deutlich schneller, ist dann aber nicht
durchsuchbar.

„Schnellscan“ scannt eine Seite oder den Stapel im Einzug und speichert genau
diese Seiten unter dem Dateinamen im Speicherordner. Vorhandene Dateien erhalten einen nummerierten
Zusatz. Bereits gesammelte Seiten kommen nicht in dieses PDF.

Der Dateiname übernimmt automatisch das gewählte Scan-Datum, beim Programmstart
das heutige. Ein vorhandenes Datum im Namen wird ersetzt, eigener Text bleibt
dahinter stehen (zum Beispiel `2026-11-15 Miete`). Wer das Datum im Feld von
Hand löscht, speichert ohne Datum, bis ein neues Datum gewählt wird.

### Angaben im PDF

Im Tab „PDF-Infos“ stehen die Angaben, die ein PDF-Betrachter unter
„Eigenschaften“ zeigt. Leere Felder füllt das Programm für jedes PDF neu:

| Feld | Inhalt |
| --- | --- |
| Titel | Name aus dem Dateinamen, Belegart, Nummer und Datum |
| Betreff | Aussteller, Belegart, Nummer, Datum, Gesamtbetrag mit Netto und MwSt., Zahlungsart |
| Stichwörter | eigene Stichwörter, dazu dieselben Angaben einzeln, Auftrags- und Kundennummer und der Monat |
| Programm, Erzeuger | Scanner OCR PDF, Tesseract und pikepdf mit Version |

Unklares bleibt weg. Ein Betrag erscheint nur, wenn er im Beleg zweimal steht oder
zu Netto und Steuer passt. Netto und MwSt. werden nachgerechnet. Lesefehler der OCR sind trotzdem möglich, deshalb zeigt
die Abschlussmeldung die Angaben an. „Angaben ändern“ korrigiert sie direkt im PDF.
Ohne Texterkennung stehen nur Dateiname und Datum zur Verfügung. Geschwärzter Text
wird nicht übernommen.

„Vorhandenes PDF …“ öffnet dieselbe Ansicht für fertige Dateien. Verschlüsselte und
signierte PDFs lassen sich nur ansehen.

### Tastenkürzel

| Taste | Wirkung |
| --- | --- |
| F5 | Scannen |
| Strg+Z | Rückgängig, auch entfernte Seiten |
| Strg+Y | Wiederholen |
| Strg+S | PDF speichern |
| Strg+O | Datei öffnen |
| Strg+I | Datei hinzufügen |
| Strg+N | Leere Seite einfügen |
| Strg+Plus, Strg+Minus, Strg+0 | Zoom, Ansicht einpassen |
| Bild auf, Bild ab | Seite wechseln |
| Entf | Ausgewähltes Objekt löschen, sonst die markierte Seite entfernen |
| Esc | Vorgang abbrechen, sonst Werkzeug oder Auswahl aufheben |
| F1 | Hilfe |

In Eingabefeldern greifen nur F1, F5, Strg+S, Strg+O, Strg+I und
Strg+N.

Beim Beenden fragt das Programm nach, wenn Seiten noch nicht
gespeichert sind. Arbeitsdateien liegen in einem eigenen temporären Ordner und
werden beim Beenden gelöscht.

## E-Rechnung erstellen

1. Rechnung scannen oder öffnen. Im Tab „Speichern“ den Ordner wählen.
2. „E-Rechnung“ anklicken und wählen, womit du beginnst:

   | Auswahl | Wirkung |
   | --- | --- |
   | Eigene Rechnung aus dem Scan | Die gelesenen Daten stehen im Formular |
   | Erhaltene Rechnung aus dem Scan | Ebenso, dazu der Hinweis „Digitale Abschrift“ |
   | Leeres Formular | Der Scan dient nur als Vorlage |

3. Die mitgelieferte lokale Fassung von
   [Invoice Kit](https://github.com/ghostfanman/invoice-kit) öffnet sich im Browser.
   Gelbe Felder stammen aus dem Scan, rote Pflichtfelder fehlen noch.
4. Alles mit dem Original vergleichen, Fehlendes ergänzen und die Prüfbestätigung
   setzen. Bei Behörden die vom Empfänger vorgegebene Leitweg-ID eintragen.
5. „XRechnung-XML prüfen und speichern“ oder „ZUGFeRD-PDF prüfen und speichern“ wählen.

Gelesen werden Aussteller, Empfänger, Nummer, Datum, Steuer- und Bankangaben,
Zahlungsart und Positionen. Eine Position zählt nur, wenn Menge mal Einzelpreis den
Gesamtpreis ergibt. Die Summe wird mit dem Endbetrag verglichen, eine Abweichung
steht über dem Formular. IBAN und deutsche USt-IdNr. müssen eine gültige Prüfziffer
haben. Namen, Anschriften und Rechnungsnummern kann das Programm nicht prüfen.
Geschwärztes bleibt verdeckt und wird nicht gelesen.

Die Fußzeile liest das Programm mehrfach. Telefon, Steuernummer und Handelsregister
übernimmt es nur, wenn mindestens zwei Lesungen übereinstimmen und keine andere
Lesart gleich oft vorkommt.

Nach einem geprüften Export merkt sich der Scanner Aussteller und Empfänger in
`~/.config/scanner_ocr/rechnungsfirmen.json` (nur für dich lesbar) und ergänzt sie
bei der nächsten Rechnung derselben Firma. Deinen Namen, die Anschrift,
E-Mail und USt-IdNr. setzt er bei jeder Rechnung ein, auch bei neuen Lieferanten:
bei erhaltenen als Empfänger, bei eigenen als Absender. Änderst du sie im Formular,
gelten nach dem Speichern die neuen. Steht auf der Rechnung eine andere Anschrift,
nennt sie ein Hinweis über dem Formular. Weicht die IBAN auf der Rechnung ab,
bleibt die gelesene stehen: Bitte dann genau prüfen, ob sie echt ist.

**Erhaltene Rechnungen:** Die Abschrift ist technisch eine gültige E-Rechnung, sie
stammt aber nicht vom Aussteller. Sie ersetzt das Original nicht. Bewahre die
Papierrechnung oder ihren Scan auf und kläre die Verwendung mit der Steuerberatung.

Ohne Scan kannst du eine eigene Rechnung erfassen. Vorhandene Entwürfe lassen sich
als JSON laden. Das Rechnungs-PDF entsteht aus den eingegebenen Daten und enthält die
dazugehörige XML. Der Originalscan bleibt separat erhalten.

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
eingerichtet. Für eine neue Installation unter Debian/Ubuntu/Linux Mint mit Python 3.11
oder neuer (Debian 12, Ubuntu 24.04, Linux Mint 22):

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
`tests/test_scanner.py` prüft Scan, Seitenverwaltung, Verlauf, Werkzeuge, Drehen,
Zuschneiden, Geraderichten, Datei öffnen, Abbrechen und die PDF-Erzeugung. `scanimage` ist dabei durch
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

## Unterstützen

Wenn dir das Projekt hilft, kannst du es über [GitHub Sponsors](https://github.com/sponsors/ghostfanman) unterstützen.
