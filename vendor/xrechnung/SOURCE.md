# Herkunft der XRechnung-Prüfartefakte

Unveränderte CII-Prüfdateien und `scenarios.xml` aus dem offiziellen Release:

[XRechnung 3.0.2, Prüfkonfiguration 2026-08-31](https://github.com/itplr-kosit/validator-configuration-xrechnung/releases/tag/v2026-08-31)

Archiv: `xrechnung-3.0.2-validator-configuration-2026-08-31.zip`

SHA-256: `2530cd107c414511c5d0462ec10f886910395abfca820db82e83d70bf01221a8`

Enthalten: CII D16B XSD, CEN EN 16931 1.3.16, XRechnung-Schematron 2.6.0.
Der Scanner verwendet das Szenario „EN16931 XRechnung (CII)“ einschließlich
der dort festgelegten abweichenden Schweregrade. Die XSLT-Verarbeitung erfolgt
mit SaxonC. Der KoSIT-Java-Validator wird nicht als Laufzeit eingebunden.

Lizenz des KoSIT-Konfigurationsprojekts: Apache-2.0, siehe `LICENSE`.
Lizenz- und Herkunftshinweise innerhalb der Prüfartefakte bleiben erhalten.
