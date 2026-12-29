"""Regressionsprüfungen für fachliche Fehler, Dateisicherheit und lokale API."""
from pathlib import Path
from io import BytesIO
import json
import re
import tempfile
import unittest
import urllib.error
import urllib.request

from unittest.mock import patch

import einvoice_bridge
from einvoice_bridge import InvoiceBridge, check_xml, check_pdf, save_export
from invoice_scan import complete_from_known, fill_own, read_invoice, remember, valid_german_vat, valid_iban

SAMPLES = Path(__file__).resolve().parents[1] / "artifacts/samples"


class ExportTests(unittest.TestCase):
    def test_existing_files_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = save_export(tmp, "../Rechnung.xml", b"first")
            second = save_export(tmp, "Rechnung.xml", b"second")
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(second.read_bytes(), b"second")
            self.assertEqual(first.parent, Path(tmp))
            self.assertNotEqual(first, second)

    @unittest.skipUnless((SAMPLES / "standard.xml").exists(), "Browser-Testdateien zuerst erzeugen")
    def test_incorrect_totals_and_missing_contact_are_rejected(self):
        from einvoice_validate import parse_xml, NS
        from lxml import etree
        source = (SAMPLES / "standard.xml").read_bytes()
        for selector, value in [(".//ram:GrandTotalAmount", "9999.00"),
                                (".//ram:TelephoneUniversalCommunication/ram:CompleteNumber", "")]:
            tree = parse_xml(source)
            tree.find(selector, NS).text = value
            with self.assertRaises(ValueError):
                check_xml(etree.tostring(tree), "xrechnung")

    def test_dtd_is_rejected(self):
        with self.assertRaises(ValueError):
            check_xml(b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/hostname">]><x>&e;</x>', "xrechnung")

    @unittest.skipUnless((SAMPLES / "standard.pdf").exists(), "Browser-Testdateien zuerst erzeugen")
    def test_mismatched_attachment_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "stimmt nicht"):
            check_pdf((SAMPLES / "standard.pdf").read_bytes(), b"different XML")

    @unittest.skipUnless((SAMPLES / "standard.pdf").exists(), "Browser-Testdateien zuerst erzeugen")
    def test_non_pdfa_is_rejected(self):
        import pikepdf
        with pikepdf.Pdf.open(SAMPLES / "standard.pdf") as doc:
            xml = doc.attachments["factur-x.xml"].get_file().read_bytes()
            del doc.Root.OutputIntents
            damaged = BytesIO()
            doc.save(damaged)
        with self.assertRaisesRegex(ValueError, "PDF/A-/Factur-X-Prüfung fehlgeschlagen"):
            check_pdf(damaged.getvalue(), xml)


INVOICE = """Muster-Bedarf GmbH  | Testweg 56  | 10115 Berlin

HERR
MAX BEISPIEL
FIRMA BEISPIEL                                      Kunden Nr:      70001
KUNDENWEG 25
D-20095 HAMBURG
                                                     Berlin, 01.12.2026

Rechnung: 26-10001-RE

Pos.   Artikel-Nr. Bezeichnung                Menge Einheit    MwSt     E-Preis     G-Preis
Die Lieferung erfolgte am 30.11.2026
1      200P     WARE A PLUS 5 mm               4 Kart.         7%      12,50 €     50,00 €
2      52E      PAPIER 40x60 CM       1 Stück        19%      20,00 €     20,00 €

MwSt             Netto       MwSt      Brutto    Gesamt Netto   Gesamt MwSt.   Gesamtbetrag
7,00 % MwSt.    50,00 €     3,50 €    53,50 €      70,00 €         730 €         77,30 €
19,00 % MwSt.   20,00 €     3,80€     23,80 €

Zahlbar nach Erhalt der Rechnung ohne Abzug.
Tel. +49 (0) 30 / 123 456 70    info@muster-bedarf.de    Steuernr.: 123/4567/8901
IBAN: DE89 3704 0044 0532 0130 00    USt-IdNr.: DE136695976
"""


class ScanInvoiceTests(unittest.TestCase):
    def test_fields_and_items_are_read(self):
        result = read_invoice(INVOICE)
        expected = {"num": "26-10001-RE", "date": "2026-12-01", "serviceDate": "2026-11-30",
                    "from": "Muster-Bedarf GmbH", "fromStreet": "Testweg 56", "fromZip": "10115",
                    "fromCity": "Berlin", "to": "MAX BEISPIEL, FIRMA BEISPIEL", "toStreet": "KUNDENWEG 25",
                    "toZip": "20095", "toCity": "Hamburg", "iban": "DE89370400440532013000",
                    "vatId": "DE136695976", "taxNo": "123/4567/8901", "fromMail": "info@muster-bedarf.de",
                    "fromPhone": "+49 (0) 30 / 123 456 70", "due": "0"}
        self.assertEqual(result["fields"], expected)
        self.assertEqual([(i["desc"], i["qty"], i["price"], i["rate"]) for i in result["items"]],
                         [("WARE A PLUS 5 mm", "4", "12.50", 7), ("PAPIER 40x60 CM", "1", "20.00", 19)])
        self.assertTrue(result["checked"], result["note"])

    def test_missing_or_misread_values_are_reported_not_invented(self):
        missing = read_invoice("\n".join(l for l in INVOICE.splitlines() if "PAPIER 40" not in l))
        self.assertFalse(missing["checked"])
        self.assertIn("77,30 EUR", missing["note"])
        wrong = read_invoice(INVOICE.replace("0130 00", "0130 08").replace("DE136695976", "DE136695978")
                             .replace("12,50", "13,50"))
        self.assertNotIn("iban", wrong["fields"])
        self.assertNotIn("vatId", wrong["fields"])
        self.assertEqual(len(wrong["items"]), 1)
        self.assertEqual(read_invoice("")["items"], [])
        self.assertTrue(valid_iban("DE89370400440532013000") and valid_german_vat("DE136695976"))
        self.assertEqual(read_invoice(INVOICE.replace("DE89", "DEB9"))["fields"]["iban"], "DE89370400440532013000")
        twice = read_invoice(INVOICE + "Amtsgericht Berlin HRB 18029\nAmtsgericht Berlin HRB 48028")
        self.assertNotIn("register", twice["fields"])
        self.assertEqual(read_invoice("Rechnung\nBrötchen   15,32   1,07   16,39")["items"], [])

    def test_own_details_are_filled_for_every_supplier(self):
        me = {"to": "Firma, Max Beispiel", "toStreet": "Hauptstr. 1", "toZip": "20095", "toCity": "Hamburg",
              "toCountry": "DE", "toMail": "ich@example.org", "toVatId": "DE136695976"}
        known = remember({}, {**me, "from": "Andere GmbH", "buyerRef": "X"}, "received")
        self.assertEqual(known["own"], me)
        # Eigene E-Mail und USt-IdNr. auf der Rechnung gehören nicht dem Aussteller.
        text = INVOICE.replace("info@muster-bedarf.de", "ich@example.org")
        fields = read_invoice(text)["fields"]
        note = fill_own(fields, text, known["own"], "received")
        self.assertEqual({k: fields[k] for k in me}, me)
        self.assertEqual((fields["from"], fields["fromMail"], fields["vatId"]), ("Muster-Bedarf GmbH", "", ""))
        self.assertIn("KUNDENWEG 25", note)
        # Nur anders geschrieben ist kein Unterschied.
        fields = read_invoice(INVOICE)["fields"]
        self.assertEqual(fill_own(fields, INVOICE, {**me, "toStreet": "Kundenweg 25"}, "received"), "")
        fields = read_invoice(INVOICE)["fields"]
        fill_own(fields, INVOICE, me, "own")
        self.assertEqual((fields["from"], fields["fromStreet"], fields["vatId"], fields["toStreet"]),
                         (me["to"], "Hauptstr. 1", me["toVatId"], "KUNDENWEG 25"))
        # Ein leeres Formular ändert die eigenen Angaben nicht, eine Korrektur schon.
        self.assertEqual(remember(known, {"to": "Kunde", "toStreet": "Y 2"})["own"], me)
        self.assertEqual(remember(known, {**me, "toStreet": "Neu 2"}, "received")["own"]["toStreet"], "Neu 2")

    def test_readings_of_the_footer_vote(self):
        body = INVOICE.split("Tel. +49")[0]
        good = "Tel. +49 (0) 30 / 555 123 45 - Fax: 1 Steuernr.: 123/4567/8901 Geschäftsführer: Erika Muster Bankverbindung"
        votes = [good, good.replace("+49 (0) ", "0"), good.replace("123 45", "123 4").replace("8901", "8907"), ""]
        fields = read_invoice(body, votes)["fields"]
        self.assertEqual((fields["fromPhone"], fields["taxNo"], fields["managers"]),
                         ("+49 (0) 30 / 555 123 45", "123/4567/8901", "Erika Muster"))
        # Eine einzelne Lesung oder ein Patt reicht nicht.
        for readings in ([good, "", ""], [good, good, votes[2], votes[2]]):
            fields = read_invoice(body, readings)["fields"]
            self.assertNotIn("taxNo", fields)
            self.assertNotIn("fromPhone", fields)

    def test_gross_prices_are_converted(self):
        result = read_invoice("Rechnung\nWasser   2 x   1,19   2,38 19%\nMwSt 19,00 %   2,00   0,38   2,38\nSumme EUR 2,38")
        self.assertEqual(result["items"][0]["price"], "1")
        self.assertTrue(result["checked"], result["note"])

    def test_confirmed_companies_complete_the_next_invoice(self):
        known = remember({}, {"from": "Muster-Bedarf GmbH", "fromMail": "info@muster-bedarf.de",
                              "register": "HRB 1", "iban": "DE02120300000000202051", "bic": "BYLADEM1001",
                              "to": "Max Beispiel, Firma Beispiel", "toMail": "max@example.org"})
        result = read_invoice(INVOICE)
        self.assertEqual(len(complete_from_known(result, INVOICE, known)), 2)
        self.assertEqual((result["fields"]["register"], result["fields"]["toMail"]), ("HRB 1", "max@example.org"))
        # Die IBAN auf der Rechnung gewinnt, sie kann neu sein.
        self.assertEqual((result["fields"]["iban"], result["fields"]["bic"]), ("DE89370400440532013000", ""))
        self.assertEqual(len(remember(known, {"from": "MUSTER BEDARF GMBH", "to": ""})["sellers"]), 1)
        self.assertEqual(complete_from_known(read_invoice("Rechnung"), "Rechnung", known), [])


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        known = patch.object(einvoice_bridge, "KNOWN_FILE", Path(self.tmp.name) / "config/firmen.json")
        known.start(); self.addCleanup(known.stop)
        self.bridge = InvoiceBridge()
        self.bridge.set_context([], self.tmp.name, "deu")

    def tearDown(self):
        self.bridge.close()
        self.tmp.cleanup()

    def call(self, path, data=None, origin=None):
        headers = {}
        if data is not None:
            headers = {"Content-Type": "application/json", "Origin": origin or self.bridge.origin}
        req = urllib.request.Request(self.bridge.url + path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
        return urllib.request.urlopen(req, timeout=15)

    def test_source_context_and_no_traversal(self):
        with self.call("api/context") as result:
            self.assertEqual(json.load(result)["save_dir"], self.tmp.name)
        for path in ("../scanner_ocr_improved.py", "../../etc/passwd"):
            with self.assertRaises(urllib.error.HTTPError):
                self.call(path)

    def test_external_origin_and_unreviewed_export_are_rejected(self):
        for origin, data in [("https://example.com", {}), (None, {"reviewed": False})]:
            with self.assertRaises(urllib.error.HTTPError):
                self.call("api/export", data, origin)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_unknown_session_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.bridge.origin + "/api/context", timeout=5)

    def test_prefill_reads_the_scan_and_needs_a_page(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.call("api/prefill", {})
        from PIL import Image, ImageDraw, ImageFont
        page = Path(self.tmp.name) / "scan.png"
        image = Image.new("L", (2480, 3508), 255)
        draw, font = ImageDraw.Draw(image), ImageFont.truetype("DejaVuSans.ttf", 36)
        for row, line in enumerate(INVOICE.splitlines()):
            for part in re.finditer(r"\S+(?: \S+)*", line):        # Spalten wie im Text
                draw.text((120 + part.start() * 24, 200 + row * 62), part[0], fill=0, font=font)
        # Dunkle Fußzeile mit heller Schrift
        draw.rectangle((0, 3050, 2480, 3508), fill=60)
        draw.text((200, 3150), "Amtsgericht Berlin HRB 18029", fill=255, font=font)
        draw.text((200, 3230), "Tel. +49 (0) 30 / 123 456 70", fill=255, font=font)
        draw.text((1300, 3230), "Steuernr.: 123/4567/8901", fill=255, font=font)
        image.save(page, dpi=(300, 300))
        self.bridge.set_context([str(page)], self.tmp.name, "deu", prefill="received")
        einvoice_bridge.save_known(remember({}, {"from": "Muster-Bedarf GmbH", "managers": "Erika Muster"}))
        self.assertEqual(einvoice_bridge.KNOWN_FILE.stat().st_mode & 0o777, 0o600)
        with self.call("api/context") as response:
            self.assertEqual(json.load(response)["prefill"], "received")
        with urllib.request.urlopen(urllib.request.Request(
                self.bridge.url + "api/prefill", data=b"{}",
                headers={"Content-Type": "application/json", "Origin": self.bridge.origin}), timeout=60) as response:
            result = json.load(response)
        self.assertEqual(result["fields"]["num"], "26-10001-RE", result["text"])
        self.assertEqual(result["fields"]["managers"], "Erika Muster")
        self.assertIn("HRB 18029", result["fields"]["register"])
        self.assertEqual((result["fields"]["fromPhone"], result["fields"]["taxNo"]),
                         ("+49 (0) 30 / 123 456 70", "123/4567/8901"))
        self.assertTrue(result["checked"], result["note"] + result["text"])

    def test_ocr_and_preview_use_scanned_pages(self):
        from PIL import Image, ImageDraw, ImageFont
        page = Path(self.tmp.name) / "scan.png"
        image = Image.new("RGB", (900, 250), "white")
        ImageDraw.Draw(image).text((40, 70), "TEST RECHNUNG 2026", fill="black",
                                  font=ImageFont.truetype("DejaVuSans.ttf", 36))
        image.save(page)
        self.bridge.set_context([str(page)], self.tmp.name, "eng")
        with self.call("api/page/0") as response:
            self.assertEqual(response.headers.get("Content-Type"), "image/jpeg")
            self.assertGreater(len(response.read()), 1000)
        with self.call("api/ocr", {}) as response:
            self.assertIn("TEST RECHNUNG 2026", json.load(response)["text"])


if __name__ == "__main__":
    unittest.main()
