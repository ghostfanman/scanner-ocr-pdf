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
        self.assertEqual(app._current_tool, "image")
        self.assertIs(app._annotations[app.pages[0]][-1], ann)
        self.assertIs(cc.selected_image(), ann)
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
        with patch.object(scanner.filedialog, "asksaveasfilename", return_value=str(target)):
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
        self.assertFalse(app._dirty)
        self.assertEqual(len(app.pages), 2)
        self.assertEqual(list(Path(app._workdir).glob("ocr_*")), [])
        self.assertEqual(list(Path(app._workdir).glob("baked_*")), [])

    def test_smaller_pdf_keeps_text_and_pages_can_be_cleared_after_saving(self):
        app = self.app
        self.add_pages(2, dpi=200)
        app.dpi_var.set("200")
        original, small = self.out / "original.pdf", self.out / "klein.pdf"
        with patch.object(scanner.filedialog, "asksaveasfilename", return_value=str(original)):
            app._save_pdf()
        self.wait()
        app.quality_var.set("screen"); app.clear_var.set(True)
        with patch.object(scanner.filedialog, "asksaveasfilename", return_value=str(small)):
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
        with patch.object(scanner.filedialog, "asksaveasfilename", return_value=str(target)):
            app._save_pdf()
        self.wait()
        self.assertFalse(target.exists())
        scanner.messagebox.showerror.assert_called_once()
        self.assertTrue(app._dirty)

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
        with patch.object(scanner.filedialog, "askopenfilenames",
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
