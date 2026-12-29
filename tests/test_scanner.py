"""Tests für Scan-, Seiten- und PDF-Logik ohne Scannerhardware.

Die Einstellungen sind vollständig isoliert. scanimage wird ersetzt und
schreibt eine erzeugte Testseite; Tesseract, Ghostscript und Poppler laufen echt.
"""
import copy
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import scanner_ocr_improved as scanner

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def sample_page(path, dpi=100, text="RECHNUNG 12345", secret="GEHEIMWORT", mode="L"):
    """A4-Seite mit zwei Textzeilen. Die zweite steht im unteren Drittel."""
    size = (round(8.27 * dpi), round(11.69 * dpi))
    image = Image.new("L", size, 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT, round(dpi * 0.36))
    if text:
        draw.text((dpi, dpi), text, fill=0, font=font)
    if secret:
        draw.text((dpi, dpi * 8), secret, fill=0, font=font)
    scanner.save_tiff(image.convert(mode), str(path), dpi)
    return str(path)


class HelperTests(unittest.TestCase):
    def test_tiff_keeps_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = sample_page(Path(tmp) / "a.tiff", dpi=200)
            with Image.open(path) as im:
                self.assertEqual(scanner.image_dpi(im, None), 200)
            self.assertIsNone(scanner.image_dpi(Image.new("L", (10, 10)), None))

    def test_safe_filename(self):
        self.assertEqual(scanner.safe_filename(' ../a/b:c*?.pdf. '), "_a_b_c_.pdf")
        self.assertEqual(scanner.safe_filename("Rechnung 2026-11 (Müller)"), "Rechnung 2026-11 (Müller)")

    def test_amount_needs_a_second_proof(self):
        amount = scanner.find_amount
        self.assertEqual(amount("Summe  36,51\nKartenzahlung EUR 36,51"), "36,51 EUR")
        self.assertEqual(amount("SUMME 12,49\nNetto 60,92\nMwSt. 11,57"), "")     # verlesene 72,49
        self.assertEqual(amount("SUMME 72,49\nNetto 60,92\nMwSt. 11,57"), "72,49")
        self.assertEqual(amount("Gesamtbetrag brutto (EUR) 33,32-\nnetto 28,00-\nUSt 5,32-"), "-33,32 EUR")
        self.assertEqual(amount("Rechnungsbetrag 1.234,56 €\nbezahlt 1.234,56"), "1.234,56 EUR")
        self.assertEqual(amount("Zwischensumme: 5,00\nSumme Netto 5,00"), "")

    def test_invoice_table_is_read_and_checked_by_calculation(self):
        from datetime import date
        text = """Muster-Bedarf GmbH    | Testweg 56
FIRMA MUSTR           Kunden Nr:      70001
                      Auftrags Nr.:   26-200002-V
Rechnung: 26-10001-RE
1   WARE A     4 Kart.   7%    12,50 €   50,00 €
2   PAPIER     1 Stück  19%    20,00 €   20,00 €
MwSt             Netto      MwSt      Brutto   Gesamt Netto  Gesamt MwSt.  Gesamtbetrag
7,00 % MwSt.    50,00 €    3,50 €    53,50 €     70,00 €        730 €        77,30 €
19,00 % MwSt.   20,00 €    3,80€     23,80 €
info@muster-bedarf.de"""
        found = scanner.describe_document(text, "abc-2026-12-01", date(2026, 12, 1))
        self.assertEqual(found["title"], "ABC: Rechnung 26-10001-RE vom 01.12.2026")
        self.assertEqual(found["subject"], "Muster-Bedarf GmbH, Rechnung Nr. 26-10001-RE vom 01.12.2026, "
                         "Gesamtbetrag 77,30 EUR (netto 70,00 EUR, MwSt. 7,30 EUR, Steuersätze 7 % und 19 %)")
        self.assertIn("Auftrag 26-200002-V; Kundennr. 70001", found["keywords"])
        self.assertLessEqual(set(found["facts"]), set(scanner.FACT_KEYS))
        # Fehlt eine Steuerzeile oder ist sie verlesen, bleibt der Betrag weg.
        self.assertNotIn("Betrag", scanner.document_facts(text.replace("3,80", "8,80")))
        self.assertEqual(scanner.find_issuer("Nuster-Bedarf GmbH\ninfo@muster-bedarf.de"), "")
        voucher = "Netto 100,00  USt 19,00  119,00\nGesamt 119,00\nabzüglich Gutschein\nZahlbetrag 99,00\nVisa 99,00"
        self.assertNotIn("Netto", scanner.document_facts(voucher))

    def test_blank_page_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Image.open(sample_page(Path(tmp) / "text.tiff")) as im:
                self.assertFalse(scanner.is_blank_page(im))
            with Image.open(sample_page(Path(tmp) / "blank.tiff", text="", secret="")) as im:
                self.assertTrue(scanner.is_blank_page(im))
        paper = Image.new("L", (800, 1100), 228)        # graues Papier mit Staub
        ImageDraw.Draw(paper).point([(100, 100), (500, 700), (640, 300)], fill=40)
        self.assertTrue(scanner.is_blank_page(paper))

    def test_binarize_keeps_text_and_white_paper(self):
        page = Image.new("L", (400, 400), 225)
        ImageDraw.Draw(page).rectangle((100, 100, 200, 130), fill=40)
        result = scanner.binarize(page)
        self.assertEqual(result.mode, "1")
        self.assertEqual(result.getpixel((150, 115)), 0)
        self.assertEqual(result.getpixel((300, 300)), 255)
        blank = scanner.binarize(Image.effect_noise((300, 300), 6).point(lambda p: min(255, p + 100)))
        self.assertGreater(sum(1 for p in blank.get_flattened_data() if p) / 90000, 0.99)

    def test_config_with_wrong_type_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "settings.json"
            file.write_text("[1, 2]", encoding="utf-8")
            with patch.object(scanner, "CONFIG_FILE", file):
                self.assertEqual(scanner.load_config()["dpi"], "300")


@unittest.skipUnless(os.environ.get("DISPLAY"), "Grafische Sitzung erforderlich")
class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()
        config = copy.deepcopy(scanner.DEFAULTS)
        # Bewusst fehlerhafte Werte: der Start muss sie abfangen.
        config.update(window="1100x700+99999+99999", ui_scale="100 %", save_dir=str(self.out),
                      prefix="Beleg", brightness="kaputt", known_devices=[{"desc": "ohne Adresse"}],
                      lang="deu", dpi="150", color="Gray")
        self.patches = [
            patch.object(scanner, "CONFIG_DIR", Path(self.tmp.name)),
            patch.object(scanner, "CONFIG_FILE", Path(self.tmp.name) / "settings.json"),
            patch.object(scanner, "load_config", return_value=config),
            patch.object(scanner, "save_config"),
            patch.object(scanner, "open_external"),
            patch.object(scanner.messagebox, "askyesno", return_value=True),
            patch.object(scanner.messagebox, "showerror"),
            patch.object(scanner.messagebox, "showwarning"),
            patch.object(scanner.messagebox, "showinfo"),
        ]
        for item in self.patches:
            item.start()
        self.app = scanner.App()
        self.commands = []
        self.scan_dpi = 100
        self.batch_pages = [("RECHNUNG 1", ""), ("", ""), ("RECHNUNG 3", "")]
        real_run = self.app._run

        def fake_run(cmd, timeout, env=None):
            if cmd[0] != "scanimage":
                return real_run(cmd, timeout, env)
            self.commands.append(cmd)
            if self.app._cancel.is_set():
                raise scanner.Cancelled()
            options = dict(part[2:].split("=", 1) for part in cmd if part.startswith("--") and "=" in part)
            dpi = int(options["resolution"])
            if "batch" in options:
                for number, (text, secret) in enumerate(self.batch_pages, 1):
                    sample_page(options["batch"] % number, dpi, text, secret)
                return 7, "", "scanimage: sane_start: Document feeder out of documents"
            sample_page(options["output-file"], dpi)
            return 0, "", "scanimage: rounded value of br-x from 210 to 210"

        self.app._run = fake_run
        self.app.update()

    def tearDown(self):
        self.app.destroy()
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def wait(self, seconds=120):
        """Ereignisschleife laufen lassen, bis der Hintergrundvorgang fertig ist."""
        deadline = time.time() + seconds
        def check():
            if not self.app.busy or time.time() > deadline:
                self.app.quit()
            else:
                self.app.after(40, check)
        self.app.after(40, check)
        self.app.mainloop()
        self.app.update()
        self.assertFalse(self.app.busy, "Vorgang wurde nicht fertig")

    def wait_for(self, condition, seconds=20):
        """Ereignisschleife laufen lassen, bis die Bedingung erfüllt ist."""
        deadline = time.time() + seconds
        def check():
            if condition() or time.time() > deadline:
                self.app.quit()
            else:
                self.app.after(40, check)
        self.app.after(40, check)
        self.app.mainloop()
        self.assertTrue(condition(), "Bedingung wurde nicht erfüllt")

    def add_pages(self, count, dpi=100):
        paths = [sample_page(Path(self.app._workdir) / f"seite{len(self.app.pages) + i}.tiff", dpi)
                 for i in range(count)]
        self.app._add_pages(paths)
        self.app.update()
        return paths

    def log_text(self):
        return self.app._log_t.get("1.0", "end")

    # ── Start ─────────────────────────────────────────────────────────────────
    def test_broken_settings_do_not_break_startup(self):
        app = self.app
        self.assertEqual(app.br_var.get(), 100)
        self.assertEqual([d["device"] for d in app.known_devices], [app.device])
        self.assertLessEqual(app.winfo_x() + 100, app.winfo_screenwidth())
        self.assertTrue(os.path.isdir(app._workdir))

    def test_prefix_takes_selected_date_and_keeps_own_text(self):
        from datetime import date
        app = self.app
        self.assertEqual(app.pfx_var.get(), f"{date.today():%Y-%m-%d} Beleg")
        app._set_scan_date(date(2026, 3, 4))
        self.assertEqual(app.pfx_var.get(), "2026-03-04 Beleg")
        app.pfx_var.set("Beleg")
        app._set_scan_date(date(2026, 3, 4))
        self.assertEqual(app.pfx_var.get(), "2026-03-04 Beleg")
        app.pfx_var.set("")
        app._set_scan_date(date(2026, 3, 5))
        self.assertEqual(app.pfx_var.get(), "2026-03-05")
        app.pfx_var.set("2026-03-04 Miete")
        app._set_scan_date(date(2026, 5, 6))
        self.assertEqual(app.pfx_var.get(), "2026-05-06 Miete")

    def test_background_threads_never_call_tk(self):
        """Tk-Aufrufe aus Threads haben das Fenster nach dem Scan eingefroren."""
        import threading
        import tkinter
        app = self.app
        offenders = []
        real_after = tkinter.Misc.after

        def checked_after(widget, *args, **kwargs):
            if threading.current_thread() is not threading.main_thread():
                offenders.append(threading.current_thread().name)
            return real_after(widget, *args, **kwargs)

        with patch.object(tkinter.Misc, "after", checked_after):
            for _ in range(3):
                app._scan_page(); self.wait()
            self.wait_for(lambda: all(app._strip._thumbs))
        self.assertEqual(offenders, [])
        self.assertEqual(len(app.pages), 3)

    # ── Vorschau und Scanbereich ──────────────────────────────────────────────
    def test_preview_selection_becomes_scan_area_even_when_rotated(self):
        app = self.app
        app._do_preview(); self.wait()
        self.assertIn("--resolution=100", self.commands[-1])
        self.assertTrue(app._cc.has_bed())
        app._cc.set_crop((0.1, 0.2, 0.5, 0.6))
        self.assertEqual(app._scan_area, (21.0, 59.4, 84.0, 118.8))
        app._rotate(90)                         # dreht nur die Ansicht
        self.assertIsNone(app._scan_area)
        app._cc.set_crop((0.4, 0.1, 0.8, 0.5))  # dieselbe Fläche, gedreht gesehen
        self.assertEqual(app._scan_area, (21.0, 59.4, 84.0, 118.8))
        self.assertFalse(app._cut_frame.winfo_ismapped())

        app._scan_page(); self.wait()
        cmd = self.commands[-1]
        self.assertEqual(cmd[cmd.index("-l"):], ["-l", "21.0", "-t", "59.4", "-x", "84.0", "-y", "118.8"])
        # Der Bereich gilt weiter, auch wenn jetzt eine Seite angezeigt wird.
        app._scan_page(); self.wait()
        self.assertIn("84.0", self.commands[-1])
        self.assertEqual(len(app.pages), 2)
        app._reset_scan_area()
        app._scan_page(); self.wait()
        cmd = self.commands[-1]
        self.assertEqual(cmd[cmd.index("-l"):], ["-l", "0", "-t", "0", "-x", "210", "-y", "297"])

    def test_lineart_is_scanned_gray_and_converted(self):
        app = self.app
        app.color_var.set("Lineart")
        app._scan_page(); self.wait()
        self.assertIn("--mode=Gray", self.commands[-1])
        with Image.open(app.pages[0]) as im:
            self.assertEqual(im.mode, "1")
            self.assertEqual(scanner.image_dpi(im, None), 150)

    def test_brightness_correction_keeps_resolution(self):
        app = self.app
        app.br_var.set(120); app.enhance_var.set(True)
        app._scan_page(); self.wait()
        with Image.open(app.pages[0]) as im:
            self.assertEqual(scanner.image_dpi(im, None), 150)

    def test_adf_uses_duplex_source_skips_blank_and_respects_page_limit(self):
        app = self.app
        app.source_var.set("ADF Duplex"); app.skip_blank_var.set(True)
        app._multi_var.set(True); app._multi_n.set(5)
        self.add_pages(1)
        app._scan_adf(); self.wait()
        cmd = self.commands[-1]
        self.assertIn("--source=ADF Duplex", cmd)
        self.assertIn("--batch-count=4", cmd)
        self.assertEqual(len(app.pages), 3)
        self.assertIn("1 leere übersprungen", self.log_text())
        self.assertEqual(app._active_idx, 2)

    # ── Seiten ────────────────────────────────────────────────────────────────
    def test_annotations_follow_pages_when_moved_and_removed(self):
        app = self.app
        first, second, third = self.add_pages(3)
        app._thumb_select(0, first)
        app._cc._anns.append({"type": "redact", "coords": (0.1, 0.1, 0.2, 0.2)})
        app._move_page(1)
        self.assertEqual(app.pages, [second, first, third])
        self.assertEqual(app._active_idx, 1)
        app._thumb_select(0, second)
        app._remove_page()
        self.assertEqual(app.pages, [first, third])
        self.assertFalse(os.path.exists(second))
        self.assertEqual(len(app._annotations[first]), 1)
        self.assertIs(app._cc._anns, app._annotations[first])
        app._rm_all()
        self.assertEqual((app.pages, app._annotations, app._active_idx), ([], {}, -1))
        self.assertFalse(app._cc.has_image())

    def test_rotation_changes_the_file_maps_annotations_and_can_be_undone(self):
        app = self.app
        (path,) = self.add_pages(1)
        app._cc._anns.append({"type": "redact", "coords": (0.1, 0.2, 0.3, 0.3)})
        app._cc._anns.append({"type": "text", "coords": (0.5, 0.9, 0.5, 0.9), "text": "x", "size": 12})
        app._rotate(90)
        with Image.open(path) as im:
            self.assertEqual(im.size, (1169, 827))
            self.assertEqual(scanner.image_dpi(im, None), 100)
        redact, text = app._annotations[path]
        for got, want in zip(redact["coords"], (0.7, 0.1, 0.8, 0.3)):
            self.assertAlmostEqual(got, want)
        for got, want in zip(text["coords"], (0.1, 0.5, 0.1, 0.5)):
            self.assertAlmostEqual(got, want)
        app._rotate(-90)
        for got, want in zip(app._annotations[path][0]["coords"], (0.1, 0.2, 0.3, 0.3)):
            self.assertAlmostEqual(got, want)
        app._undo_action(); app._undo_action()
        with Image.open(path) as im:
            self.assertEqual(im.size, (827, 1169))
        self.assertEqual(app._annotations[path][0]["coords"], (0.1, 0.2, 0.3, 0.3))

    def test_crop_cuts_file_maps_annotations_and_can_be_undone(self):
        app = self.app
        (path,) = self.add_pages(1)
        app._cc._anns.append({"type": "redact", "coords": (0.25, 0.25, 0.5, 0.5)})
        app._cc._anns.append({"type": "erase", "coords": (0.8, 0.8, 0.9, 0.9)})
        app._cc.set_crop((0.0, 0.0, 0.5, 0.5))
        self.assertTrue(app._cut_frame.winfo_manager())
        self.assertIsNone(app._scan_area)               # Auswahl auf einer Seite ändert den Scanbereich nicht
        app._apply_crop()
        with Image.open(path) as im:
            self.assertEqual(im.size, (414, 584))
            self.assertEqual(scanner.image_dpi(im, None), 100)
        self.assertEqual(len(app._annotations[path]), 1)   # die zweite lag außerhalb
        for got, want in zip(app._annotations[path][0]["coords"], (0.5, 0.5, 1.0, 1.0)):
            self.assertAlmostEqual(got, want, places=2)
        self.assertFalse(app._cc.has_crop())
        app._undo_action()
        with Image.open(path) as im:
            self.assertEqual(im.size, (827, 1169))
        self.assertEqual(len(app._annotations[path]), 2)

    def test_selection_can_be_moved_and_resized_and_text_entry_survives_redraw(self):
        from types import SimpleNamespace as Event
        app = self.app
        self.add_pages(1)
        cc = app._cc
        cc.set_crop((0.2, 0.2, 0.6, 0.6))
        x0, y0 = cc._cv(0.2, 0.2); x1, y1 = cc._cv(0.6, 0.6)
        self.assertEqual(cc._crop_hit(x0, (y0 + y1) / 2), "l")
        self.assertEqual(cc._crop_hit(x1, y1), "rb")
        self.assertEqual(cc._crop_hit((x0 + x1) / 2, (y0 + y1) / 2), "move")
        cc._press(Event(x=x1, y=y1)); cc._motion(Event(x=x1 + 0.1 * cc._iw, y=y1)); cc._release(Event(x=x1 + 0.1 * cc._iw, y=y1))
        self.assertAlmostEqual(cc._crop[2], 0.7, places=2)
        self.assertAlmostEqual(cc._crop[0], 0.2, places=2)
        cc.undo()
        self.assertAlmostEqual(cc._crop[2], 0.6, places=2)

        app._set_tool("text")
        cc._open_text_entry(0.3, 0.3)
        cc._text_entry.insert("1.0", "Bezahlt")
        cc._zoom_step(1.5)                               # zeichnet neu
        self.assertTrue(cc._text_entry.winfo_exists())
        self.assertEqual(cc.type(cc._text_entry_id), "window")
        app._set_tool(None)                              # übernimmt den Text
        self.assertEqual(app._annotations[app.pages[0]][-1]["text"], "Bezahlt")

    def test_pasted_text_keeps_line_breaks_and_indentation(self):
        app = self.app
        self.add_pages(1)
        cc = app._cc
        app._set_tool("text")
        cc._open_text_entry(0.1, 0.3)
        copied = "Zeile eins\r\n\tZeile zwei\r\n\r\n  Zeile vier  \r\n\r\n"
        # Die echte Zwischenablage des Rechners bleibt unberührt.
        cc.update()                                      # Textfeld muss sichtbar sein
        with patch.object(cc._text_entry, "clipboard_get", return_value=copied):
            cc._text_entry.event_generate("<<Paste>>")
            cc.update()
        cc.update()
        self.assertEqual(int(cc._text_entry.cget("height")), 6)
        cc._confirm_text_entry()
        ann = app._annotations[app.pages[0]][-1]
        self.assertEqual(ann["text"], "Zeile eins\n    Zeile zwei\n\n  Zeile vier")
        # Auch die unterste Zeile lässt sich greifen, darunter nichts mehr.
        px = cc._text_px(ann["size"])
        line = px * scanner.TEXT_LINE_FACTOR / cc._ih
        self.assertIs(cc._hit_test_text(0.12, 0.3 + 3.3 * line), ann)
        self.assertIsNone(cc._hit_test_text(0.12, 0.3 + 6 * line))

    def test_long_pasted_line_is_wrapped_at_the_page_edge(self):
        app = self.app
        self.add_pages(1)
        cc = app._cc
        app._set_tool("text")
        cc._open_text_entry(0.5, 0.2)
        cc._text_entry.insert("1.0", "  " + "Wort " * 40)
        cc._confirm_text_entry()
        ann = app._annotations[app.pages[0]][-1]
        lines = ann["text"].split("\n")
        self.assertGreater(len(lines), 3)
        self.assertEqual(" ".join(ann["text"].split()), " ".join(["Wort"] * 40))
        with Image.open(app.pages[0]) as im:
            width, dpi = im.width, scanner.image_dpi(im, 300)
        font = scanner.annotation_font(max(8, round(ann["size"] * dpi / 72)))
        for text in lines:
            self.assertTrue(text.startswith("  Wort"))
            self.assertLessEqual(font.getlength(text), 0.5 * width)

    def test_multiline_text_is_drawn_line_by_line(self):
        app = self.app
        self.add_pages(1)
        path = app.pages[0]
        with Image.open(path) as im:
            dpi = scanner.image_dpi(im, 300)
        px = round(24 * dpi / 72)
        step = px * scanner.TEXT_LINE_FACTOR
        ann = {"type": "text", "coords": (0.1, 0.4, 0.1, 0.4), "size": 24,
               "color": "#000000", "text": "AAAA\n\n    BBBB"}
        with Image.open(app._bake_annotations(path, [ann])) as im:
            img = im.convert("L")
        x0, y0 = int(0.1 * img.width), int(0.4 * img.height)

        def ink(row, x_from, x_to):
            box = (x0 + x_from, round(y0 + row * step), x0 + x_to, round(y0 + row * step) + px)
            return img.crop(box).getextrema()[0] < 128

        self.assertTrue(ink(0, 0, 3 * px))
        self.assertFalse(ink(1, 0, 6 * px))             # Leerzeile bleibt leer
        self.assertFalse(ink(2, 0, px))                 # Einrückung bleibt frei
        self.assertTrue(ink(2, px, 6 * px))

    def red_image(self, size=(200, 100), dpi=None):
        path = Path(self.app._workdir) / "logo.png"
        image = Image.new("RGB", size, (255, 0, 0))
        image.paste((0, 0, 255), (0, 0, size[0] // 2, size[1]))   # linke Hälfte blau
        image.save(path, **({"dpi": (dpi, dpi)} if dpi else {}))
        return str(path)

    def test_inserted_image_can_be_moved_resized_and_deleted(self):
        from types import SimpleNamespace as Event
        app = self.app
        self.add_pages(1)
        cc = app._cc
        ann = app._place_image(self.red_image())
        self.assertEqual(app._current_tool, "object")
        self.assertIs(app._annotations[app.pages[0]][-1], ann)
        self.assertIs(cc.selected_object(), ann)
        x0, y0, x1, y1 = ann["coords"]
        self.assertAlmostEqual(x1 - x0, 0.4, places=3)            # Startgröße ohne Auflösung
        ratio = lambda c: (c[2] - c[0]) * cc._iw / ((c[3] - c[1]) * cc._ih)
        self.assertAlmostEqual(ratio(ann["coords"]), 2.0, places=2)

        # Verschieben: in die Bildmitte greifen und ziehen
        mx, my = cc._cv((x0 + x1) / 2, (y0 + y1) / 2)
        dx, dy = 0.1 * cc._iw, 0.2 * cc._ih
        cc._press(Event(x=mx, y=my)); cc._motion(Event(x=mx + dx, y=my + dy)); cc._release(Event(x=mx + dx, y=my + dy))
        self.assertAlmostEqual(ann["coords"][0], x0 + 0.1, places=3)
        self.assertAlmostEqual(ann["coords"][1], y0 + 0.2, places=3)
        self.assertAlmostEqual(ann["coords"][2] - ann["coords"][0], x1 - x0, places=6)

        # Verkleinern an der Ecke rechts unten: linke obere Ecke bleibt stehen
        before = ann["coords"]
        cx, cy = cc._cv(before[2], before[3])
        half = (before[2] - before[0]) / 2 * cc._iw
        cc._press(Event(x=cx, y=cy)); cc._motion(Event(x=cx - half, y=cy)); cc._release(Event(x=cx - half, y=cy))
        self.assertAlmostEqual(ann["coords"][0], before[0], places=6)
        self.assertAlmostEqual(ann["coords"][1], before[1], places=6)
        self.assertAlmostEqual(ann["coords"][2] - ann["coords"][0], (before[2] - before[0]) / 2, places=3)
        self.assertAlmostEqual(ratio(ann["coords"]), 2.0, places=2)

        # Vergrößern an der Ecke links oben
        small = ann["coords"]
        cx, cy = cc._cv(small[0], small[1])
        cc._press(Event(x=cx, y=cy)); cc._motion(Event(x=cx - half, y=cy)); cc._release(Event(x=cx - half, y=cy))
        self.assertAlmostEqual(ann["coords"][2], small[2], places=6)
        self.assertAlmostEqual(ann["coords"][2] - ann["coords"][0], before[2] - before[0], places=3)

        cc.undo()                                        # nimmt das Vergrößern zurück
        ann = app._annotations[app.pages[0]][-1]
        for got, want in zip(ann["coords"], small):
            self.assertAlmostEqual(got, want, places=6)

        # Entf löscht das ausgewählte Bild, nicht die Seite
        mx, my = cc._cv((small[0] + small[2]) / 2, (small[1] + small[3]) / 2)
        cc._press(Event(x=mx, y=my)); cc._release(Event(x=mx, y=my))
        app._delete_key()
        self.assertEqual(app._annotations[app.pages[0]], [])
        self.assertEqual(len(app.pages), 1)

    def test_inserted_image_uses_its_real_size_and_lands_in_the_page(self):
        app = self.app
        self.add_pages(1)                                # 100 dpi, 827 px breit
        path = app.pages[0]
        ann = app._place_image(self.red_image((300, 150), dpi=300))
        self.assertAlmostEqual(ann["coords"][2] - ann["coords"][0], 100 / 827, places=3)   # 1 Zoll
        ann["coords"] = (0.5, 0.5, 0.5 + 200 / 827, 0.5 + 100 / 1169)
        with Image.open(app._bake_annotations(path, app._annotations[path])) as im:
            self.assertEqual(im.mode, "RGB")             # Farbe bleibt erhalten
            px0, py0 = round(0.5 * im.width), round(0.5 * im.height)
            blue, red = im.getpixel((px0 + 40, py0 + 50)), im.getpixel((px0 + 160, py0 + 50))
            outside = im.getpixel((px0 + 230, py0 + 50))
        self.assertGreater(blue[2], 200); self.assertLess(blue[0], 60)
        self.assertGreater(red[0], 200); self.assertLess(red[2], 60)
        self.assertEqual(outside, (255, 255, 255))

    def test_inserted_image_turns_with_the_page(self):
        app = self.app
        self.add_pages(1)
        path = app.pages[0]
        ann = app._place_image(self.red_image())
        ann["coords"] = (0.1, 0.1, 0.1 + 200 / 827, 0.1 + 100 / 1169)
        app._rotate(90); app.update()
        turned = app._annotations[path][-1]
        self.assertEqual(turned["rot"], 90)
        with Image.open(app._bake_annotations(path, app._annotations[path])) as im:
            x0, y0, x1, y1 = (round(v * side) for v, side in zip(turned["coords"], im.size * 2))
            self.assertEqual((x1 - x0, y1 - y0), (100, 200))     # jetzt hochkant
            top, bottom = im.getpixel(((x0 + x1) // 2, y0 + 40)), im.getpixel(((x0 + x1) // 2, y1 - 40))
        self.assertGreater(top[2], 200)                  # blaue Hälfte liegt jetzt oben
        self.assertGreater(bottom[0], 200)
        app._undo_action(); app.update()
        self.assertEqual(app._annotations[path][-1]["rot"], 0)

    # ── PDF ───────────────────────────────────────────────────────────────────
    def pdf_text(self, path):
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True).stdout
        return " ".join(out.split())

    def test_pdf_has_real_page_size_text_layer_redaction_and_metadata(self):
        import pikepdf
        from datetime import date
        app = self.app
        first, second = self.add_pages(2)
        # Seite 2 wurde bearbeitet: früher ging dabei die Auflösung verloren.
        app._rotate(180); app._rotate(180)
        app._thumb_select(0, first)
        app._cc._anns.append({"type": "redact", "coords": (0.05, 0.6, 0.95, 0.8)})
        app._cc._anns.append({"type": "highlight", "coords": (0.1, 0.05, 0.9, 0.15), "color": "#FFD60A"})
        app._set_scan_date(date(2026, 2, 3))
        app.meta_title_var.set("Testtitel"); app.meta_trapped_var.set("True")
        app.txt_var.set(True)
        target = self.out / "ergebnis.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertTrue(target.exists(), self.log_text())
        with pikepdf.open(target) as pdf:
            self.assertEqual(len(pdf.pages), 2)
            for page in pdf.pages:
                box = [float(v) for v in page.mediabox]
                self.assertAlmostEqual(box[2], 595, delta=3)
                self.assertAlmostEqual(box[3], 842, delta=3)
            self.assertEqual(str(pdf.docinfo["/Title"]), "Testtitel")
            self.assertEqual(pdf.docinfo["/Trapped"], pikepdf.Name("/True"))
            self.assertEqual(str(pdf.docinfo["/CreationDate"]), "D:20260203000000")
        text = self.pdf_text(target)
        self.assertEqual(text.count("RECHNUNG 12345"), 2, repr(text))
        self.assertEqual(text.count("GEHEIMWORT"), 1)          # auf Seite 1 geschwärzt
        self.assertIn("RECHNUNG 12345", target.with_suffix(".txt").read_text(encoding="utf-8"))
        self.assertEqual(date.fromtimestamp(target.stat().st_mtime), date(2026, 2, 3))
        self.assertFalse(app._has_unsaved_changes())
        self.assertEqual(len(app.pages), 2)
        self.assertEqual(list(Path(app._workdir).glob("ocr_*")), [])
        self.assertEqual(list(Path(app._workdir).glob("baked_*")), [])

    def test_smaller_pdf_keeps_text_and_pages_can_be_cleared_after_saving(self):
        app = self.app
        self.add_pages(2, dpi=200)
        app.dpi_var.set("200")
        original, small = self.out / "original.pdf", self.out / "klein.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(original)):
            app._save_pdf()
        self.wait()
        app.quality_var.set("screen"); app.clear_var.set(True)
        with patch.object(scanner, "ask_save_file", return_value=str(small)):
            app._save_pdf()
        self.wait()
        self.assertLess(small.stat().st_size, original.stat().st_size)
        self.assertEqual(self.pdf_text(small).count("RECHNUNG 12345"), 2)
        self.assertEqual(app.pages, [])
        self.assertEqual(scanner.save_config.call_args.args[0]["pdf_quality"], "screen")

    def test_quick_scan_saves_only_the_new_page(self):
        import pikepdf
        app = self.app
        self.add_pages(1)
        app.pfx_var.set("Beleg")                             # von Hand ohne Datum
        (self.out / "Beleg.pdf").write_bytes(b"vorhanden")
        shutil.rmtree(self.out / "neu", ignore_errors=True)
        app.dir_var.set(str(self.out / "neu"))               # Ordner fehlt noch
        app._quick_scan(); self.wait()
        target = self.out / "neu" / "Beleg.pdf"
        self.assertTrue(target.exists(), self.log_text())
        with pikepdf.open(target) as pdf:
            self.assertEqual(len(pdf.pages), 1)
        self.assertEqual(len(app.pages), 2)
        app.dir_var.set(str(self.out))
        app._quick_scan(); self.wait()
        self.assertEqual((self.out / "Beleg.pdf").read_bytes(), b"vorhanden")
        self.assertTrue((self.out / "Beleg_001.pdf").exists())

    def test_failed_ocr_leaves_no_file_and_reports_the_error(self):
        app = self.app
        self.add_pages(1)
        app.lang_var.set("xx_gibt_es_nicht")
        target = self.out / "fehler.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertFalse(target.exists())
        scanner.messagebox.showerror.assert_called_once()
        self.assertTrue(app._has_unsaved_changes())

    def test_images_and_pdf_can_be_opened_as_pages(self):
        app = self.app
        photo = Path(self.tmp.name) / "foto.png"
        Image.new("RGBA", (1000, 1414), (255, 255, 255, 0)).save(photo)   # ohne Auflösung
        source = sample_page(Path(self.tmp.name) / "quelle.tiff")
        pdf = Path(self.tmp.name) / "quelle.pdf"
        with Image.open(source) as im:
            im.convert("RGB").save(pdf, "PDF", resolution=100.0)
        broken = Path(self.tmp.name) / "kaputt.jpg"
        broken.write_bytes(b"kein Bild")
        with patch.object(scanner, "ask_open_files",
                          return_value=(str(photo), str(pdf), str(broken))):
            app._open_files()
        self.wait()
        self.assertEqual(len(app.pages), 2, self.log_text())
        with Image.open(app.pages[0]) as im:
            self.assertEqual(im.mode, "RGB")
            self.assertEqual(im.getpixel((5, 5)), (255, 255, 255))     # Transparenz wird weiß
            self.assertAlmostEqual(im.height / scanner.image_dpi(im, None) * 25.4, 297, delta=3)
        with Image.open(app.pages[1]) as im:
            self.assertEqual(im.mode, "L")
            self.assertAlmostEqual(im.width / scanner.image_dpi(im, None) * 25.4, 210, delta=2)
        scanner.messagebox.showwarning.assert_called_once()

    def make_pdf(self, name, color="white", pages=1, password=None):
        path = Path(self.tmp.name) / name
        images = [Image.new("RGB", (413, 585), color) for _ in range(pages)]
        images[0].save(path, "PDF", resolution=50.0, save_all=True, append_images=images[1:])
        if password:
            import pikepdf
            with pikepdf.Pdf.open(path, allow_overwriting_input=True) as pdf:
                pdf.save(path, encryption=pikepdf.Encryption(owner=password, user=password))
        return str(path)

    def test_files_are_inserted_after_the_selected_page_in_color(self):
        app = self.app                                      # Farbmodus steht auf "Gray"
        first, second = self.add_pages(2)
        app._thumb_select(0, first)
        with patch.object(scanner, "ask_open_files",
                          return_value=(self.make_pdf("rot.pdf", "red", pages=2),)):
            app._insert_files()
        self.wait()
        self.assertEqual(len(app.pages), 4, self.log_text())
        self.assertEqual((app.pages[0], app.pages[3]), (first, second))
        self.assertEqual(app._active_idx, 1)
        with Image.open(app.pages[1]) as im:
            self.assertEqual(im.mode, "RGB")
            self.assertGreater(im.getpixel((50, 50))[0], 240)
            self.assertLess(im.getpixel((50, 50))[1], 20)

    def test_open_replaces_adds_or_keeps_pages(self):
        app = self.app
        old = self.add_pages(1)
        pdf = self.make_pdf("neu.pdf")
        with patch.object(scanner.messagebox, "askyesnocancel", return_value=None) as ask:
            app.open_paths([pdf])
            self.assertEqual((app.busy, app.pages), (False, old))
            ask.return_value = False
            app.open_paths([pdf])
            self.wait()
            self.assertEqual(len(app.pages), 2)
            ask.return_value = True
            broken = Path(self.tmp.name) / "kaputt.pdf"
            broken.write_bytes(b"kein PDF")
            app.open_paths([str(broken)])
            self.wait()
            self.assertEqual(len(app.pages), 2)             # nichts lesbar: Seiten bleiben
            app.open_paths([pdf])
            self.wait()
        self.assertEqual(len(app.pages), 1)
        self.assertNotIn(old[0], app.pages)
        self.assertFalse(os.path.exists(old[0]))

    def test_blank_page_is_inserted_editable_and_saved(self):
        import pikepdf
        app = self.app
        app._add_blank_page()                           # ohne Seiten: A4
        with Image.open(app.pages[0]) as im:
            self.assertEqual((im.size, scanner.image_dpi(im)), ((2480, 3508), 300))
        app._remove_page()
        first, last = self.add_pages(2)
        app._thumb_select(0, first)
        app._rotate(90)
        app._blank_btn.invoke()
        self.assertEqual((app.pages[0], app.pages[2], app._active_idx), (first, last, 1))
        with Image.open(app.pages[1]) as im:            # Format der markierten Seite
            self.assertEqual((im.size, scanner.image_dpi(im)), ((1169, 827), 100))
            self.assertEqual(im.getextrema(), (255, 255))
        self.assertTrue(app._has_unsaved_changes())
        app._thumb_select(2, last); app._add_blank_page()      # bleibt wirklich leer
        app._thumb_select(1, None)
        app._annotations[app.pages[1]].append({"type": "text", "coords": (.1, .3, .1, .3),
                                               "text": "DECKBLATT", "size": 40, "color": "#000000"})
        target = self.out / "leer.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertTrue(target.exists(), self.log_text())
        with pikepdf.open(target) as pdf:
            self.assertEqual(len(pdf.pages), 4)
        self.assertIn("DECKBLATT", self.pdf_text(target))

    def test_open_dialog_sorts_filters_and_remembers_everything(self):
        app = self.app
        docs = Path(self.tmp.name) / "docs"; (docs / "Unterordner").mkdir(parents=True)
        for i, name in enumerate(["b10.pdf", "b2.pdf", "a.png", "notiz.txt", ".geheim.pdf"]):
            (docs / name).write_bytes(b"x" * (i + 1) * 10)
            os.utime(docs / name, (1e9 + i * 1e5,) * 2)
        names = lambda d: [os.path.basename(p) for p, _dir in d._entries.values()]
        errors = []

        def dialog(steps, ask=lambda: app._ask_files("Öffnen")):
            def run():
                d = next(w for w in app.winfo_children() if isinstance(w, scanner.OpenDialog))
                try:
                    d.update(); steps(d)
                except Exception as e:
                    errors.append(e)
                finally:
                    if d.winfo_exists(): d._cancel()
            app.after(400, run)
            result = ask()
            if errors: raise errors[0]
            return result

        def first(d):
            labels = [d.menu.entrycget(i, "label") for i in range(d.menu.index("end") + 1)]
            self.assertEqual(labels, ["Datei", "Ansicht", "Sortieren", "Gehe zu"])
            d.go(str(docs))
            self.assertEqual(names(d), ["Unterordner", "a.png", "b2.pdf", "b10.pdf"])
            d._sort_by("date"); d._sort_by("date")
            self.assertEqual(names(d), ["Unterordner", "a.png", "b2.pdf", "b10.pdf"])
            d._filter.set("pdf"); d._toggle_hidden()
            self.assertEqual(names(d), ["Unterordner", ".geheim.pdf", "b2.pdf", "b10.pdf"])
            d._search.set("B1"); self.assertEqual(names(d), ["b10.pdf"])
            d._search.set("")
            d.go(str(docs / "Unterordner")); d.up()
            self.assertEqual(d._selected(), [(str(docs / "Unterordner"), True)])
            d.go("/gibt/es/nicht"); self.assertEqual(d._folder, str(docs))
            d.geometry("900x500"); d._tree.column("date", width=200); d.update()
            self.wait_for(lambda: d.winfo_width() == 900)
            d._select_all(); d._accept()
        self.assertEqual([os.path.basename(p) for p in dialog(first)], [".geheim.pdf", "b2.pdf", "b10.pdf"])
        saved = scanner.save_config.call_args.args[0]["open_dialog"]
        self.assertEqual((saved["size"], saved["folder"], saved["recent"]), ([900, 500], str(docs), [str(docs)]))

        def second(d):
            self.assertEqual((d.winfo_width(), d.winfo_height()), (900, 500))
            self.assertEqual((d._folder, d._sort.get(), d._desc.get(), d._filter.get(), d._hidden.get()),
                             (str(docs), "date", True, "pdf", True))
            self.assertEqual(d._tree.column("date", "width"), 200)
            total = sum(d._tree.column(c, "width") for c in ("#0", "date", "size", "type"))
            self.assertLessEqual(total, d._tree.winfo_width())      # keine Spalte abgeschnitten
        self.assertEqual(dialog(second), [])                    # abgebrochen

        def image(d):
            self.assertEqual((d._filter.get(), str(d._tree.cget("selectmode"))), ("image", "browse"))
            d.go(str(docs / "Unterordner"))
        dialog(image, lambda: app._ask_files("Bild", image=True))
        self.assertEqual(app._open_state["folder"], str(docs))  # Ordner bleiben getrennt
        self.assertEqual(app._open_state["image_dir"], str(docs / "Unterordner"))
        self.assertEqual(app._open_state["filter"], "pdf")

    def test_save_dialog_names_confirms_and_remembers(self):
        app = self.app
        (self.out / "Alt.pdf").write_bytes(b"alt"); (self.out / "Ablage").mkdir()
        pdf, images = [("PDF", (".pdf",))], [("PNG", (".png",)), ("JPEG", (".jpg", ".jpeg"))]
        settings = {"save_dir": str(self.out), "prefix": "2026-12-29 Miete"}
        errors = []

        def dialog(steps, formats=pdf, confirm=True):
            def run():
                d = next(w for w in app.winfo_children() if isinstance(w, scanner.SaveDialog))
                try:
                    d.update(); steps(d)
                except Exception as e:
                    errors.append(e)
                finally:
                    if d.winfo_exists(): d._cancel()
            app.after(400, run)
            result = app._ask_target("Speichern", settings, formats, confirm)
            if errors: raise errors[0]
            return os.path.relpath(result, self.out) if result else ""

        def check(d):
            self.assertEqual(d._file_name.get(), "2026-12-29 Miete.pdf")
            self.assertEqual(d._name_entry.selection_get(), "2026-12-29 Miete")
            d.geometry("880x480"); d.update()
            self.wait_for(lambda: d.winfo_width() == 880)
            d._sort_by("date")
            d._file_name.set("Miete 12.2026"); d._accept()
        self.assertEqual(dialog(check), "Miete 12.2026.pdf")

        def replace(answer):
            def steps(d):
                self.assertEqual((d.winfo_width(), d.winfo_height(), d._sort.get()), (880, 480, "date"))
                row = next(r for r, (p, _d) in d._entries.items() if p.endswith("Alt.pdf"))
                d._tree.selection_set(row); d.update()
                self.assertEqual(d._file_name.get(), "Alt.pdf")
                with patch.object(scanner.messagebox, "askyesno", return_value=answer) as ask:
                    d._accept()
                    ask.assert_called_once()
                if not answer:
                    self.assertTrue(d.winfo_exists())
                    d._file_name.set("Getippt"); d.refresh()     # Name bleibt beim Aktualisieren
                    self.assertEqual(d._file_name.get(), "Getippt")
            return steps
        self.assertEqual(dialog(replace(False)), "")
        self.assertEqual(dialog(replace(True)), "Alt.pdf")

        def folders(d):
            d._file_name.set("gibt/es/nicht"); d._accept()
            self.assertIn("gibt es nicht", d._info.cget("text"))
            d._file_name.set("Ablage"); d._accept()
            self.assertEqual(d._folder, str(self.out / "Ablage"))
            with patch.object(scanner.simpledialog, "askstring", return_value="Neu"):
                d._new_folder()
            d._file_name.set("x"); d._accept()
        self.assertEqual(dialog(folders), "Ablage/Neu/x.pdf")
        self.assertEqual(app._save_dir(), str(self.out / "Ablage" / "Neu"))

        def jpeg(d):
            d._format.set(".jpg"); d._format_chosen()
            self.assertEqual(d._file_name.get(), "2026-12-29 Miete.jpg")
            d._accept()
        self.assertEqual(dialog(jpeg, images), "2026-12-29 Miete.jpg")
        self.assertEqual(dialog(lambda d: d._accept(), images), "2026-12-29 Miete.jpg")   # gemerkt
        self.assertEqual(dialog(lambda d: d._accept()), "2026-12-29 Miete.pdf")
        saved = scanner.save_config.call_args.args[0]["save_dialog"]
        self.assertEqual((saved["size"], saved["recent"][0]), ([880, 480], str(self.out)))

    def test_pdf_info_is_filled_from_name_date_and_text_and_can_be_changed(self):
        import pikepdf
        from datetime import date
        app = self.app
        page = Path(app._tmp("bon"))
        img = Image.new("L", (1240, 1754), 255)
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        for i, line in enumerate(["Rechnung", "Rechnungsnummer: 55581073", "Summe EUR 36,51",
                                  "Mastercard EUR 36,51", "Rechnung-Nr. 99999999"]):
            draw.text((120, 150 + i * 130), line, fill=0, font=font)
        scanner.save_tiff(img, str(page), 150)
        app._add_pages([str(page)])
        app._set_scan_date(date(2026, 12, 24))
        app.meta_author_var.set("Musterfirma"); app.meta_keywords_var.set("Kassenbuch")
        # Geschwärztes darf auch in den Angaben nicht auftauchen.
        app._annotations[app.pages[0]].append({"type": "redact", "coords": (.05, .14, .95, .19)})
        target = self.out / "Supermarkt_Einkauf_20261224_101511.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertTrue(target.exists(), self.log_text())
        with pikepdf.open(target) as pdf:
            info = {k: str(v) for k, v in pdf.docinfo.items()}
            self.assertTrue(pdf.is_linearized)
            self.assertEqual(str(pdf.Root.Lang), "de-DE")
            with pdf.open_metadata() as xmp:
                self.assertEqual(xmp["dc:title"], info["/Title"])
        self.assertEqual(info["/Title"], "Supermarkt Einkauf: Rechnung 99999999 vom 24.12.2026")
        self.assertIn("Gesamtbetrag 36,51 EUR, bezahlt mit Mastercard", info["/Subject"])
        self.assertTrue(info["/Keywords"].startswith("Kassenbuch; Supermarkt Einkauf; Rechnung"))
        self.assertIn("Dezember 2026", info["/Keywords"])
        self.assertEqual((info["/Author"], info["/Creator"], info["/Betrag"]),
                         ("Musterfirma", "Scanner OCR PDF", "36,51 EUR"))
        self.assertIn("/ModDate", info)
        self.assertNotIn("55581073", " ".join(info.values()))

        stamp = target.stat().st_mtime_ns
        app._edit_pdf_info(str(target))
        dialog = next(w for w in app.winfo_children() if isinstance(w, scanner.PdfInfoDialog))
        dialog._set("title", "Eigener Titel"); dialog._set("author", "")
        dialog.save_btn.invoke()
        self.assertFalse(dialog.winfo_exists())
        read = scanner.read_pdf_info(str(target))
        self.assertEqual((read["fields"]["title"], read["fields"]["author"]), ("Eigener Titel", ""))
        self.assertEqual((read["day"], target.stat().st_mtime_ns), (date(2026, 12, 24), stamp))
        self.assertIn("Mastercard", self.pdf_text(target))
        with pikepdf.open(target) as pdf:
            self.assertNotIn("/Betrag", pdf.docinfo)        # könnte der Korrektur widersprechen
        self.assertEqual([p.name for p in self.out.iterdir()], [target.name])   # kein Rest

        with pikepdf.open(target) as pdf:
            pdf.save(self.out / "zu.pdf", encryption=pikepdf.Encryption(owner="x", user=""))
        app._edit_pdf_info(str(self.out / "zu.pdf"))
        dialog = next(w for w in app.winfo_children() if isinstance(w, scanner.PdfInfoDialog))
        self.assertEqual(str(dialog.save_btn.cget("state")), "disabled")
        dialog.destroy()

    def test_old_settings_with_the_name_in_every_field_keep_only_the_author(self):
        app = self.app
        old = {**scanner.DEFAULTS, **{f"meta_{k}": "Ich" for k in scanner.INFO_KEYS}, "meta_title": "T"}
        app.cfg = old; app._apply_config()
        self.assertEqual([getattr(app, f"meta_{k}_var").get() for k in scanner.INFO_KEYS],
                         ["T", "", "Ich", "", "", ""])
        app.cfg = {**old, "meta_auto": True}; app._apply_config()     # später bewusst eingetragen
        self.assertEqual(app.meta_subject_var.get(), "Ich")

    def test_invoice_start_can_be_chosen(self):
        app = self.app
        def answer(text):
            def run():
                dialog = next(w for w in app.winfo_children()
                              if isinstance(w, scanner.tk.Toplevel) and w.title() == "E-Rechnung")
                next(w for w in dialog.winfo_children() if w.winfo_class() == "Button"
                     and w.cget("text").startswith(text)).invoke()
            app.after(200, run)
            return app._ask_invoice_start()
        self.assertEqual([answer(t) for t in ("Eigene", "Erhaltene", "Leeres", "Abbrechen")],
                         ["own", "received", "", None])

    def test_import_waits_for_a_running_job(self):
        app = self.app
        self.add_pages(2)
        pdf = self.make_pdf("spaet.pdf")
        app._busy(True)
        with patch.object(app, "_start_job") as start:
            app._start_import([pdf])
            start.assert_not_called()
        app._busy(False)
        new = [sample_page(Path(app._workdir) / "neu.tiff", 100)]
        app._add_pages(new, at=9)                       # Stelle gibt es nicht mehr
        self.assertEqual((app.pages[-1:], app._active_idx), (new, 2))

    def test_cancelled_replace_keeps_the_old_pages(self):
        app = self.app
        old = self.add_pages(1)
        real, new = app._import_pdf, []
        def cancel_after_first(*args):
            if new:
                raise scanner.Cancelled()
            new.extend(real(*args))
            return list(new)
        app._import_pdf = cancel_after_first
        with patch.object(scanner.messagebox, "askyesnocancel", return_value=True):
            app.open_paths([self.make_pdf("a.pdf"), self.make_pdf("b.pdf")])
        self.wait()
        self.assertEqual(app.pages, old)
        self.assertFalse(os.path.exists(new[0]))

    def test_protected_pdf_asks_for_the_password(self):
        app = self.app
        pdf = self.make_pdf("geheim.pdf", password="äpfel")
        with patch.object(scanner.simpledialog, "askstring", side_effect=["falsch", "äpfel"]) as ask:
            app.open_paths([pdf])
            self.wait()
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(len(app.pages), 1, self.log_text())
        self.assertEqual(list(Path(app._workdir).rglob("offen.pdf")), [])
        with patch.object(scanner.simpledialog, "askstring", return_value=None):
            app._start_import([pdf])
        self.assertFalse(app.busy)
        self.assertEqual(len(app.pages), 1)

    def test_edited_pages_can_be_saved_as_images(self):
        app = self.app
        paths = self.add_pages(2)
        app._annotations[paths[0]] = [{"type": "redact", "coords": (0.0, 0.0, 0.5, 0.5)}]
        for suffix in ("png", "jpg", "tif"):
            with patch.object(scanner, "ask_save_file",
                              return_value=str(self.out / f"seite.{suffix}")):
                app._save_images()
            self.wait()
            files = sorted(self.out.glob(f"*.{suffix}"))
            self.assertEqual([f.name for f in files], [f"seite-01.{suffix}", f"seite-02.{suffix}"],
                             self.log_text())
            with Image.open(files[0]) as im:
                self.assertLess(im.convert("L").getpixel((20, 20)), 10)
                self.assertAlmostEqual(scanner.image_dpi(im, None), 100, delta=1)
        self.assertFalse(app._has_unsaved_changes())
        app._annotations[paths[1]] = [{"type": "erase", "coords": (0.0, 0.0, 0.1, 0.1)}]
        self.assertTrue(app._has_unsaved_changes())
        before = (self.out / "seite-01.png").read_bytes()
        app._annotations[paths[0]].clear()
        with patch.object(scanner, "ask_save_file",
                          return_value=str(self.out / "seite.png")), \
             patch.object(scanner.messagebox, "askyesno", return_value=False):
            app._save_images()                              # Überschreiben abgelehnt
        self.assertFalse(app.busy)
        self.assertEqual((self.out / "seite-01.png").read_bytes(), before)

    # ── Verlauf und Objekte ───────────────────────────────────────────────────
    def drag(self, start, end):
        """Mit der Maus auf der Seite ziehen, Angaben von 0 bis 1."""
        from types import SimpleNamespace as Event
        cc = self.app._cc
        (x0, y0), (x1, y1) = cc._cv(*start), cc._cv(*end)
        cc._press(Event(x=x0, y=y0)); cc._motion(Event(x=x1, y=y1)); cc._release(Event(x=x1, y=y1))

    def test_undo_and_redo_follow_the_order_of_editing_across_pages(self):
        app = self.app
        first, _second = self.add_pages(2)
        app._thumb_select(0, first)
        app._rotate(90)
        app._set_tool("redact"); self.drag((0.1, 0.1), (0.4, 0.4))
        app._thumb_select(1, None); app._thumb_select(0, None)
        def size():
            with Image.open(first) as im:
                return im.size
        app._undo_action()                              # zuerst die Schwärzung
        self.assertEqual((app._annotations[first], size()), ([], (1169, 827)))
        app._undo_action()                              # dann die Drehung
        self.assertEqual(size(), (827, 1169))
        app._redo_action(); app._redo_action()
        self.assertEqual((len(app._annotations[first]), size()), (1, (1169, 827)))
        app._undo_action(); app._rotate(90)             # neuer Schritt verwirft Redo
        self.assertEqual(app._cc.history.redo, [])

    def test_removed_pages_come_back_with_their_annotations(self):
        app = self.app
        pages = self.add_pages(3)
        app._thumb_select(1, None)
        app._set_tool("erase"); self.drag((0.2, 0.2), (0.5, 0.5))
        app._remove_page()
        app._undo_action()
        self.assertEqual(app.pages, pages)
        self.assertEqual(app._active_idx, 1)
        self.assertEqual(len(app._annotations[pages[1]]), 1)
        app._rm_all()
        self.assertEqual(app.pages, [])
        app._undo_action()
        self.assertEqual(app.pages, pages)
        self.assertTrue(all(os.path.exists(p) for p in pages))

    def test_areas_and_texts_can_be_selected_changed_and_deleted(self):
        from types import SimpleNamespace as Event
        app = self.app
        (path,) = self.add_pages(1)
        cc, anns = app._cc, app._annotations[path]
        app._set_tool("redact"); self.drag((0.1, 0.1), (0.3, 0.3))
        app._set_tool("text"); cc._open_text_entry(0.5, 0.5); cc._text_entry.insert("1.0", "Alt")
        app._set_tool("object")
        self.drag((0.2, 0.2), (0.3, 0.3))               # verschieben
        self.drag((0.4, 0.4), (0.45, 0.35))             # Ecke rechts unten, frei ziehen
        for got, want in zip(anns[0]["coords"], (0.2, 0.2, 0.45, 0.35)):
            self.assertAlmostEqual(got, want, places=2)
        x, y = cc._cv(0.51, 0.51)
        cc._press(Event(x=x, y=y)); cc._release(Event(x=x, y=y))
        self.assertIs(cc.selected_object(), anns[1])
        app._txt_size_var.set(24); app._txt_color_var.set("#FF453A"); app._update_text_props()
        self.assertEqual((anns[1]["size"], anns[1]["color"]), (24, "#FF453A"))
        cc._double(Event(x=x, y=y))
        self.assertEqual(cc._text_entry.get("1.0", "end-1c"), "Alt")
        cc._text_entry.delete("1.0", "end"); cc._text_entry.insert("1.0", "Neu")
        cc.commit_text()
        self.assertEqual([a.get("text") for a in anns], [None, "Neu"])
        app._undo_action()
        self.assertEqual(anns[1]["text"], "Alt")
        cc._press(Event(x=x, y=y)); cc._release(Event(x=x, y=y))
        app._delete_key()
        self.assertEqual([a["type"] for a in anns], ["redact"])
        self.assertEqual(len(app.pages), 1)

    def test_text_at_the_edge_turns_with_the_page(self):
        app = self.app
        (path,) = self.add_pages(1)
        app._annotations[path].append({"type": "text", "coords": (0.1, 0.02, 0.1, 0.02),
                                       "text": "OBEN\nLINKS", "size": 30, "color": "#FF0000"})
        def red():
            with Image.open(app._bake_annotations(path, app._annotations[path])) as im:
                r, g, _b = im.convert("RGB").split()
                mask = scanner.ImageChops.subtract(r, g).point(lambda p: 255 if p > 200 else 0)
                return mask.histogram()[255], mask.getbbox(), im.size
        before, box, (w, h) = red()
        for angle in (90, 180, 270):
            app._rotate(90)
            count, turned, _size = red()
            self.assertAlmostEqual(count, before, delta=before * 0.03, msg=f"{angle}°")
        app._rotate(90)
        self.assertEqual(red()[1], box)

    def test_typed_text_survives_a_new_page_and_switching_windows(self):
        app = self.app
        (path,) = self.add_pages(1)
        app._set_tool("text")
        app._cc._open_text_entry(0.2, 0.2)
        app._cc._text_entry.insert("1.0", "Notiz")
        with patch.object(app._cc, "focus_get", return_value=None):   # anderes Programm vorn
            app._cc._focusout_text(app._cc._text_entry)
        self.assertIsNotNone(app._cc._text_entry)
        self.add_pages(1)
        self.assertEqual(app._annotations[path][0]["text"], "Notiz")

    def test_tools_need_a_page(self):
        app = self.app
        app._do_preview(); self.wait()
        app._set_tool("redact")
        self.assertIsNone(app._current_tool)
        self.assertEqual(str(app._tool_btns["redact"].cget("state")), "disabled")
        self.add_pages(1)
        self.assertEqual(str(app._tool_btns["redact"].cget("state")), "normal")

    def test_missing_paper_sources_are_disabled_and_names_translated(self):
        app = self.app
        hp = "    --source Flatbed|ADF [Flatbed]\n        Selects the scan source"
        self.assertEqual(scanner.parse_sources(hp), {"Flatbed": "Flatbed", "ADF": "ADF"})
        self.assertEqual(scanner.parse_sources("  --source FlatBed|Automatic Document Feeder|ADF Duplex [x]"),
                         {"Flatbed": "FlatBed", "ADF": "Automatic Document Feeder", "ADF Duplex": "ADF Duplex"})
        self.assertEqual(scanner.parse_sources("open failed"), {})
        app.source_var.set("ADF Duplex")
        app._apply_sources(app.device, scanner.parse_sources(hp))
        self.assertEqual(app.source_var.get(), "ADF")
        self.assertEqual([str(b.cget("state")) for b in app._source_row.winfo_children()],
                         ["normal", "normal", "disabled"])
        app._apply_sources(app.device, {"ADF": "Automatic Document Feeder"})
        app._scan(); self.wait()
        self.assertIn("--source=Automatic Document Feeder", self.commands[-1])
        app._apply_sources(app.device, {})
        self.assertEqual(str(app._source_row.winfo_children()[2].cget("state")), "normal")

    def test_pages_can_be_dragged_to_a_new_place(self):
        from types import SimpleNamespace as Event
        app = self.app
        a, b, c = self.add_pages(3)
        strip = app._strip
        strip.yview_moveto(0)
        row = strip._row()
        strip._click(Event(x=20, y=row // 2))
        strip._drag(Event(x=20, y=round(row * 1.9))); strip._release(Event(x=20, y=0))
        self.assertEqual(app.pages, [b, a, c])
        self.assertEqual(app._active_idx, 1)

    # ── Seite verbessern ──────────────────────────────────────────────────────
    def test_skewed_page_is_straightened_and_redactions_stay_covered(self):
        app = self.app
        (path,) = self.add_pages(1)
        with Image.open(path) as im:
            page = im.convert("L")
        draw = scanner.ImageDraw.Draw(page)
        for i in range(20):
            draw.text((100, 200 + i * 40), "Eine Zeile mit gewöhnlichem Text darin",
                      fill=0, font=scanner.annotation_font(20))
        scanner.save_tiff(page.rotate(-2.5, Image.BICUBIC, fillcolor=255), path, 100)
        app._reload_page(0)
        app._annotations[path].append({"type": "redact", "coords": (0.6, 0.6, 0.9, 0.7)})
        app._deskew()
        with Image.open(path) as im:
            self.assertAlmostEqual(scanner.skew_angle(im), 0, delta=0.3)
            self.assertEqual(im.size, page.size)
        x0, y0, x1, y1 = app._annotations[path][0]["coords"]
        self.assertGreater((x1 - x0) * (y1 - y0), 0.03)     # umschließt die gedrehte Fläche
        self.assertIn("2.5° gerade gerichtet", self.log_text())
        app._undo_action()
        self.assertEqual(app._annotations[path][0]["coords"], (0.6, 0.6, 0.9, 0.7))
        blank = Image.new("L", (800, 1100), 255)
        self.assertEqual(scanner.skew_angle(blank), 0.0)

    def test_correction_applies_to_the_shown_page(self):
        app = self.app
        (path,) = self.add_pages(1)
        with Image.open(path) as im:
            scanner.save_tiff(Image.new("L", im.size, 100), path, 100)
        app.br_var.set(150); app._correct_page()
        with Image.open(path) as im:
            self.assertEqual(im.getpixel((5, 5)), 150)
        app._undo_action()
        with Image.open(path) as im:
            self.assertEqual(im.getpixel((5, 5)), 100)

    # ── Speichern ─────────────────────────────────────────────────────────────
    def test_pdf_without_ocr_is_lossless_and_has_the_right_size(self):
        import pikepdf
        app = self.app
        app.ocr_var.set(False); app.txt_var.set(True)
        paths = self.add_pages(3)
        with Image.open(paths[0]) as im:
            scanner.save_tiff(im.convert("1"), paths[1], 100)
            color = im.convert("RGB"); color.paste((200, 30, 40), (50, 50, 300, 200))
        scanner.save_tiff(color, paths[2], 100)
        target = self.out / "bild.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertEqual([f.name for f in self.out.iterdir()], ["bild.pdf"], self.log_text())
        with pikepdf.open(target) as pdf:
            for page, path in zip(pdf.pages, paths):
                self.assertAlmostEqual(float(page.mediabox[2]), 595, delta=2)
                stored = pikepdf.PdfImage(page.images["/Im0"]).as_pil_image()
                with Image.open(path) as im:
                    self.assertEqual(stored.convert("RGB").tobytes(), im.convert("RGB").tobytes())
        self.assertEqual(self.pdf_text(target), "")

    def test_names_folders_and_foreign_text_files_are_respected(self):
        app = self.app
        self.add_pages(1)
        app.txt_var.set(True)
        (self.out / "Miete 12.txt").write_text("meine Notizen")
        with patch.object(scanner, "ask_save_file",
                          return_value=str(self.out / "Miete 12.2026.pdf")):
            app._save_pdf()
        self.wait()
        self.assertTrue((self.out / "Miete 12.2026.pdf").exists(), self.log_text())
        with patch.object(scanner, "ask_save_file",
                          return_value=str(self.out / "Miete 12.pdf")):
            app._save_pdf()
        self.wait()
        self.assertEqual((self.out / "Miete 12.txt").read_text(), "meine Notizen")
        self.assertIn("RECHNUNG", (self.out / "Miete 12_001.txt").read_text())
        app.dir_var.set("~/Scans")
        self.assertEqual(app._save_dir(), str(Path.home() / "Scans"))

    def test_single_page_can_be_saved_and_only_that_page_counts_as_saved(self):
        import pikepdf
        app = self.app
        app.ocr_var.set(False); app.clear_var.set(True)
        _first, second = self.add_pages(2)
        target = self.out / "eine.pdf"
        with patch.object(scanner, "ask_save_file", return_value=str(target)):
            app._save_pdf(only=1)
        self.wait()
        with pikepdf.open(target) as pdf:
            self.assertEqual(len(pdf.pages), 1)
        self.assertEqual(len(app.pages), 2)
        self.assertTrue(app._has_unsaved_changes())
        app._thumb_select(0, None); app._remove_page()
        app._order_changed = False
        self.assertEqual(app.pages, [second])
        self.assertFalse(app._has_unsaved_changes())

    def test_quick_scan_takes_the_whole_stack_and_leaves_nothing_unsaved(self):
        import pikepdf
        app = self.app
        app.ocr_var.set(False); app.source_var.set("ADF")
        self.assertEqual(app._scan_btn.cget("text"), "Stapel scannen")
        app._quick_scan(); self.wait()
        (target,) = self.out.glob("*.pdf")
        with pikepdf.open(target) as pdf:
            self.assertEqual(len(pdf.pages), 3)
        self.assertFalse(app._has_unsaved_changes())
        app._scan(); self.wait()                        # Hauptknopf zieht den Stapel ein
        self.assertEqual(len(app.pages), 6)

    def test_opened_file_counts_as_saved_until_it_is_changed(self):
        app = self.app
        app.open_paths([self.make_pdf("brief.pdf")]); self.wait()
        self.assertFalse(app._has_unsaved_changes())
        with Image.open(app.pages[0]) as im:
            self.assertEqual(scanner.image_dpi(im), 300)   # Scanner steht auf 150 dpi
        app._rotate(90)
        self.assertTrue(app._has_unsaved_changes())

    def test_invoice_shows_pages_with_redactions(self):
        import urllib.request
        from io import BytesIO
        app = self.app
        (path,) = self.add_pages(1)
        app._annotations[path].append({"type": "redact", "coords": (0.0, 0.0, 0.5, 0.5)})
        with patch("webbrowser.open", return_value=True):
            with patch.object(app, "_ask_invoice_start", return_value="received"):
                app._open_einvoice()
            self.assertEqual(app._invoice_bridge.context["prefill"], "received")
        try:
            url = app._invoice_bridge.url + "api/page/0"
            # Die Antwort braucht den Hauptthread nicht.
            with urllib.request.urlopen(url, timeout=20) as answer:
                shown = Image.open(BytesIO(answer.read())).convert("L")
            self.assertLess(shown.getpixel((20, 20)), 10)
            self.assertEqual(list(Path(app._workdir).glob("baked_*")), [])
        finally:
            app._invoice_bridge.close()

    def test_running_job_can_be_cancelled(self):
        app = self.app
        def job():
            try:
                app._run(["sleep", "60"], timeout=120)
            except BaseException as error:
                app._job_failed("Test", error)
            finally:
                app._ui(lambda: app._busy(False))
        app._start_job(job)
        self.assertEqual(str(app._cancel_btn.cget("state")), "normal")
        app.after(300, app._cancel_job)
        started = time.time()
        self.wait(30)
        self.assertLess(time.time() - started, 10)
        self.assertIn("Test abgebrochen", self.log_text())
        self.assertEqual(str(app._cancel_btn.cget("state")), "disabled")

    def test_close_asks_before_discarding_unsaved_pages_and_removes_work_files(self):
        app = self.app
        self.add_pages(1)
        workdir = app._workdir
        with patch.object(scanner.messagebox, "askyesno", return_value=False) as ask:
            app._close()
            ask.assert_called_once()
        self.assertTrue(app.winfo_exists())
        self.assertTrue(os.path.isdir(workdir))
        real_destroy = app.destroy
        with patch.object(app, "destroy", side_effect=lambda: shutil.rmtree(workdir)):
            app._close()                                # bestätigt (askyesno → True)
        self.assertFalse(os.path.isdir(workdir))
        app.destroy = real_destroy


if __name__ == "__main__":
    unittest.main()
