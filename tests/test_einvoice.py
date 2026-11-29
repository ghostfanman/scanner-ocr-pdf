"""Regressionsprüfungen für fachliche Fehler, Dateisicherheit und lokale API."""
from pathlib import Path
from io import BytesIO
import json
import tempfile
import unittest
import urllib.error
import urllib.request

from einvoice_bridge import InvoiceBridge, check_xml, check_pdf, save_export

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


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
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
