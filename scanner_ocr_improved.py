#!/usr/bin/env python3


import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import subprocess, threading, os, sys, tempfile, shutil, json, copy, re, queue, time
import gc, faulthandler, signal, functools, itertools, math, array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, date
from typing import Any
import calendar
import webbrowser
from document_text import (FACT_KEYS, describe_document, document_facts, find_amount, find_issuer,
                           join_keywords, split_keywords)
from ui_scaling import UIScaler, automatic_scale, scale_dialog

try:
    from PIL import (Image, ImageTk, ImageEnhance, ImageOps, ImageFilter,
                     ImageChops, ImageDraw, ImageFont, ImageSequence)
except ImportError:
    sys.exit("Fehler: Pillow fehlt  →  pip install pillow")
# Alle Bildformate jetzt im Hauptthread laden. Sonst holt Pillow das beim ersten
# TIFF nach, gleichzeitig im Hauptthread und im Miniatur-Thread: dabei ist das
# Fenster nach dem ersten Scan dauerhaft eingefroren.
Image.init()
try:
    import pytesseract  # noqa
except ImportError:
    sys.exit("Fehler: pytesseract fehlt  →  pip install pytesseract")

# ── A4 fest ───────────────────────────────────────────────────────────────────
A4_W_MM     = 210
A4_H_MM     = 297
PREVIEW_DPI = 100   # höher als v3 (75) → präziserer Crop

# ── Konfig ────────────────────────────────────────────────────────────────────
CONFIG_DIR  = Path.home() / ".config" / "scanner_ocr"
CONFIG_FILE = CONFIG_DIR / "settings.json"

DEFAULTS = {
    "device":          "escl:https://192.0.2.10:443",
    "dpi":             "300",
    "color":           "Gray",
    "source":          "Flatbed",
    "lang":            "deu+eng",
    "prefix":          date.today().strftime("%Y-%m-%d"),
    "save_dir":        str(Path.home()),
    "brightness":      100,
    "contrast":        100,
    "window":          "1420x920",
    # PDF-Größe via Ghostscript: "original" | "printer" | "ebook" | "screen"
    "pdf_quality":     "original",
    # Autokontrast + Schärfen nach dem Scan
    "auto_enhance":    False,
    # Leere Seiten beim ADF-Scan weglassen (z. B. Rückseiten bei Duplex)
    "skip_blank":      False,
    # Erkannten Text zusätzlich als .txt neben das PDF legen
    "save_txt":        False,
    # Texterkennung beim Speichern: macht das PDF durchsuchbar
    "ocr":             True,
    # Seitenliste nach dem Speichern leeren
    "clear_after_save": False,
    # Persistente Liste bewährter Scanner: [{"device": "...", "desc": "..."}, …]
    "known_devices": [
        {"device": "escl:https://192.0.2.10:443",
         "desc":   "Beispielgerät, im Bereich Scanner ersetzen"}
    ],
}

# (Beschriftung, Ghostscript-Profil) für die PDF-Größe
PDF_QUALITIES = [("Original", "original"), ("Hoch", "printer"),
                 ("Mittel", "ebook"), ("Klein", "screen")]
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def prefix_with_date(prefix: str, day: date) -> str:
    """Präfix mit dem gewählten Datum: vorhandenes Datum ersetzen, sonst voranstellen."""
    new = day.strftime("%Y-%m-%d")
    prefix = str(prefix).strip()
    if DATE_RE.search(prefix):
        return DATE_RE.sub(new, prefix, count=1)
    return f"{new} {prefix}".strip()
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember"]


class UiQueue:
    """Reicht Funktionen aus Hintergrundthreads an den Hauptthread weiter.

    Threads dürfen Tk nie selbst aufrufen, auch nicht after(): das kann die
    Oberfläche dauerhaft blockieren. Sie legen ihre Funktion hier ab, der
    Hauptthread holt sie in kurzen Abständen ab und führt sie aus.
    """
    INTERVAL_MS = 25
    GC_INTERVAL_S = 2.0

    def __init__(self, root: tk.Misc) -> None:
        self._root = root
        self.heartbeat = time.monotonic()       # liest der Hänger-Wächter
        self._next_gc = 0.0
        # Die Speicherbereinigung räumt auch Tk-Objekte auf und ruft dabei Tk.
        # Sie läuft deshalb nur noch hier im Hauptthread, nie in einem Thread.
        gc.disable()
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._closed = False
        self._job = root.after(self.INTERVAL_MS, self._poll)

    def post(self, fn) -> None:
        """Aus jedem Thread aufrufbar."""
        if not self._closed:
            self._queue.put(fn)

    def _poll(self) -> None:
        self._job = None
        now = self.heartbeat = time.monotonic()
        if now >= self._next_gc:
            self._next_gc = now + self.GC_INTERVAL_S
            if gc.get_count()[0] > 700:
                gc.collect()
        deadline = now + 0.05                   # Oberfläche bleibt bedienbar
        while not self._closed:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass    # Fenster oder Dialog wurde inzwischen geschlossen
            except Exception:
                self._root.report_callback_exception(*sys.exc_info())
            if time.monotonic() > deadline:
                break
        if not self._closed:
            self._job = self._root.after(self.INTERVAL_MS, self._poll)

    def close(self) -> None:
        self._closed = True
        gc.enable()
        if self._job is not None:
            try: self._root.after_cancel(self._job)
            except tk.TclError: pass
            self._job = None


_ui_queue: UiQueue | None = None


def post_ui(fn) -> None:
    """Funktion im Hauptthread ausführen lassen. Aus jedem Thread aufrufbar."""
    if _ui_queue is not None:
        _ui_queue.post(fn)


def start_hang_watchdog(log_path: Path, limit_s: float = 20.0) -> None:
    """Schreibt die Stände aller Threads in eine Datei, wenn das Fenster hängt.

    Automatisch, sobald der Hauptthread länger als limit_s nicht reagiert, und
    von Hand mit: kill -USR1 <PID>. Beendet oder verändert das Programm nicht.
    """
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "w", encoding="utf-8")
        faulthandler.register(signal.SIGUSR1, file=log, all_threads=True)
    except (OSError, ValueError, AttributeError):
        return

    def watch():
        reported = False
        while True:
            time.sleep(5)
            ui = _ui_queue
            if ui is None:
                continue
            stalled = time.monotonic() - ui.heartbeat
            if stalled > limit_s and not reported:
                reported = True
                log.write(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} "
                          f"Fenster reagiert seit {stalled:.0f} s nicht ===\n")
                log.flush()
                faulthandler.dump_traceback(file=log, all_threads=True)
                log.flush()
            elif stalled < limit_s:
                reported = False

    threading.Thread(target=watch, daemon=True, name="hang-watchdog").start()


class Cancelled(Exception):
    """Der Benutzer hat den laufenden Vorgang abgebrochen."""


def load_config() -> dict[str, Any]:
    try:
        if CONFIG_FILE.exists():
            stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if not isinstance(stored, dict):
                raise json.JSONDecodeError("kein JSON-Objekt", "", 0)
            merged = copy.deepcopy(DEFAULTS)
            merged.update(stored)
            return merged
    except json.JSONDecodeError as e:
        print(f"⚠  Config-Datei ungültig ({CONFIG_FILE}): {e}. Standardwerte aktiv")
    except OSError as e:
        print(f"⚠  Config-Lesen fehlgeschlagen ({CONFIG_FILE}): {e}. Standardwerte aktiv")
    return copy.deepcopy(DEFAULTS)

def save_config(cfg: dict[str, Any]) -> None:
    # Atomares Schreiben: erst Temp-Datei befüllen, dann rename, kein korrupter
    # Zustand bei Prozess-Absturz während des Schreibens (POSIX: rename() ist atomar).
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CONFIG_FILE)
    except OSError as e:
        print(f"Config-Fehler: {e}")


# ── Bild-Hilfsfunktionen ──────────────────────────────────────────────────────
def image_dpi(img, fallback=300):
    """Auflösung aus den Bilddaten, sonst fallback."""
    try:
        value = float(img.info.get("dpi", (0, 0))[0])
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        value = 0
    return round(value) if 30 <= value <= 4800 else fallback


def save_tiff(img, path, dpi) -> None:
    """TIFF mit Auflösung und LZW speichern.

    Ohne eingetragene Auflösung rechnet Tesseract mit 70 dpi und das PDF
    bekäme ein Vielfaches der echten Seitengröße.
    """
    if img.mode not in ("1", "L", "RGB"):
        img = img.convert("RGB")
    img.save(path, format="TIFF", dpi=(dpi, dpi), compression="tiff_lzw")


def hex_rgb(value: str) -> tuple[int, int, int]:
    try:
        return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, TypeError, IndexError):
        return (0, 0, 0)


def safe_filename(name: str) -> str:
    """Dateiname ohne Pfadtrenner und in Dateisystemen verbotene Zeichen."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .")


def enhance_image(img):
    """Autokontrast und leichtes Schärfen für blasse Scans."""
    img = ImageOps.autocontrast(img, cutoff=(0.5, 0.5))
    return img.filter(ImageFilter.UnsharpMask(radius=1.5, percent=60, threshold=3))


def correct_image(img, brightness=100, contrast=100, enhance=False, lineart=False):
    """Helligkeit, Kontrast, Verbesserung und S/W auf ein Bild anwenden."""
    img = img.convert("L") if lineart or img.mode not in ("L", "RGB") else img.copy()
    if brightness != 100:
        img = ImageEnhance.Brightness(img).enhance(brightness / 100)
    if contrast != 100:
        img = ImageEnhance.Contrast(img).enhance(contrast / 100)
    if enhance:
        img = enhance_image(img)
    return binarize(img) if lineart else img


def skew_angle(img, limit: float = 5.0) -> float:
    """Winkel in Grad, um den das Bild gegen den Uhrzeigersinn gedreht gerade steht.

    Bei waagerechten Zeilen wechseln sich volle und leere Bildzeilen am
    stärksten ab. 0.0, wenn sich keine klare Schräglage zeigt.
    """
    gray = img.convert("L")
    gray.thumbnail((900, 900), Image.BILINEAR)
    ink = ImageOps.invert(binarize(gray).convert("L"))
    # Ränder weglassen: Schatten und Papierkanten täuschen sonst eine Lage vor.
    w, h = ink.size
    ink = ink.crop((round(w * .05), round(h * .05), round(w * .95), round(h * .95))).convert("F")

    def score(angle):
        turned = ink.rotate(angle, Image.BILINEAR, fillcolor=0) if angle else ink
        rows = array.array("f", turned.resize((1, turned.height), Image.BOX).tobytes())
        return sum((a - b) ** 2 for a, b in zip(rows, rows[1:]))

    steps = round(limit * 2)
    best = max((i / 2 for i in range(-steps, steps + 1)), key=score)
    best = max((best + i / 10 for i in range(-5, 6)), key=score)
    if abs(best) < 0.15 or abs(best) > limit or score(best) < score(0) * 1.1:
        return 0.0
    return round(best, 1)


def image_to_pdf(source: str, target: str, dpi: int) -> None:
    """Bild verlustfrei als einseitiges PDF ohne Texterkennung schreiben."""
    import io
    import pikepdf
    with Image.open(source) as im:
        img = im.copy() if im.mode in ("1", "L", "RGB") else im.convert("RGB")
    buffer = io.BytesIO()
    img.save(buffer, "PNG")
    # PDF versteht die gepackten Bilddaten aus PNG unverändert.
    raw, pos, idat = buffer.getvalue(), 8, []
    while pos < len(raw):
        size = int.from_bytes(raw[pos:pos + 4], "big")
        if raw[pos + 4:pos + 8] == b"IDAT":
            idat.append(raw[pos + 8:pos + 8 + size])
        pos += size + 12
    colors, bits = (3 if img.mode == "RGB" else 1), (1 if img.mode == "1" else 8)
    width, height = img.width * 72 / dpi, img.height * 72 / dpi
    with pikepdf.Pdf.new() as pdf:
        image = pikepdf.Stream(pdf, b"".join(idat))
        image.stream_dict = pikepdf.Dictionary(
            Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image,
            Width=img.width, Height=img.height, BitsPerComponent=bits,
            ColorSpace=pikepdf.Name.DeviceRGB if colors == 3 else pikepdf.Name.DeviceGray,
            Filter=pikepdf.Name.FlateDecode,
            DecodeParms=pikepdf.Dictionary(Predictor=15, Colors=colors,
                                           BitsPerComponent=bits, Columns=img.width))
        pdf.add_blank_page(page_size=(width, height))
        page = pdf.pages[0]
        page.obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=image))
        page.obj.Contents = pikepdf.Stream(
            pdf, f"q {width:.3f} 0 0 {height:.3f} 0 0 cm /Im0 Do Q".encode())
        pdf.save(target)


def binarize(img):
    """Graustufen → S/W mit Schwelle nach Otsu.

    Die Schwelle bleibt zwischen 90 und 200, damit eine fast leere Seite
    nicht zur Hälfte schwarz wird.
    """
    gray = img.convert("L")
    hist = gray.histogram()
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    below = below_sum = 0
    best, threshold = 0.0, 128
    for i, h in enumerate(hist):
        below += h
        above = total - below
        if not below or not above:
            continue
        below_sum += i * h
        diff = below_sum / below - (sum_all - below_sum) / above
        variance = below * above * diff * diff
        if variance > best:
            best, threshold = variance, i
    threshold = max(90, min(200, threshold))
    return gray.point(lambda p: 255 if p > threshold else 0, "1")


def is_blank_page(img) -> bool:
    """True, wenn die Seite praktisch keinen Inhalt trägt."""
    gray = img.convert("L")
    w, h = gray.size
    # Ränder weglassen: dort liegen Schatten und Lochungen.
    gray = gray.crop((round(w * 0.04), round(h * 0.04), round(w * 0.96), round(h * 0.96)))
    gray.thumbnail((500, 500), Image.BILINEAR)
    gray = gray.filter(ImageFilter.MedianFilter(3))
    hist = gray.histogram()
    total = sum(hist)
    count, paper = 0, 255
    for value, amount in enumerate(hist):     # Median = Papierfarbe
        count += amount
        if count >= total / 2:
            paper = value
            break
    ink = sum(hist[:max(0, paper - 60)])
    return ink / total < 0.0015


def open_external(path: str) -> None:
    """Datei oder Ordner mit dem Standardprogramm öffnen."""
    try:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        print(f"Öffnen fehlgeschlagen ({path}): {e}")

# ── Farben  (Apple Human Interface Guidelines, Dark Mode) ───────────────────
BG     = "#000000"   # systemBackground
PANEL  = "#1C1C1E"   # secondarySystemBackground
CARD   = "#2C2C2E"   # tertiarySystemBackground
ACCENT = "#3A3A3C"   # quaternarySystemFill
BLUE   = "#0A84FF"   # systemBlue
LBLUE  = "#64D2FF"   # systemCyan / Hinweistexte
TEAL   = "#5AC8FA"   # systemTeal
GREEN  = "#30D158"   # systemGreen
RED    = "#FF453A"   # systemRed
YELLOW = "#FFD60A"   # systemYellow
ORANGE = "#FF9F0A"   # systemOrange
TEXT   = "#FFFFFF"   # label
SUB    = "#8E8E93"   # secondaryLabel / Platzhalter
BORDER = "#38383A"   # separator
CROP_C = "#FFD60A"
RULE_C = "#3A3A3C"

# ── Schrift  (Laufzeit-Erkennung: bevorzugt macOS/Linux-Systemfont) ───────────
# Wird in App.__init__ auf den besten verfügbaren Wert gesetzt.
UI_FONT = "Helvetica"


# Zeilenabstand mehrzeiliger Texte als Vielfaches der Schrifthöhe. Vorschau und
# PDF rechnen mit demselben Wert, damit die Zeilen an derselben Stelle stehen.
TEXT_LINE_FACTOR = 1.25
TEXT_TAB_WIDTH = 4

_ANNOTATION_FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                     "DejaVuSans-Bold.ttf", "Arial Bold.ttf")


# Dieselbe Schrift für die Anzeige, damit Breite und Umbruch zum PDF passen.
ANNOTATION_FAMILY = "DejaVu Sans"


@functools.lru_cache(maxsize=32)
def annotation_font(px: int):
    """Schrift, mit der Text in die Seite gezeichnet wird."""
    for name in _ANNOTATION_FONTS:
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default()


def normalize_text(text: str) -> str:
    """Getippten oder eingefügten Text für die Seite aufbereiten.

    Zeilenumbrüche, Leerzeilen und Einrückungen bleiben erhalten. Fremde
    Zeilenenden (Windows, alter Mac, Unicode) werden vereinheitlicht,
    Tabulatoren zu Leerzeichen, unsichtbare Steuerzeichen entfallen.
    """
    for brk in ("\r\n", "\r", "\u2028", "\u2029", "\x0b", "\x0c", "\x85"):
        text = text.replace(brk, "\n")
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    lines = []
    for line in text.split("\n"):
        line = line.expandtabs(TEXT_TAB_WIDTH)
        line = "".join(ch for ch in line
                       if ch >= " " and ch not in "\x7f\u00ad\u200b\u200c\u200d\u2060\ufeff")
        lines.append(line.rstrip())
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def wrap_text(text: str, max_width: float, font) -> str:
    """Zeilen, die breiter als max_width (Pixel) sind, an Wortgrenzen umbrechen.

    Vorhandene Umbrüche bleiben. Folgezeilen übernehmen die Einrückung.
    """
    def width(part: str) -> float:
        return font.getlength(part)

    out = []
    for line in text.split("\n"):
        if width(line) <= max_width:
            out.append(line)
            continue
        indent = line[:len(line) - len(line.lstrip(" "))]
        if width(indent + "MM") > max_width:
            indent = ""
        current = ""
        for word in line.split():
            candidate = f"{current} {word}" if current else indent + word
            if width(candidate) <= max_width:
                current = candidate
                continue
            if current:
                out.append(current)
            current = indent + word
            while width(current) > max_width and len(current) > len(indent) + 1:
                cut = len(current) - 1      # überlanges Wort hart trennen
                while cut > len(indent) + 1 and width(current[:cut]) > max_width:
                    cut -= 1
                out.append(current[:cut])
                current = indent + current[cut:]
        if current:
            out.append(current)
    return "\n".join(out)


IMAGE_TYPES = "*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp *.gif"
_OVERLAY_TURN = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                 270: Image.Transpose.ROTATE_90}


@functools.lru_cache(maxsize=12)
def overlay_image(path: str, rot: int = 0):
    """Eingefügtes Bild als RGBA, rot Grad im Uhrzeigersinn gedreht."""
    with Image.open(path) as im:
        img = im.convert("RGBA")
    return img.transpose(_OVERLAY_TURN[rot]) if rot in _OVERLAY_TURN else img


def overlay_has_color(img) -> bool:
    """True, wenn das Bild mehr als Graustufen enthält."""
    small = img.convert("RGB")
    small.thumbnail((256, 256))
    r, g, b = small.split()
    return bool(ImageChops.difference(r, g).getbbox() or ImageChops.difference(g, b).getbbox())


def draw_annotations(img, dpi, anns, warn=print) -> tuple[bool, bool]:
    """Zeichnet Annotations in ein RGB-Bild. Seite, PDF und Miniatur nutzen dasselbe.

    Gibt zurück, ob dabei Farbe und ob Graustufen (Fotos) dazugekommen sind.
    """
    ow, oh = img.size
    draw = ImageDraw.Draw(img)
    needs_color = needs_gray = False
    for ann in anns:
        rx0, ry0, rx1, ry1 = ann["coords"]
        x0, y0 = round(rx0 * ow), round(ry0 * oh)
        x1, y1 = round(rx1 * ow), round(ry1 * oh)
        t = ann.get("type")

        if t == "image":
            if x1 <= x0 or y1 <= y0:
                continue
            try:
                pic = overlay_image(ann["path"], ann.get("rot", 0))
            except (OSError, ValueError) as e:
                warn(f"⚠ Eingefügtes Bild fehlt und wurde ausgelassen: {e}")
                continue
            pic = pic.resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
            img.paste(pic, (x0, y0), pic)
            needs_gray = True
            needs_color = needs_color or overlay_has_color(pic)

        elif t in ("redact", "erase"):
            # Nach außen runden: am Rand darf kein Bildpunkt stehen bleiben.
            draw.rectangle([math.floor(rx0 * ow), math.floor(ry0 * oh),
                            math.ceil(rx1 * ow), math.ceil(ry1 * oh)],
                           fill=(0, 0, 0) if t == "redact" else (255, 255, 255))

        elif t == "highlight" and x1 > x0 and y1 > y0:
            # Multiplizieren wie ein echter Textmarker: Schrift bleibt schwarz.
            rgb = hex_rgb(ann.get("color", "#FFD60A"))
            tint = tuple(round(255 - (255 - c) * 0.55) for c in rgb)
            box = (x0, y0, x1, y1)
            region = img.crop(box)
            img.paste(ImageChops.multiply(region, Image.new("RGB", region.size, tint)), box)
            needs_color = True

        elif t == "text":
            rgb = hex_rgb(ann.get("color", "#000000"))
            # size in pt auf dem Papier → Pixel über die Auflösung der Seite
            px = max(1, round(ann.get("size", 14) * dpi / 72))
            font = annotation_font(px)
            lines = ann.get("text", "").split("\n")
            rot = ann.get("rot", 0)
            if rot not in _OVERLAY_TURN:
                target, tx, ty, fill = draw, x0, y0, rgb
            else:
                layer = Image.new("RGBA", (
                    math.ceil(max(font.getlength(line) for line in lines)) + px,
                    math.ceil((len(lines) - 1) * px * TEXT_LINE_FACTOR + px * 1.5)), (*rgb, 0))
                target, tx, ty, fill = ImageDraw.Draw(layer), 0, 0, (*rgb, 255)
            for i, line in enumerate(lines):
                if line:
                    target.text((tx, ty + round(i * px * TEXT_LINE_FACTOR)),
                                line, fill=fill, font=font)
            if rot in _OVERLAY_TURN:
                layer = layer.transpose(_OVERLAY_TURN[rot])
                img.paste(layer, (x0 - (layer.width if rot in (90, 180) else 0),
                                  y0 - (layer.height if rot in (180, 270) else 0)), layer)
            needs_color = needs_color or len(set(rgb)) > 1
    return needs_color, needs_gray


class PageHistory:
    """Undo und Redo einer Seite in der Reihenfolge, in der sie bearbeitet wurde.

    Arten: "crop" (Auswahl), "ann" (Markierungen, Texte, Bilder) und
    "page" (Seitendatei gedreht, zugeschnitten, korrigiert; mit Sicherungsdatei).
    """
    MAX_STEPS, MAX_FILES = 40, 5
    _counter = itertools.count(1)       # Reihenfolge über alle Seiten hinweg

    def __init__(self) -> None:
        self.undo: list[dict] = []
        self.redo: list[dict] = []

    @classmethod
    def stamp(cls) -> int:
        return next(cls._counter)

    @staticmethod
    def drop(entries: list[dict]) -> None:
        for entry in entries:
            if entry.get("file"):
                try: os.remove(entry["file"])
                except OSError: pass
        entries.clear()

    def record(self, **entry) -> None:
        """Stand vor einer Änderung merken. Danach gibt es nichts zu wiederholen."""
        self.drop(self.redo)
        self.undo.append({**entry, "seq": self.stamp()})
        while (len(self.undo) > self.MAX_STEPS
               or sum("file" in item for item in self.undo) > self.MAX_FILES):
            self.drop([self.undo.pop(0)])

    def forget_selection(self) -> None:
        """Beim Seitenwechsel verfällt die Auswahl, die Bearbeitung bleibt."""
        for stack in (self.undo, self.redo):
            stack[:] = [entry for entry in stack if entry["kind"] != "crop"]

    def clear(self) -> None:
        self.drop(self.undo)
        self.drop(self.redo)


def canvas_font(widget, size, *style):
    return (UI_FONT, -round(size * getattr(widget._root(), "ui_scale", 1.0)), *style)


class Tooltip:
    """Kurze Erklärung, wenn die Maus auf einem Bedienelement stehen bleibt."""

    def __init__(self, widget, text: str) -> None:
        self.widget, self.text = widget, text
        self.job = self.window = None
        widget.bind("<Enter>", self._enter, add="+")
        for event in ("<Leave>", "<ButtonPress>", "<Destroy>"):
            widget.bind(event, self._leave, add="+")

    def _enter(self, _e) -> None:
        self._leave()
        self.job = self.widget.after(600, self._show)

    def _leave(self, _e=None) -> None:
        if self.job is not None:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.window is not None:
            self.window.destroy()
            self.window = None

    def _show(self) -> None:
        self.job = None
        scale = getattr(self.widget._root(), "ui_scale", 1.0)
        self.window = win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        tk.Label(win, text=self.text, bg="#F2F2F7", fg="#1C1C1E", justify="left",
                 font=canvas_font(self.widget, 13), wraplength=round(320 * scale),
                 padx=round(8 * scale), pady=round(5 * scale)).pack()
        win.update_idletasks()
        x = min(self.widget.winfo_rootx(), win.winfo_screenwidth() - win.winfo_reqwidth() - 4)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        if y + win.winfo_reqheight() > win.winfo_screenheight():
            y = self.widget.winfo_rooty() - win.winfo_reqheight() - 4
        win.wm_geometry(f"+{max(0, x)}+{max(0, y)}")


class FlowBar(tk.Frame):
    """Leiste, die bei wenig Platz in die nächste Zeile umbricht."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self._items: list[tk.Widget] = []
        self.bind("<Configure>", lambda _e: self.arrange())

    def add(self, widget):
        self._items.append(widget)
        return widget

    def arrange(self) -> None:
        gap = round(3 * getattr(self._root(), "ui_scale", 1.0))
        width = max(self.winfo_width(), 1)
        x = y = gap
        row = 0
        for item in self._items:
            w, h = item.winfo_reqwidth(), item.winfo_reqheight()
            if x > gap and x + w + gap > width:
                x, y, row = gap, y + row + gap, 0
            item.place(x=x, y=y, width=w, height=h)
            x, row = x + w + gap, max(row, h)
        height = y + row + gap
        if int(self.cget("height")) != height:
            self.config(height=height)


def user_places() -> list[tuple[str, str]]:
    """Übliche Ordner und eingehängte Laufwerke als (Name, Pfad)."""
    home = Path.home()
    names = {"DESKTOP": "Schreibtisch", "DOCUMENTS": "Dokumente",
             "DOWNLOAD": "Downloads", "PICTURES": "Bilder"}
    places = [("Persönlicher Ordner", str(home))]
    try:
        text = (home / ".config/user-dirs.dirs").read_text(encoding="utf-8")
    except OSError:
        text = ""
    for key, label in names.items():
        match = re.search(rf'^XDG_{key}_DIR="(.+)"', text, re.MULTILINE)
        path = match[1].replace("$HOME", str(home)) if match else ""
        if path and os.path.isdir(path) and Path(path) != home:
            places.append((label, path))
    for base in (Path("/media") / home.name, Path("/run/media") / home.name):
        try:
            places += [(d.name, str(d)) for d in sorted(base.iterdir()) if os.path.ismount(d)]
        except OSError:
            pass
    return places


def readable_size(size: int) -> str:
    if size < 1024: return f"{size} B"
    if size < 1024 ** 2: return f"{size / 1024:.0f} KB"
    return f"{size / 1024 ** 2:.1f} MB".replace(".", ",")


class OpenDialog(tk.Toplevel):
    """Dateien öffnen, mit Menü, Orten und Spalten.

    state ist ein Dict der App. Größe, Sortierung, Spalten, Filter und Ordner
    stehen nach dem Schließen darin, auch nach «Abbrechen».
    """
    FILTERS = {"all": ("Bilder und PDF", (".pdf", *IMAGE_TYPES.replace("*", "").split())),
               "pdf": ("Nur PDF", (".pdf",)),
               "image": ("Nur Bilder", tuple(IMAGE_TYPES.replace("*", "").split())),
               "any": ("Alle Dateien", ())}
    SORTS = {"name": "Name", "date": "Geändert", "size": "Größe", "type": "Typ"}
    WIDTHS = {"name": 300, "date": 150, "size": 90, "type": 80}

    def __init__(self, parent, title, state, folder, multiple=True, images_only=False,
                 action="Öffnen", save_dir=""):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.configure(bg=PANEL)
        self.transient(parent)
        self.result: list[str] = []
        self._state, self._multiple, self._images_only = state, multiple, images_only
        self._scale = getattr(parent._root(), "ui_scale", 1.0)
        self._folder = ""
        self._entries: dict[str, tuple[str, bool]] = {}     # Zeile → (Pfad, ist Ordner)
        self._action = action
        self._places = user_places()
        if save_dir and os.path.isdir(save_dir) and save_dir not in [p for _n, p in self._places]:
            self._places.append(("Speicherordner", save_dir))

        self._sort = tk.StringVar(self, state.get("sort") if state.get("sort") in self.SORTS else "name")
        self._desc = tk.BooleanVar(self, bool(state.get("desc", False)))
        self._hidden = tk.BooleanVar(self, bool(state.get("hidden", False)))
        self._details = tk.BooleanVar(self, bool(state.get("details", True)))
        self._side = tk.BooleanVar(self, bool(state.get("places", True)))
        wanted = state.get("filter")
        self._filter = tk.StringVar(self, "image" if images_only
                                    else wanted if wanted in self.FILTERS else next(iter(self.FILTERS)))
        self._build()
        scale_dialog(self)
        self._build_menu()          # nach dem Skalieren, Menüs bringen ihre Schrift mit
        self._show_columns()
        self._show_places()
        self._place_window(parent)

        recent = [d for d in state.get("recent", []) if isinstance(d, str)]
        self.go(next((d for d in (folder, *recent) if d and os.path.isdir(d)), str(Path.home())))
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _e: self._cancel())
        self.bind("<Alt-Up>", lambda _e: self.up())
        self.bind("<F5>", lambda _e: self.refresh())
        # Im Textfeld löscht Strg+H ein Zeichen, dort nicht umschalten.
        self.bind("<Control-h>", lambda e: None if isinstance(e.widget, tk.Entry)
                  else self._toggle_hidden())
        self.deiconify()
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self._start_focus()

    def _start_focus(self) -> None:
        self._tree.focus_set()

    # ── Aufbau ────────────────────────────────────────────────────────────────
    def _place_window(self, parent) -> None:
        """Gemerkte Größe, mittig über dem Programm und nie größer als der Bildschirm."""
        try:
            w, h = (int(v) for v in self._state.get("size", (860, 560)))
        except (TypeError, ValueError):
            w, h = 860, 560
        w = min(round(max(560, w) * self._scale), self.winfo_screenwidth() - 40)
        h = min(round(max(360, h) * self._scale), self.winfo_screenheight() - 120)
        root = parent._root()
        x = root.winfo_rootx() + (root.winfo_width() - w) // 2
        y = root.winfo_rooty() + (root.winfo_height() - h) // 2
        x = max(0, min(x, self.winfo_screenwidth() - w))
        y = max(0, min(y, self.winfo_screenheight() - h - 60))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(round(560 * self._scale), round(360 * self._scale))

    def _build(self) -> None:
        px = lambda value: round(value * self._scale)
        style = ttk.Style(self)
        style.configure("Files.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        font=(UI_FONT, -px(14)), rowheight=px(26), borderwidth=0, indent=0)
        style.map("Files.Treeview", background=[("selected", BLUE)], foreground=[("selected", TEXT)])
        style.configure("Files.Treeview.Heading", background=ACCENT, foreground=TEXT,
                        font=(UI_FONT, -px(13), "bold"), relief="flat", padding=px(4))
        style.map("Files.Treeview.Heading", background=[("active", "#48484A")])
        self._icons = [self._icon(kind, px(18)) for kind in ("folder", "file")]
        knob = dict(bg=ACCENT, fg=TEXT, relief="flat", cursor="hand2", font=(UI_FONT, -14),
                    padx=10, pady=5)

        top = tk.Frame(self, bg=PANEL)
        top.pack(fill="x", padx=8, pady=8)
        up = tk.Button(top, text="↑ Höher", command=self.up, **knob)
        up.pack(side="left")
        self._build_extra(top, knob)
        Tooltip(up, "Zum übergeordneten Ordner. (Alt+Pfeil hoch)")
        self._path = tk.StringVar(self)
        path = tk.Entry(top, textvariable=self._path, bg=ACCENT, fg=TEXT, relief="flat",
                        insertbackground=BLUE, font=(UI_FONT, -14))
        path.pack(side="left", fill="x", expand=True, padx=8, ipady=5)
        path.bind("<Return>", lambda _e: self._enter_path())

        bottom = tk.Frame(self, bg=PANEL)
        bottom.pack(side="bottom", fill="x", padx=8, pady=8)
        tk.Label(bottom, text="Suchen", bg=PANEL, fg=SUB, font=(UI_FONT, -14)).pack(side="left")
        self._search = tk.StringVar(self)
        tk.Entry(bottom, textvariable=self._search, bg=ACCENT, fg=TEXT, relief="flat", width=18,
                 insertbackground=BLUE, font=(UI_FONT, -14)).pack(side="left", padx=8, ipady=5)
        self._search.trace_add("write", lambda *_: self.refresh())
        self._info = tk.Label(bottom, bg=PANEL, fg=SUB, font=(UI_FONT, -13), anchor="w")
        self._info.pack(side="left", fill="x", expand=True)
        tk.Button(bottom, text="Abbrechen", command=self._cancel, **knob).pack(side="right")
        self._ok = tk.Button(bottom, text=self._action, command=self._accept,
                             disabledforeground="#636366",
                             **{**knob, "bg": BLUE, "font": (UI_FONT, -14, "bold")})
        self._ok.pack(side="right", padx=8)

        self._body = tk.Frame(self, bg=PANEL)
        self._body.pack(fill="both", expand=True, padx=8)
        self._place_list = tk.Listbox(self._body, bg=PANEL, fg=TEXT, relief="flat", bd=0, width=20,
                                      selectbackground=ACCENT, selectforeground=TEXT,
                                      activestyle="none", font=(UI_FONT, -14), exportselection=False)
        for name, _path in self._places:
            self._place_list.insert("end", " " + name)
        self._place_list.bind("<<ListboxSelect>>", self._place_chosen)
        self._list_frame = tk.Frame(self._body, bg=CARD)
        self._list_frame.pack(side="left", fill="both", expand=True)
        self._tree = ttk.Treeview(self._list_frame, style="Files.Treeview",
                                  columns=("date", "size", "type"),
                                  selectmode="extended" if self._multiple else "browse")
        bar = ttk.Scrollbar(self._list_frame, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self._tree.pack(fill="both", expand=True)
        saved = self._state.get("columns")
        saved = saved if isinstance(saved, dict) else {}
        for key, width in self.WIDTHS.items():
            value = saved.get(key)
            width = value if isinstance(value, int) and 30 <= value <= 3000 else width
            self._tree.column(self._column(key), width=px(width), minwidth=px(50),
                              stretch=key == "name", anchor="e" if key == "size" else "w")
            self._tree.heading(self._column(key), anchor="w",
                               command=lambda k=key: self._sort_by(k))
        self._tree.bind("<Configure>", self._fit_columns)
        self._tree.tag_configure("dir", foreground=LBLUE)
        self._tree.bind("<<TreeviewSelect>>", lambda _e: self._selection_changed())
        self._tree.bind("<Double-1>", self._double)
        self._tree.bind("<Return>", lambda _e: self._activate())
        self._tree.bind("<BackSpace>", lambda _e: self.up())
        self._tree.bind("<Control-a>", self._select_all)

    def _build_extra(self, top, knob) -> None:
        """Platz für zusätzliche Felder abgeleiteter Dialoge."""

    @staticmethod
    def _column(key: str) -> str:
        return "#0" if key == "name" else key

    def _icon(self, kind: str, size: int):
        img = Image.new("RGBA", (72, 72), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        if kind == "folder":
            draw.rounded_rectangle((4, 12, 34, 30), 5, fill=TEAL)
            draw.rounded_rectangle((4, 20, 68, 62), 6, fill=TEAL)
        else:
            draw.rounded_rectangle((14, 4, 58, 68), 5, fill="#D1D1D6")
            for y in (20, 32, 44):
                draw.rectangle((23, y, 49, y + 4), fill="#8E8E93")
        return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS), master=self)

    def _build_menu(self) -> None:
        look = dict(tearoff=False, bg=CARD, fg=TEXT, activebackground=BLUE, activeforeground=TEXT,
                    selectcolor=TEXT, disabledforeground="#636366", bd=0, font=canvas_font(self, 14))
        bar = tk.Menu(self, **{**look, "bg": PANEL})
        file = tk.Menu(bar, **look)
        file.add_command(label=self._action, accelerator="Enter", command=self._accept)
        if self._multiple:
            file.add_command(label="Alle Dateien auswählen", accelerator="Strg+A",
                             command=self._select_all)
        self._extend_file_menu(file)
        file.add_separator()
        file.add_command(label="Abbrechen", accelerator="Esc", command=self._cancel)
        bar.add_cascade(label="Datei", menu=file)

        view = tk.Menu(bar, **look)
        view.add_checkbutton(label="Details (Datum, Größe, Typ)", variable=self._details,
                             command=self._show_columns)
        view.add_checkbutton(label="Orte links zeigen", variable=self._side,
                             command=self._show_places)
        view.add_checkbutton(label="Versteckte Dateien", accelerator="Strg+H",
                             variable=self._hidden, command=self.refresh)
        view.add_separator()
        for key, (label, _ext) in self.FILTERS.items():
            if not self._images_only or key == "image":
                view.add_radiobutton(label=label, value=key, variable=self._filter,
                                     command=self.refresh)
        view.add_separator()
        view.add_command(label="Aktualisieren", accelerator="F5", command=self.refresh)
        bar.add_cascade(label="Ansicht", menu=view)

        sort = tk.Menu(bar, **look)
        for key, label in self.SORTS.items():
            sort.add_radiobutton(label=label, value=key, variable=self._sort, command=self.refresh)
        sort.add_separator()
        sort.add_radiobutton(label="Aufsteigend", value=False, variable=self._desc,
                             command=self.refresh)
        sort.add_radiobutton(label="Absteigend", value=True, variable=self._desc,
                             command=self.refresh)
        bar.add_cascade(label="Sortieren", menu=sort)

        go = tk.Menu(bar, **look)
        go.add_command(label="Übergeordneter Ordner", accelerator="Alt+↑", command=self.up)
        go.add_separator()
        for name, path in self._places:
            go.add_command(label=name, command=lambda p=path: self.go(p))
        recent = [d for d in self._state.get("recent", []) if isinstance(d, str) and os.path.isdir(d)]
        if recent:
            go.add_separator()
            go.add_command(label="Zuletzt verwendet", state="disabled")
            for path in recent:
                go.add_command(label=path if len(path) < 70 else "…" + path[-68:],
                               command=lambda p=path: self.go(p))
        bar.add_cascade(label="Gehe zu", menu=go)
        self.config(menu=bar)
        self.menu = bar

    def _extend_file_menu(self, menu) -> None:
        """Zusätzliche Einträge abgeleiteter Dialoge."""

    # ── Ansicht ───────────────────────────────────────────────────────────────
    def _fit_columns(self, e) -> None:
        """Reicht die Breite nicht, gibt die Namensspalte nach."""
        shown = ("date", "size", "type") if self._details.get() else ()
        rest = e.width - sum(self._tree.column(c, "width") for c in shown)
        if self._tree.column("#0", "width") > rest:
            self._tree.column("#0", width=max(round(120 * self._scale), rest))

    def _show_columns(self) -> None:
        self._tree.configure(displaycolumns=("date", "size", "type") if self._details.get() else ())

    def _show_places(self) -> None:
        if self._side.get():
            self._place_list.pack(side="left", fill="y", padx=(0, 8), before=self._list_frame)
        else:
            self._place_list.pack_forget()

    def _toggle_hidden(self) -> None:
        self._hidden.set(not self._hidden.get())
        self.refresh()

    def _sort_by(self, key: str) -> None:
        """Klick auf die Spalte: sortieren, noch ein Klick dreht die Richtung."""
        self._desc.set(not self._desc.get() if self._sort.get() == key else False)
        self._sort.set(key)
        self.refresh()

    def go(self, folder: str) -> None:
        folder = os.path.abspath(os.path.expanduser(folder))
        try:
            os.scandir(folder).close()
        except OSError as e:
            self._info.config(text=f"Ordner nicht lesbar: {e.strerror}", fg=RED)
            return
        self._folder = folder
        self._path.set(folder)
        self._place_list.selection_clear(0, "end")
        for i, (_name, path) in enumerate(self._places):
            if path == folder:
                self._place_list.selection_set(i)
        if self._search.get():
            self._search.set("")        # zeichnet die Liste neu
        else:
            self.refresh()

    def up(self) -> None:
        came_from, parent = self._folder, os.path.dirname(self._folder)
        if parent == came_from: return
        self.go(parent)
        for row, (path, _is_dir) in self._entries.items():
            if path == came_from:
                self._tree.selection_set(row); self._tree.focus(row); self._tree.see(row)

    def refresh(self) -> None:
        """Ordner neu lesen. Ordner stehen immer vor Dateien."""
        if not self._folder: return
        chosen = {self._entries[row][0] for row in self._tree.selection() if row in self._entries}
        allowed, find = self.FILTERS[self._filter.get()][1], self._search.get().strip().casefold()
        rows = []
        try:
            with os.scandir(self._folder) as items:
                for item in items:
                    try:
                        is_dir, info = item.is_dir(), item.stat()
                    except OSError:
                        continue        # zum Beispiel ein toter Verweis
                    ext = os.path.splitext(item.name)[1].lower()
                    if ((item.name.startswith(".") and not self._hidden.get())
                            or (not is_dir and allowed and ext not in allowed)
                            or find not in item.name.casefold()):
                        continue
                    rows.append((item.name, item.path, is_dir, info.st_mtime, info.st_size, ext))
        except OSError as e:
            self._info.config(text=f"Ordner nicht lesbar: {e.strerror}", fg=RED)
            return
        natural = lambda r: [(0, int(p), "") if p.isdecimal() else (1, 0, p)
                             for p in re.split(r"(\d+)", r[0].casefold())]
        rows.sort(key=natural)
        value = {"name": natural, "date": lambda r: r[3], "size": lambda r: r[4],
                 "type": lambda r: r[5]}[self._sort.get()]
        rows.sort(key=value, reverse=self._desc.get())
        rows.sort(key=lambda r: not r[2])

        self._tree.delete(*self._tree.get_children())
        self._entries.clear()
        again = []
        for name, path, is_dir, changed, size, ext in rows:
            row = self._tree.insert(
                "", "end", text=" " + name, image=self._icons[0 if is_dir else 1],
                tags=("dir",) if is_dir else (),
                values=(datetime.fromtimestamp(changed).strftime("%d.%m.%Y %H:%M"),
                        "" if is_dir else readable_size(size),
                        "  " + ("Ordner" if is_dir else ext[1:].upper())))
            self._entries[row] = (path, is_dir)
            if path in chosen: again.append(row)
        if again: self._tree.selection_set(again)
        for key, label in self.SORTS.items():
            arrow = (" ▼" if self._desc.get() else " ▲") if key == self._sort.get() else ""
            self._tree.heading(self._column(key), text=label + arrow)
        self._selection_changed()

    # ── Auswahl ───────────────────────────────────────────────────────────────
    def _selected(self) -> list[tuple[str, bool]]:
        # In der Reihenfolge der Liste, so kommen die Seiten auch ins Dokument.
        chosen = set(self._tree.selection())
        return [entry for row, entry in self._entries.items() if row in chosen]

    def _selection_changed(self) -> None:
        chosen = self._selected()
        files = sum(not is_dir for _p, is_dir in self._entries.values())
        picked = sum(not is_dir for _p, is_dir in chosen)
        text = self.FILTERS[self._filter.get()][0] + ": "
        text += "1 Datei" if files == 1 else f"{files} Dateien"
        self._info.config(text=f"{text}, {picked} ausgewählt" if picked else text, fg=SUB)
        self._ok.config(state="normal" if chosen else "disabled")

    def _select_all(self, _e=None) -> str:
        if self._multiple:
            self._tree.selection_set([r for r, (_p, is_dir) in self._entries.items() if not is_dir])
        return "break"

    def _place_chosen(self, _e) -> None:
        sel = self._place_list.curselection()
        if sel: self.go(self._places[sel[0]][1])

    def _enter_path(self) -> None:
        path = os.path.abspath(os.path.expanduser(self._path.get().strip() or "~"))
        if os.path.isfile(path):
            self._finish([path])
        else:
            self.go(path)

    def _double(self, e) -> None:
        if self._tree.identify_row(e.y) and self._tree.identify_region(e.x, e.y) != "separator":
            self._activate()

    def _activate(self) -> None:
        """Doppelklick oder Enter in der Liste."""
        self._accept()

    def _accept(self) -> None:
        chosen = self._selected()
        files = [path for path, is_dir in chosen if not is_dir]
        if files:
            self._finish(files)
        elif chosen:
            self.go(chosen[0][0])

    def _cancel(self) -> None:
        self._finish([])

    def _finish(self, files: list[str]) -> None:
        self.result = files
        s, base = self._state, lambda value: round(value / self._scale)
        s.update(size=[base(self.winfo_width()), base(self.winfo_height())],
                 sort=self._sort.get(), desc=self._desc.get(), hidden=self._hidden.get(),
                 details=self._details.get(), places=self._side.get(),
                 columns={key: base(self._tree.column(self._column(key), "width"))
                          for key in self.WIDTHS},
                 folder=self._folder)
        if not self._images_only:
            s["filter"] = self._filter.get()
        if files:
            folder = os.path.dirname(files[0])
            s["folder"] = folder
            s["recent"] = [folder, *(d for d in s.get("recent", []) if d != folder)][:8]
        self.destroy()


def ask_open_files(parent, title, state, folder, **options) -> list[str]:
    """Dialog zeigen und warten. Leere Liste bei Abbruch."""
    dialog = OpenDialog(parent, title, state, folder, **options)
    dialog.wait_window()
    return dialog.result


# ─────────────────────────────────────────────────────────────────────────────
# Angaben im PDF
# ─────────────────────────────────────────────────────────────────────────────
INFO_KEYS = ("title", "subject", "author", "keywords", "producer", "creator")


@functools.lru_cache(maxsize=1)
def tesseract_version() -> str:
    try:
        r = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, timeout=10)
        return "Tesseract " + re.search(r"\d+(?:\.\d+)+", r.stdout + r.stderr)[0]
    except (OSError, subprocess.SubprocessError, TypeError):
        return "Tesseract"


def pdf_plain_text(path: str, pages: int = 10) -> str:
    """Text der ersten Seiten mit Spalten, leer wenn es keinen gibt."""
    try:
        r = subprocess.run(["pdftotext", "-layout", "-l", str(pages), path, "-"],
                           capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""


def paper_name(width_pt: float, height_pt: float) -> str:
    w, h = width_pt / 72 * 25.4, height_pt / 72 * 25.4
    for name, a, b in (("DIN A3", 297, 420), ("DIN A4", 210, 297), ("DIN A5", 148, 210),
                       ("DIN A6", 105, 148)):
        if abs(min(w, h) - a) <= 2 and abs(max(w, h) - b) <= 2:
            return name + (" quer" if w > h else "")
    return f"{w:.0f} x {h:.0f} mm"


def write_pdf_info(path: str, fields: dict[str, str], *, created: "date | None" = None,
                   trapped: str = "", lang: str = "", extra: "dict[str, str] | None" = None) -> None:
    """Angaben in Info-Verzeichnis und XMP schreiben, beide gleich.

    Leere Felder werden entfernt. Die Datei wird erst ersetzt, wenn die neue
    Fassung vollständig ist.
    """
    import pikepdf
    now = datetime.now().astimezone().replace(microsecond=0)
    zone = now.strftime("%z")
    xmp_keys = {"title": "dc:title", "subject": "dc:description", "author": "dc:creator",
                "keywords": "pdf:Keywords", "producer": "pdf:Producer", "creator": "xmp:CreatorTool"}
    part = f"{path}.{os.getpid()}.tmp"
    try:
        with pikepdf.open(path) as pdf:
            info = pdf.docinfo
            for key, value in fields.items():
                name = "/" + key.capitalize()
                if value: info[name] = value
                elif name in info: del info[name]
            # Alte Zusatzfelder weg: nach einer Korrektur wären sie falsch.
            for key in FACT_KEYS:
                if "/" + key in info: del info["/" + key]
            for key, value in (extra or {}).items():
                info["/" + key] = value
            info["/ModDate"] = now.strftime("D:%Y%m%d%H%M%S") + f"{zone[:3]}'{zone[3:]}'"
            if created: info["/CreationDate"] = created.strftime("D:%Y%m%d000000")
            if trapped in ("True", "False"):
                info["/Trapped"] = pikepdf.Name("/" + trapped)      # PDF-Name, kein Text
            if lang: pdf.Root.Lang = pikepdf.String(lang)
            with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as xmp:
                for key, value in fields.items():
                    if value: xmp[xmp_keys[key]] = [value] if key == "author" else value
                    elif xmp_keys[key] in xmp: del xmp[xmp_keys[key]]
                xmp["xmp:ModifyDate"] = xmp["xmp:MetadataDate"] = now.isoformat()
                # Uhrzeit Mitternacht, da nur das Datum bekannt ist
                if created: xmp["xmp:CreateDate"] = created.strftime("%Y-%m-%dT00:00:00")
            pdf.save(part, linearize=True)      # «optimiert»: Seite 1 erscheint sofort
        shutil.copymode(path, part)
        os.replace(part, path)
    finally:
        if os.path.exists(part): os.remove(part)


def read_pdf_info(path: str) -> dict[str, Any]:
    """Angaben und technische Daten. Schlüssel «locked» nennt, was Ändern verbietet."""
    import pikepdf
    with pikepdf.open(path) as pdf:
        info = pdf.docinfo
        fields = {k: str(info.get("/" + k.capitalize(), "")) for k in INFO_KEYS}
        created = re.match(r"D:(\d{4})(\d\d)(\d\d)", str(info.get("/CreationDate", "")))
        try:
            day = date(*map(int, created.groups())) if created else None
        except ValueError:
            day = None
        box = [float(v) for v in pdf.pages[0].mediabox] if pdf.pages else [0, 0, 0, 0]
        form = pdf.Root.get("/AcroForm")
        signed = form is not None and int(form.get("/SigFlags", 0)) & 1
        facts = [f"{len(pdf.pages)} Seite(n)", paper_name(box[2] - box[0], box[3] - box[1]),
                 readable_size(os.path.getsize(path)), f"PDF {pdf.pdf_version}"]
        locked = ("Das PDF ist verschlüsselt, die Angaben lassen sich nicht ändern." if pdf.is_encrypted
                  else "Das PDF ist signiert. Eine Änderung würde die Signatur zerstören." if signed
                  else "")
        return {"fields": fields, "day": day, "technical": facts, "locked": locked}


class PdfInfoDialog(tk.Toplevel):
    """Angaben eines fertigen PDFs ansehen, vorschlagen lassen und ändern."""
    LABELS = {"title": "Titel", "subject": "Betreff", "author": "Verfasser",
              "keywords": "Stichwörter", "creator": "Programm", "producer": "Erzeuger"}

    def __init__(self, parent, path: str, info: dict[str, Any]):
        super().__init__(parent)
        self.title("Angaben im PDF")
        self.configure(bg=PANEL)
        self.transient(parent)
        self._path, self._day = path, info["day"]
        head = tk.Frame(self, bg=PANEL); head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text=os.path.basename(path), bg=PANEL, fg=TEXT, anchor="w", justify="left",
                 wraplength=640, font=(UI_FONT, -16, "bold")).pack(fill="x")
        technical = info["technical"] + ([f"erstellt {self._day:%d.%m.%Y}"] if self._day else [])
        tk.Label(head, text="  ·  ".join(technical), bg=PANEL, fg=SUB, anchor="w",
                 font=(UI_FONT, -13)).pack(fill="x")
        grid = tk.Frame(self, bg=PANEL); grid.pack(fill="both", expand=True, padx=18)
        grid.columnconfigure(1, weight=1)
        self.fields: dict[str, tk.Text] = {}
        for row, (key, label) in enumerate(self.LABELS.items()):
            tk.Label(grid, text=label, bg=PANEL, fg=SUB, font=(UI_FONT, -14)
                     ).grid(row=row, column=0, sticky="nw", padx=(0, 12), pady=6)
            box = tk.Text(grid, height=3 if key in ("subject", "keywords") else 1, width=62,
                          wrap="word", bg=ACCENT, fg=TEXT, insertbackground=BLUE, relief="flat",
                          padx=6, pady=4, font=(UI_FONT, -14))
            box.insert("1.0", info["fields"][key])
            box.grid(row=row, column=1, sticky="ew", pady=4)
            box.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
            box.bind("<Return>", lambda _e: "break")        # Angaben sind einzeilig
            self.fields[key] = box
        self.note = tk.Label(self, text=info["locked"] or "„Vorschlagen“ liest Dateiname und Text. "
                             "Bitte Beträge und Nummern vergleichen.", bg=PANEL,
                             fg=YELLOW if info["locked"] else SUB, font=(UI_FONT, -13),
                             anchor="w", justify="left", wraplength=640)
        self.note.pack(fill="x", padx=18, pady=(6, 0))
        buttons = tk.Frame(self, bg=PANEL); buttons.pack(fill="x", padx=18, pady=14)
        look = dict(relief="flat", font=(UI_FONT, -14, "bold"), cursor="hand2", pady=6, padx=14)
        state = "disabled" if info["locked"] else "normal"
        tk.Button(buttons, text="Vorschlagen", bg=ACCENT, fg=LBLUE, state=state,
                  command=self.suggest, **look).pack(side="left")
        tk.Button(buttons, text="Abbrechen", bg=ACCENT, fg=TEXT, command=self.destroy, **look
                  ).pack(side="right")
        self.save_btn = tk.Button(buttons, text="In PDF speichern", bg=BLUE, fg=TEXT, state=state,
                                  command=self.save, **look)
        self.save_btn.pack(side="right", padx=8)
        self.bind("<Escape>", lambda _e: self.destroy())
        scale_dialog(self)

    def _set(self, key: str, value: str) -> None:
        self.fields[key].delete("1.0", "end")
        self.fields[key].insert("1.0", value)

    def suggest(self) -> None:
        """Füllt Titel, Betreff und Stichwörter. Gespeichert wird erst per Knopf."""
        found = describe_document(pdf_plain_text(self._path), Path(self._path).stem, self._day)
        for key in ("title", "subject", "keywords"):
            self._set(key, found[key])

    def save(self) -> None:
        fields = {k: " ".join(box.get("1.0", "end").split()) for k, box in self.fields.items()}
        try:
            stat = os.stat(self._path)
            write_pdf_info(self._path, fields)
            os.utime(self._path, ns=(stat.st_atime_ns, stat.st_mtime_ns))   # Belegdatum behalten
        except Exception as e:
            self.note.config(text=f"Nicht gespeichert: {e}", fg=RED)
            return
        self.destroy()


class SaveDialog(OpenDialog):
    """Speichern unter: wie der Öffnen-Dialog, dazu Dateiname, Format, neuer Ordner.

    formats ist eine Liste aus (Bezeichnung, Endungen). Das Ergebnis trägt immer
    eine dieser Endungen.
    """

    def __init__(self, parent, title, state, folder, name, formats, confirm=True):
        self._formats, self._confirm = formats, confirm
        self._endings = tuple(ext for _label, exts in formats for ext in exts)
        self.FILTERS = {"fmt": (", ".join(label for label, _e in formats), self._endings),
                        "any": ("Alle Dateien", ())}
        self._first_name = name
        self._filled = None             # Datei, deren Name zuletzt übernommen wurde
        super().__init__(parent, title, state, folder, multiple=False, action="Speichern")

    def _build_extra(self, top, knob) -> None:
        new = tk.Button(top, text="Neuer Ordner", command=self._new_folder, **knob)
        new.pack(side="right")
        row = tk.Frame(self, bg=PANEL)
        row.pack(fill="x", padx=8, pady=(0, 8))
        tk.Label(row, text="Dateiname", bg=PANEL, fg=TEXT, font=(UI_FONT, -14, "bold")
                 ).pack(side="left")
        first = [exts[0] for _label, exts in self._formats]
        wanted = self._state.get("format")
        self._format = tk.StringVar(self, wanted if wanted in first else first[0])
        if len(first) > 1:
            for label, exts in reversed(self._formats):
                tk.Radiobutton(row, text=label, value=exts[0], variable=self._format,
                               indicatoron=False, bg=ACCENT, fg=TEXT, selectcolor=BLUE, bd=0,
                               relief="flat", offrelief="flat", activebackground="#48484A",
                               activeforeground=TEXT, font=(UI_FONT, -14), cursor="hand2",
                               padx=10, pady=5, command=self._format_chosen
                               ).pack(side="right", padx=(3, 0))
        self._file_name = tk.StringVar(self, self._first_name + self._format.get())
        self._name_entry = tk.Entry(row, textvariable=self._file_name, bg=ACCENT, fg=TEXT, relief="flat",
                                    insertbackground=BLUE, font=(UI_FONT, -15))
        self._name_entry.pack(side="left", fill="x", expand=True, padx=8, ipady=5)
        self._name_entry.bind("<Return>", lambda _e: self._accept())
        self._file_name.trace_add("write", lambda *_: self._upd_ok())

    def _extend_file_menu(self, menu) -> None:
        menu.add_command(label="Neuer Ordner …", command=self._new_folder)

    def _start_focus(self) -> None:
        """Name ohne Endung markieren: lostippen ersetzt ihn."""
        self._name_entry.focus_set()
        self._name_entry.selection_range(0, len(self._split(self._file_name.get())[0]))
        self._name_entry.icursor("end")

    def _split(self, name: str) -> tuple[str, str]:
        """Name und Endung. «Miete 12.2026» hat keine, nur bekannte zählen."""
        stem, ext = os.path.splitext(name)
        return (stem, ext) if ext.lower() in self._endings else (name, "")

    def _format_chosen(self) -> None:
        self._file_name.set(self._split(self._file_name.get().strip())[0] + self._format.get())

    def _upd_ok(self) -> None:
        self._ok.config(state="normal" if self._file_name.get().strip() else "disabled")

    def _selection_changed(self) -> None:
        super()._selection_changed()
        path, is_dir = next(iter(self._selected()), ("", True))
        # Nur bei neuer Auswahl, sonst ginge ein getippter Name verloren.
        if path != self._filled and not is_dir:
            self._file_name.set(os.path.basename(path))
        self._filled = path
        self._upd_ok()

    def _complain(self, text: str) -> None:
        self._info.config(text=text, fg=RED)

    def _new_folder(self) -> None:
        name = simpledialog.askstring("Neuer Ordner", "Name des Ordners:", parent=self)
        self.grab_set()                 # die Abfrage hat die Sperre übernommen
        name = safe_filename(name or "")
        if not name: return
        path = os.path.join(self._folder, name)
        try:
            os.mkdir(path)
        except OSError as e:
            self._complain(f"Ordner nicht angelegt: {e.strerror}")
            return
        self.go(path)

    def _enter_path(self) -> None:
        self.go(self._path.get().strip() or "~")

    def _activate(self) -> None:
        path, is_dir = next(iter(self._selected()), ("", False))
        if is_dir: self.go(path)
        elif path: self._accept()

    def _accept(self) -> None:
        name = self._file_name.get().strip()
        if not name: return
        path = os.path.abspath(os.path.join(self._folder, os.path.expanduser(name)))
        if os.path.isdir(path):         # Ordner eingetippt: dorthin wechseln
            self.go(path)
            return
        if not self._split(path)[1]:
            path += self._format.get()
        folder = os.path.dirname(path)
        if not os.path.isdir(folder):
            self._complain("Diesen Ordner gibt es nicht")
        elif os.path.isdir(path):
            self._complain("So heißt schon ein Ordner")
        elif not os.access(folder, os.W_OK):
            self._complain("In diesem Ordner darf nicht gespeichert werden")
        elif self._confirm and os.path.exists(path) and not messagebox.askyesno(
                "Datei ersetzen", f"{os.path.basename(path)} gibt es schon.\nErsetzen?",
                icon="warning", default="no", parent=self):
            self._name_entry.focus_set()
        else:
            ending = self._split(path)[1].lower()
            self._state["format"] = next(exts[0] for _l, exts in self._formats if ending in exts)
            self._finish([path])


def ask_save_file(parent, title, state, folder, name, formats, confirm=True) -> str:
    """Dialog zeigen und warten. Leerer Text bei Abbruch."""
    dialog = SaveDialog(parent, title, state, folder, name, formats, confirm)
    dialog.wait_window()
    return dialog.result[0] if dialog.result else ""


# ─────────────────────────────────────────────────────────────────────────────
# Datum-Picker
# ─────────────────────────────────────────────────────────────────────────────
class DatePicker(tk.Toplevel):
    def __init__(self, parent, initial=None):
        super().__init__(parent)
        self.result = None
        self._cur   = initial or date.today()
        self.title("Datum wählen")
        self.resizable(False, False)
        self.configure(bg=PANEL)
        self.transient(parent)
        self._build()
        scale_dialog(self)
        self.bind("<Escape>", lambda _e: self.destroy())
        try:
            # grab_set() schlägt fehl, solange das Fenster nicht sichtbar ist
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.wait_window()

    def _build(self):
        nav = tk.Frame(self, bg=PANEL)
        nav.pack(fill="x", padx=10, pady=(12, 4))
        tk.Button(nav, text="◀", command=self._prev, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, -16), cursor="hand2").pack(side="left")
        self._lbl = tk.Label(nav, text="", bg=PANEL, fg=TEXT,
                             font=(UI_FONT, -16, "bold"), width=18, anchor="center")
        self._lbl.pack(side="left", expand=True)
        tk.Button(nav, text="▶", command=self._next, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, -16), cursor="hand2").pack(side="right")
        self._grid_f = tk.Frame(self, bg=PANEL)
        self._grid_f.pack(padx=10, pady=(0, 6))
        yf = tk.Frame(self, bg=PANEL); yf.pack(pady=(0, 10))
        tk.Label(yf, text="Jahr:", bg=PANEL, fg=SUB, font=(UI_FONT, -14)).pack(side="left", padx=4)
        self._yv = tk.StringVar(value=str(self._cur.year))
        tk.Entry(yf, textvariable=self._yv, width=6, bg=ACCENT, fg=TEXT,
                 insertbackground=BLUE, font=(UI_FONT, -15), relief="flat").pack(side="left")
        yf.winfo_children()[-1].bind("<Return>", lambda _e: self._jump())
        tk.Button(yf, text="→", command=self._jump, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, -15), cursor="hand2").pack(side="left", padx=4)
        self._render()

    def _render(self):
        for w in self._grid_f.winfo_children(): w.destroy()
        self._lbl.config(text=f"{MONTHS[self._cur.month - 1]} {self._cur.year}")
        self._yv.set(str(self._cur.year))
        for c, d in enumerate(["Mo","Di","Mi","Do","Fr","Sa","So"]):
            tk.Label(self._grid_f, text=d, bg=PANEL,
                     fg=BLUE if c < 5 else RED,
                     font=(UI_FONT, -14, "bold"), width=3).grid(row=0, column=c)
        today = date.today()
        for r, week in enumerate(calendar.monthcalendar(self._cur.year, self._cur.month)):
            for c, day in enumerate(week):
                if day == 0:
                    tk.Label(self._grid_f, text="", bg=PANEL, width=3).grid(row=r+1, column=c)
                    continue
                sel = day == self._cur.day
                tod = (day == today.day and self._cur.month == today.month
                       and self._cur.year == today.year)
                tk.Button(self._grid_f, text=str(day),
                          bg=BLUE if sel else (ACCENT if tod else PANEL),
                          fg=BG   if sel else (LBLUE  if tod else TEXT),
                          relief="flat", font=(UI_FONT, -15), width=3, cursor="hand2",
                          command=lambda d=day: self._pick(d)
                          ).grid(row=r+1, column=c, padx=1, pady=1)

        scale_dialog(self)

    def _prev(self):
        m, y = self._cur.month - 1, self._cur.year
        if m == 0: m, y = 12, y - 1
        self._cur = self._cur.replace(year=y, month=m,
                      day=min(self._cur.day, calendar.monthrange(y, m)[1]))
        self._render()

    def _next(self):
        m, y = self._cur.month + 1, self._cur.year
        if m == 13: m, y = 1, y + 1
        self._cur = self._cur.replace(year=y, month=m,
                      day=min(self._cur.day, calendar.monthrange(y, m)[1]))
        self._render()

    def _jump(self):
        try:
            y = int(self._yv.get())
            if not 1900 <= y <= 2200:
                raise ValueError
            self._cur = self._cur.replace(year=y,
                          day=min(self._cur.day, calendar.monthrange(y, self._cur.month)[1]))
            self._render()
        except ValueError:
            self._yv.set(str(self._cur.year))

    def _pick(self, day):
        self.result = self._cur.replace(day=day)
        self.destroy()


# ─────────────────────────────────────────────────────────────────────────────
# Hilfsfunktion: Gerät tatsächlich anpingen
# ─────────────────────────────────────────────────────────────────────────────
def parse_sources(options: str) -> dict[str, str]:
    """Papierquellen aus «scanimage -A»: eigener Name → Name beim Gerät.

    Leer, wenn das Gerät keine Quellen nennt. Dann bleibt alles wählbar.
    """
    match = re.search(r"^\s*--source\s+(.+?)\s*(?:\[|$)", options, re.MULTILINE)
    found = {}
    for name in match[1].split("|") if match else []:
        low = name.lower()
        if "duplex" in low:
            found.setdefault("ADF Duplex", name)
        elif "adf" in low or "feeder" in low:
            found.setdefault("ADF", name)
        else:
            found.setdefault("Flatbed", name)
    return found


def probe_device(dev: str, timeout: int = 10) -> tuple[bool, str]:
    """
    Prüft ob ein SANE-Gerät wirklich erreichbar und ansprechbar ist.

    Strategie: `scanimage --device=DEV -A` fragt die Geräte-Optionen ab -
    das erfordert eine echte Verbindung, löst aber keinen Scan aus.
    Gibt (True, info_str) zurück wenn das Gerät antwortet, sonst (False, err).
    """
    try:
        r = subprocess.run(
            ["scanimage", f"--device={dev}", "-A"],
            capture_output=True, text=True, timeout=timeout)
        # Exitcode 0 oder sinnvoller Output → erreichbar
        out = (r.stdout + r.stderr).strip()
        if r.returncode == 0:
            return True, "Gerät antwortet"
        # Auch teilweiser Output mit Optionsliste → erreichbar
        if any(kw in out for kw in ("--resolution", "--mode", "--source")):
            return True, "Gerät antwortet"
        return False, out[:120] or "Keine Antwort"
    except subprocess.TimeoutExpired:
        return False, f"Timeout ({timeout} s)"
    except Exception as ex:
        return False, str(ex)[:80]


# ─────────────────────────────────────────────────────────────────────────────
# Scanner-Suche ,  zweiphasig: Aufzählung + Erreichbarkeits-Probe
# ─────────────────────────────────────────────────────────────────────────────
class ScannerSearchDialog(tk.Toplevel):
    """
    Phase 1  scanimage -L        → alle SANE-Geräte aufzählen
    Phase 2  probe_device(dev)   → je Gerät prüfen ob wirklich erreichbar
             (parallel, Live-Update der Listbox)

    Nach Abschluss: für jedes neu-funktionierende Gerät, das noch nicht in
    known_devices ist, erscheint ein Rückfrage-Dialog.

    Callbacks
    ---------
    on_select(dev, desc)    Gerät als aktives Gerät setzen
    on_add_known(dev, desc) Gerät dauerhaft in die Geräteliste aufnehmen
    known_devices           list[dict]  bereits bekannte Geräte
    """

    # Status-Symbole und -Farben
    _SYM = {
        "active":   ("●", TEAL),
        "known":    ("★", YELLOW),
        "pending":  ("⏳", SUB),
        "ok":       ("✓", GREEN),
        "fail":     ("✗", RED),
    }

    def __init__(self, parent, current_device, on_select,
                 known_devices=None, on_add_known=None):
        super().__init__(parent)
        self.title("Scanner suchen & prüfen")
        self.geometry("720x500")
        self.minsize(560, 380)
        self.configure(bg=PANEL)
        self.resizable(True, True)
        self.transient(parent)

        self._on_select    = on_select
        self._on_add_known = on_add_known
        self._current      = current_device
        self._known_devs   = {d["device"]: d.get("desc", "")
                              for d in (known_devices or [])}
        # Interne Geräteliste: [{dev, desc, status, info}]
        # status: "active" | "known" | "pending" | "ok" | "fail"
        self._devices: list[dict] = []
        self._probe_done = 0    # Zähler für abgeschlossene Probes
        self._probe_total = 0
        self._search_id = 0     # Ergebnisse einer überholten Suche werden verworfen

        self._build()
        scale_dialog(self, (720, 500), (560, 380))
        self.bind("<Escape>", lambda _e: self.destroy())
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self._start_search()

    def _post(self, search_id, fn) -> None:
        """Ergebnis aus einem Thread in den Hauptthread geben, falls noch gefragt."""
        def run():
            if search_id == self._search_id and self.winfo_exists():
                fn()
        post_ui(run)

    # ── UI aufbauen ───────────────────────────────────────────────────────────
    def _build(self):
        # Header
        hdr = tk.Frame(self, bg=ACCENT, height=48)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        tk.Label(hdr, text="SCANNER SUCHEN & PRÜFEN",
                 bg=ACCENT, fg=BLUE, font=(UI_FONT, -18, "bold")
                 ).pack(side="left", padx=16, pady=10)
        tk.Label(hdr, text="Die Suche läuft automatisch",
                 bg=ACCENT, fg=SUB, font=(UI_FONT, -12)
                 ).pack(side="right", padx=16)

        # Legende
        leg = tk.Frame(self, bg=PANEL); leg.pack(fill="x", padx=14, pady=(6, 2))
        for sym, col, txt in [
            ("●", TEAL,   "Aktiv"),
            ("★", YELLOW, "Bekannt"),
            ("✓", GREEN,  "Erreichbar"),
            ("✗", RED,    "Nicht erreichbar"),
            ("⏳", SUB,   "Wird geprüft …"),
        ]:
            tk.Label(leg, text=f"  {sym} {txt}", bg=PANEL, fg=col,
                     font=(UI_FONT, -12)).pack(side="left")

        # Fortschrittsbalken Phase 2
        self._probe_bar = ttk.Progressbar(
            self, mode="determinate", style="P.Horizontal.TProgressbar")
        self._probe_bar.pack(fill="x", padx=14, pady=(4, 0))

        # Listbox
        lf = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        lf.pack(fill="both", expand=True, padx=14, pady=(6, 4))
        sb = ttk.Scrollbar(lf, orient="vertical")
        sb.pack(side="right", fill="y")
        self._lst = tk.Listbox(
            lf, bg=CARD, fg=TEXT,
            selectbackground=BLUE, selectforeground=BG,
            font=(UI_FONT, -14), relief="flat", bd=0,
            yscrollcommand=sb.set, activestyle="none",
            height=9, exportselection=False)
        sb.config(command=self._lst.yview)
        self._lst.pack(fill="both", expand=True, padx=4, pady=4)
        self._lst.bind("<Double-Button-1>", lambda _e: self._select_and_use())

        # Statuszeile
        self._status = tk.Label(
            self, text="Starte Suche …",
            bg=PANEL, fg=YELLOW, font=(UI_FONT, -14))
        self._status.pack(pady=(0, 4))

        # Buttons
        bf = tk.Frame(self, bg=PANEL); bf.pack(pady=(2, 12))
        bk = dict(relief="flat", font=(UI_FONT, -14, "bold"),
                  cursor="hand2", pady=6, padx=16)

        tk.Button(bf, text="🔍  Erneut suchen",
                  command=self._start_search,
                  bg=ACCENT, fg=BLUE, **bk).pack(side="left", padx=4)

        if self._on_add_known:
            tk.Button(bf, text="★  In Liste aufnehmen",
                      command=self._manually_add,
                      bg=ACCENT, fg=YELLOW, **bk).pack(side="left", padx=4)

        tk.Button(bf, text="✓  Auswählen & verwenden",
                  command=self._select_and_use,
                  bg=BLUE, fg=BG, **bk).pack(side="left", padx=4)

        tk.Button(bf, text="Schließen", command=self.destroy,
                  bg=ACCENT, fg=SUB, relief="flat",
                  font=(UI_FONT, -14), cursor="hand2",
                  pady=6, padx=16).pack(side="left", padx=4)

    # ── Phase 1: Aufzählung ───────────────────────────────────────────────────
    def _start_search(self):
        """Setzt alles zurück und startet Phase 1 in einem Thread."""
        self._search_id += 1
        self._devices = []
        self._probe_done = 0
        self._probe_total = 0
        self._lst.delete(0, "end")
        self._probe_bar["value"] = 0
        self._lst.insert("end", "  ⏳  Suche läuft  (scanimage -L) …")
        self._lst.itemconfig("end", fg=SUB)
        self._status.config(text="Phase 1: Geräte aufzählen …", fg=YELLOW)
        threading.Thread(target=self._t_enumerate, args=(self._search_id,),
                         daemon=True).start()

    def _search_failed(self, text: str) -> None:
        self._lst.delete(0, "end")
        self._status.config(text=text, fg=RED)

    def _t_enumerate(self, search_id):
        """Thread: scanimage -L ausführen, Ergebnisse parsen."""
        found = []
        try:
            r = subprocess.run(
                ["scanimage", "-L"],
                capture_output=True, text=True, timeout=30)
            for line in (r.stdout + r.stderr).splitlines():
                line = line.strip()
                if not line.startswith("device"): continue
                s = line.find("`"); e = line.find("'", s + 1)
                if s >= 0 and e > s:
                    dev  = line[s + 1:e]
                    raw  = line[e + 1:].strip()
                    desc = raw[3:].strip() if raw.startswith("is ") else raw
                    if dev not in [d for d, _ in found]:
                        found.append((dev, desc))
        except subprocess.TimeoutExpired:
            self._post(search_id, lambda: self._search_failed("Timeout bei scanimage -L"))
            return
        except FileNotFoundError:
            self._post(search_id, lambda: self._search_failed(
                "scanimage nicht gefunden, SANE installiert?"))
            return
        except OSError as ex:
            self._post(search_id, lambda ex=ex: self._search_failed(f"Fehler: {ex}"))
            return

        self._post(search_id, lambda: self._on_enumerated(found))

    def _on_enumerated(self, found: list[tuple[str, str]]):
        """Hauptthread: Listbox nach Phase 1 aufbauen, Phase 2 starten."""
        self._lst.delete(0, "end")

        if not found:
            self._lst.insert("end", "  Kein Scanner gefunden")
            self._lst.itemconfig("end", fg=RED)
            self._status.config(text="Kein Gerät erkannt", fg=RED)
            return

        # Interne Liste aufbauen
        for dev, desc in found:
            if dev == self._current:
                st = "active"
            elif dev in self._known_devs:
                st = "known"
            else:
                st = "pending"
            self._devices.append({"dev": dev, "desc": desc,
                                   "status": st, "info": "", "reachable": None})

        self._probe_total = len(found)
        self._probe_bar["maximum"] = self._probe_total
        self._probe_bar["value"]   = 0

        self._redraw_list()
        self._status.config(
            text=f"Phase 1 abgeschlossen: {len(found)} Gerät(e) gefunden  "
                 f"→  Phase 2: Erreichbarkeit prüfen …",
            fg=YELLOW)

        # Phase 2: jedes Gerät in eigenem Thread prüfen
        for entry in self._devices:
            dev = entry["dev"]
            threading.Thread(
                target=self._t_probe,
                args=(dev, self._search_id),
                daemon=True).start()

    # ── Phase 2: Erreichbarkeits-Probe ────────────────────────────────────────
    def _t_probe(self, dev: str, search_id: int):
        """Thread: ein Gerät anpingen, Ergebnis zurück an Hauptthread."""
        ok, info = probe_device(dev, timeout=15)
        self._post(search_id, lambda: self._on_probe_result(dev, ok, info))

    def _on_probe_result(self, dev: str, ok: bool, info: str):
        """Hauptthread: Probe-Ergebnis einarbeiten, Listbox aktualisieren."""
        for entry in self._devices:
            if entry["dev"] != dev: continue
            entry["info"] = info
            entry["reachable"] = ok
            # Status überschreiben, außer aktiv/bekannt bleibt der eigene Status
            if entry["status"] not in ("active", "known"):
                entry["status"] = "ok" if ok else "fail"
            elif ok:
                # Aktives oder bekanntes Gerät: bestätigt erreichbar
                entry["info"] = "✓ " + info
            else:
                entry["info"] = "✗ " + info
            break

        self._probe_done += 1
        self._probe_bar["value"] = self._probe_done
        self._redraw_list()

        # Alle Probes fertig?
        if self._probe_done >= self._probe_total:
            ok_count   = sum(1 for e in self._devices if e["reachable"])
            fail_count = len(self._devices) - ok_count
            self._status.config(
                text=f"Fertig: {ok_count} erreichbar  ·  {fail_count} nicht erreichbar",
                fg=GREEN if ok_count > 0 else RED)
            # Automatische Nachfrage für neue funktionierende Geräte
            self.after(200, self._ask_add_new_devices)

    def _ask_add_new_devices(self):
        """
        Zeigt für jedes neu-funktionierende Gerät (status=='ok', nicht in
        known_devices) einen Rückfrage-Dialog an.
        """
        if not self._on_add_known or not self.winfo_exists():
            return
        new_ok = [e for e in self._devices
                  if e["status"] == "ok"
                  and e["dev"] not in self._known_devs]
        for entry in new_ok:
            self._ask_one(entry)

    def _ask_one(self, entry: dict):
        """Nicht-blockierender Rückfrage-Dialog für ein einzelnes Gerät."""
        dev  = entry["dev"]
        desc = entry["desc"]

        dlg = tk.Toplevel(self)
        dlg.title("Gerät hinzufügen?")
        dlg.configure(bg=PANEL)
        dlg.resizable(False, False)
        dlg.transient(self)

        # Icon + Headline
        hf = tk.Frame(dlg, bg=PANEL); hf.pack(fill="x", padx=20, pady=(18, 6))
        tk.Label(hf, text="✓", bg=PANEL, fg=GREEN,
                 font=(UI_FONT, -33, "bold")).pack(side="left", padx=(0, 14))
        tf = tk.Frame(hf, bg=PANEL); tf.pack(side="left", fill="x")
        tk.Label(tf, text="Funktionsfähiger Scanner gefunden",
                 bg=PANEL, fg=GREEN,
                 font=(UI_FONT, -15, "bold")).pack(anchor="w")
        tk.Label(tf, text="Das Gerät ist erreichbar und hat geantwortet.",
                 bg=PANEL, fg=TEXT,
                 font=(UI_FONT, -12)).pack(anchor="w")

        # Geräteinfo-Box
        gf = tk.Frame(dlg, bg=ACCENT,
                      highlightbackground=TEAL, highlightthickness=1)
        gf.pack(fill="x", padx=20, pady=(4, 12))
        tk.Label(gf, text=dev,
                 bg=ACCENT, fg=TEAL,
                 font=(UI_FONT, -14, "bold"),
                 anchor="w", padx=10, pady=6).pack(fill="x")
        if desc:
            tk.Label(gf, text=f"  {desc}",
                     bg=ACCENT, fg=SUB,
                     font=(UI_FONT, -12),
                     anchor="w", padx=10, pady=(0, 6)).pack(fill="x")

        tk.Label(dlg,
                 text="Soll dieses Gerät in die Liste der verwendeten\n"
                      "Scanner aufgenommen werden?",
                 bg=PANEL, fg=TEXT,
                 font=(UI_FONT, -14),
                 justify="center").pack(pady=(0, 14))

        bf = tk.Frame(dlg, bg=PANEL); bf.pack(pady=(0, 18))
        bk = dict(relief="flat", font=(UI_FONT, -14, "bold"),
                  cursor="hand2", pady=7, padx=20)

        def yes():
            self._on_add_known(dev, desc)
            self._known_devs[dev] = desc   # lokal merken → Symbol updaten
            entry["status"] = "known"
            self._redraw_list()
            dlg.destroy()

        def no():
            dlg.destroy()

        tk.Button(bf, text="  Ja, aufnehmen  ", command=yes,
                  bg=GREEN, fg=BG, **bk).pack(side="left", padx=8)
        tk.Button(bf, text="  Nein, überspringen  ", command=no,
                  bg=ACCENT, fg=SUB, **bk).pack(side="left", padx=8)

        # Fenster mittig über dem Dialog positionieren
        scale_dialog(dlg)
        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width()  - dlg.winfo_width())  // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{px}+{py}")
        try:
            dlg.wait_visibility()
            dlg.grab_set()
        except tk.TclError:
            pass
        dlg.wait_window()
        if self.winfo_exists():
            self.grab_set()     # der Suchdialog bleibt danach modal

    # ── Listbox neu zeichnen ──────────────────────────────────────────────────
    def _redraw_list(self):
        """Listbox vollständig neu aufbauen (wird nach jedem Probe-Update gerufen)."""
        sel = self._lst.curselection()
        sel_idx = sel[0] // 2 if sel else None   # None = keine erzwungene Selektion

        self._lst.delete(0, "end")
        for i, entry in enumerate(self._devices):
            st   = entry["status"]
            sym, col = self._SYM.get(st, ("?", SUB))
            dev  = entry["dev"]
            desc = entry["desc"]
            info = entry["info"]

            # Zeile 1: Symbol + Device-String
            line1 = f"  {sym}  {dev}"
            self._lst.insert("end", line1)
            self._lst.itemconfig("end", fg=col)

            # Zeile 2: Beschreibung + Probe-Info
            line2_parts = []
            if desc:
                line2_parts.append(desc[:55])
            if info:
                line2_parts.append(f"[{info[:40]}]")
            line2 = "      ↳  " + "  ·  ".join(line2_parts) if line2_parts else ""
            if st == "pending":
                line2 = "      ↳  prüfe Erreichbarkeit …"
            self._lst.insert("end", line2)
            self._lst.itemconfig("end", fg=SUB)

        # Selektion wiederherstellen, nur wenn vorher eine aktiv war
        if sel_idx is not None:
            target = min(sel_idx * 2, max(0, len(self._devices) * 2 - 2))
            if self._lst.size() > 0:
                self._lst.selection_set(target)
                self._lst.see(target)

    # ── Auswahl-Aktionen ──────────────────────────────────────────────────────
    def _selected_idx(self) -> int | None:
        sel = self._lst.curselection()
        if not sel: return None
        idx = sel[0] // 2
        return idx if idx < len(self._devices) else None

    def _manually_add(self):
        """Manuell: gewähltes Gerät in die Geräteliste aufnehmen."""
        idx = self._selected_idx()
        if idx is None: return
        entry = self._devices[idx]
        dev, desc = entry["dev"], entry["desc"]
        if self._on_add_known:
            self._on_add_known(dev, desc)
        self._known_devs[dev] = desc
        if entry["status"] != "active":
            entry["status"] = "known"
        self._redraw_list()
        self._status.config(text=f"★  {dev}  in Geräteliste aufgenommen", fg=YELLOW)

    def _select_and_use(self):
        """Gewähltes Gerät aktivieren (+ automatisch in Liste aufnehmen)."""
        idx = self._selected_idx()
        if idx is None: return
        entry = self._devices[idx]
        dev, desc = entry["dev"], entry["desc"]
        # Gerät automatisch in die bekannte Liste aufnehmen
        if self._on_add_known and dev not in self._known_devs:
            self._on_add_known(dev, desc)
        self._on_select(dev, desc)
        self.destroy()


# ─────────────────────────────────────────────────────────────────────────────
# CropCanvas ,  Vorschau mit Auswahlrechteck, Zoom und Annotationen
#
# _crop = (rx0, ry0, rx1, ry1) als Verhältnisse zum angezeigten Bild [0..1].
# Niemals Pixel zwischengespeichert → korrekt bei jedem Zoom / HiDPI.
# _bed  = (l, t, w, h) in mm: Fläche des Scannerglases, die das Bild zeigt.
#         Nur die Vorschau kennt diese Fläche. Bei Seiten ist _bed None.
# ─────────────────────────────────────────────────────────────────────────────
class CropCanvas(tk.Canvas):
    HANDLE = 7
    _CURSORS = {
        "l": "sb_h_double_arrow", "r": "sb_h_double_arrow",
        "t": "sb_v_double_arrow", "b": "sb_v_double_arrow",
        "lt": "top_left_corner", "rt": "top_right_corner",
        "lb": "bottom_left_corner", "rb": "bottom_right_corner",
        "move": "fleur",
    }

    def __init__(self, master, on_change=None, on_edit=None, on_select=None, **kw):
        super().__init__(master, **kw)
        self._on_change = on_change   # Auswahl geändert, ohne Argumente
        self._on_edit   = on_edit     # Annotations geändert, ohne Argumente
        self._on_select = on_select   # anderes Objekt ausgewählt, ohne Argumente

        self._orig = None   # PIL-Originalbild
        self._disp = None   # PIL nach Rotation
        self._view = None   # darstellbare Fassung von _disp (L oder RGB)
        self._tk   = None   # PhotoImage (GC-Schutz)
        self._tk_key = None # Ausschnitt, für den _tk berechnet wurde
        self._rot  = 0
        self._bed  = None
        self._dpi  = None

        self._ix = self._iy = 0
        self._iw = self._ih = 1
        self._zoom = 1.0
        self._pan = [0, 0]          # Verschiebung gegenüber der Mitte in Pixeln
        self._pan_start = None

        self._crop = None   # (rx0, ry0, rx1, ry1) normalisiert | None
        self._drag = None   # laufende Auswahl: {"mode", "start", "crop"}
        # Undo und Redo. Bei Seiten hält die App den Verlauf und reicht ihn herein.
        self.history = PageHistory()

        # ── Annotations ───────────────────────────────────────────────────────
        # Aktives Tool: None | "redact" | "erase" | "highlight" | "text" | "object"
        self._tool: str | None = None
        # Aktuelle Annotations-Liste (Referenz auf App._annotations[pfad])
        self._anns: list[dict] = []
        # Drag-Startpunkt für Annotation-Rechtecke
        self._ann_drag: tuple[float, float] | None = None
        # Aktive Highlight-Farbe
        self._hl_color: str = "#FFD60A"
        # Vorschau-Annotation während Drag
        self._ann_preview: dict | None = None

        # ── Inline-Texteingabe (kein Modal-Dialog, kein wait_window) ──────────
        # Der Benutzer klickt im Text-Modus auf das Bild → mehrzeiliges Textfeld
        # erscheint direkt an der Klickposition. Enter = bestätigen,
        # Umschalt+Enter = neue Zeile, Escape = abbrechen.
        self._text_entry:    tk.Text | None = None    # das Textfeld
        self._text_entry_id: int | None      = None   # canvas.create_window()-ID
        self._text_rx: float = 0.0    # normalisierte Anker-X
        self._text_ry: float = 0.0    # normalisierte Anker-Y
        self._text_size:  int = 16    # Schriftgröße in pt (von App setzbar)
        self._text_color: str = "#000000"   # Farbe (von App setzbar), Standard: Schwarz
        self._text_edit: dict | None = None # vorhandener Text, der bearbeitet wird

        # ── Text-Drag (verschieben bestehender Text-Annotations) ──────────────
        self._text_drag_ann:    dict | None           = None
        self._text_drag_offset: tuple[float, float] | None = None
        self._text_drag_pushed = False

        # ── Objekte (Bilder, Flächen, Texte) auswählen, verschieben, ändern ───
        self._img_sel:  dict | None = None   # ausgewähltes Objekt
        self._img_drag: dict | None = None   # {"mode", "start", "rect", "pushed"}
        self._img_tk:   dict = {}            # PhotoImages der letzten Anzeige

        self.bind("<ButtonPress-1>",   self._press)
        self.bind("<B1-Motion>",       self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Double-Button-1>", self._double)
        self.bind("<Motion>",          self._hover)
        self.bind("<Configure>",       lambda _e: self._render())
        self.bind("<Button-4>",        lambda e: self._zoom_step(1.15, e.x, e.y))
        self.bind("<Button-5>",        lambda e: self._zoom_step(1/1.15, e.x, e.y))
        # Mittlere oder rechte Maustaste verschiebt das vergrößerte Bild.
        for button in (2, 3):
            self.bind(f"<ButtonPress-{button}>", self._pan_press)
            self.bind(f"<B{button}-Motion>",     self._pan_move)
        self._render()

    # ── öffentliche API ───────────────────────────────────────────────────────
    def load(self, path: str | Path, bed=None) -> None:
        """Bild laden. bed gibt bei der Vorschau die Fläche des Scannerglases an."""
        orig = None
        try:
            with Image.open(str(path)) as im:
                orig = im.copy()
        except (OSError, SyntaxError, ValueError) as e:
            print(f"CropCanvas.load: Bild nicht lesbar ({path}): {e}")
        self._reset(orig, bed)

    def clear(self) -> None:
        self._reset(None, None)

    def _reset(self, orig, bed) -> None:
        """Neues Bild oder leere Fläche. Kein alter Ziehvorgang darf weiterwirken."""
        self._cancel_text_entry()
        self._orig = orig
        self._dpi  = image_dpi(orig, None) if orig else None
        self._bed  = bed if orig else None
        self._rot  = 0
        self._crop = None
        self._drag = self._ann_drag = self._img_drag = self._img_sel = None
        self._text_drag_ann = self._text_drag_offset = None
        self._ann_preview = None
        self.history = PageHistory()
        self._anns = []
        self._zoom = 1.0
        self._pan = [0, 0]
        self._update_disp()
        self._render(); self._fire()

    def _update_disp(self) -> None:
        self._disp = (self._orig if self._rot == 0 or self._orig is None
                      else self._orig.rotate(-self._rot, expand=True))
        view = self._disp
        if view is not None and view.mode not in ("L", "RGB"):
            # S/W-Bilder lassen sich nur als Graustufen sauber verkleinern.
            view = view.convert("L" if view.mode in ("1", "I", "I;16", "F") else "RGB")
        self._view = view
        self._tk_key = None

    def rotate(self, deg: int) -> None:
        """Dreht nur die Anzeige. Seiten dreht die App direkt in der Datei."""
        if not self._orig: return
        self._rot  = (self._rot + deg) % 360
        self._update_disp()
        self.history.clear()        # alte Auswahlen passen nicht zur neuen Lage
        self._crop = None
        self._render(); self._fire()

    def reset_crop(self) -> None:
        if self._crop is None: return
        self._push_history()
        self._crop = None
        self._render(); self._fire()

    def set_crop(self, crop) -> None:
        self._push_history()
        self._crop = crop
        self._render(); self._fire()

    def zoom_in(self):  self._zoom_step(1.25)
    def zoom_out(self): self._zoom_step(1/1.25)
    def zoom_fit(self):
        self._zoom = 1.0; self._pan = [0, 0]; self._render()

    def _push_history(self) -> None:
        """Aktuelle Auswahl für Undo merken."""
        self.history.record(kind="crop", crop=self._crop)


    def undo(self) -> bool:
        """Letzten Schritt an Auswahl oder Annotations zurücknehmen."""
        return self._step(self.history.undo, self.history.redo)

    def redo(self) -> bool:
        return self._step(self.history.redo, self.history.undo)

    def _step(self, source: list[dict], target: list[dict]) -> bool:
        """False, wenn nichts da ist oder die App die Seitendatei tauschen muss."""
        if not source or source[-1]["kind"] == "page":
            return False
        entry = source.pop()
        if entry["kind"] == "ann":
            target.append({**entry, "anns": copy.deepcopy(self._anns)})
            # In der Liste selbst ersetzen: die App hält dieselbe Liste.
            self._anns[:] = entry["anns"]
            self._select(None)
            self._render(); self._edited()
        else:
            target.append({**entry, "crop": self._crop})
            self._crop = entry["crop"]
            self._render(); self._fire()
        return True

    # ── Annotation-API ────────────────────────────────────────────────────────
    def set_annotations(self, anns: list[dict], history: "PageHistory | None" = None) -> None:
        """Setzt die Annotations-Liste (Referenz) und den Verlauf der Seite."""
        self._anns = anns
        if history is not None:
            history.forget_selection()
            self.history = history
        self._ann_preview = None
        self._select(None)
        self._render()

    def _edited(self) -> None:
        if self._on_edit: self._on_edit()

    def _select(self, ann: "dict | None") -> None:
        self._img_drag = None
        changed = ann is not self._img_sel
        self._img_sel = ann
        if changed and self._on_select: self._on_select()

    def set_text_props(self, size: int, color: str) -> None:
        """Schriftgröße und -farbe für das Inline-Text-Werkzeug setzen."""
        self._text_size  = size
        self._text_color = color

    def set_tool(self, tool: str | None) -> None:
        """Aktiviert ein Annotation-Tool ('redact','erase','highlight','text',None)."""
        self._confirm_text_entry()  # offenen Text beim Werkzeugwechsel übernehmen
        self._text_drag_ann    = None
        self._text_drag_offset = None
        self._ann_drag = None
        self._ann_preview = None
        self._img_drag = None
        self._tool = tool
        if tool != "object":
            self._select(None)
        self.config(cursor="xterm" if tool == "text" else "crosshair")
        self._render()

    # ── Bilder einfügen ───────────────────────────────────────────────────────
    def add_image(self, path: str, size: tuple[int, int], dpi=None) -> "dict | None":
        """Legt ein Bild in die Mitte des sichtbaren Ausschnitts und wählt es aus.

        Mit bekannter Auflösung erscheint es in Originalgröße, höchstens aber
        mit 60 % der Seitenbreite und Seitenhöhe.
        """
        if not self._disp:
            return None
        pw, ph = self._disp.size
        w, h = max(1, size[0]), max(1, size[1])
        page_dpi = self._dpi or pw / (A4_W_MM / 25.4)
        fw = (w / dpi * page_dpi) / pw if dpi else 0.4
        fw = min(fw, 0.6, 0.6 * (ph / pw) * (w / h))
        fh = fw * pw / ph * h / w
        cx, cy = self._norm(self.winfo_width() / 2, self.winfo_height() / 2)
        x0 = max(0.0, min(1 - fw, cx - fw / 2))
        y0 = max(0.0, min(1 - fh, cy - fh / 2))
        ann = {"type": "image", "coords": (x0, y0, x0 + fw, y0 + fh),
               "path": path, "rot": 0}
        self._push_ann_history()
        self._anns.append(ann)
        self._select(ann)
        self._render(); self._edited()
        return ann

    def selected_object(self) -> "dict | None":
        if self._tool == "object" and any(a is self._img_sel for a in self._anns):
            return self._img_sel
        return None

    def remove_selected(self) -> bool:
        """Entfernt das ausgewählte Objekt. False, wenn keines ausgewählt ist."""
        ann = self.selected_object()
        if ann is None:
            return False
        self._push_ann_history()
        self._anns[:] = [a for a in self._anns if a is not ann]
        self._select(None)
        self._render(); self._edited()
        return True

    def change_selected(self, **values) -> None:
        """Eigenschaften des ausgewählten Objekts ändern, mit Undo."""
        ann = self.selected_object()
        if ann is None or all(ann.get(k) == v for k, v in values.items()):
            return
        self._push_ann_history()
        ann.update(values)
        self._render(); self._edited()

    def _text_metrics(self, ann: dict) -> tuple[int, float, float]:
        """Schrifthöhe, Breite und Höhe eines Textblocks in Canvas-Pixeln."""
        px = self._text_px(ann.get("size", 14))
        lines = ann.get("text", "").split("\n")
        # Mit der PDF-Schrift gemessen, bei fester Größe und dann verkleinert.
        width = max(annotation_font(64).getlength(line) for line in lines) * px / 64
        return px, max(px, width), px * TEXT_LINE_FACTOR * (len(lines) - 1) + px * 1.2

    def _object_box(self, ann: dict) -> tuple[float, float, float, float]:
        """Rechteck eines Objekts in Canvas-Pixeln."""
        x0, y0 = self._cv(ann["coords"][0], ann["coords"][1])
        if ann.get("type") != "text":
            return (x0, y0, *self._cv(ann["coords"][2], ann["coords"][3]))
        _px, w, h = self._text_metrics(ann)
        dx0, dy0, dx1, dy1 = {90: (-h, 0, 0, w), 180: (-w, -h, 0, 0),
                              270: (0, -w, h, 0)}.get(ann.get("rot", 0), (0, 0, w, h))
        return x0 + dx0, y0 + dy0, x0 + dx1, y0 + dy1

    def _hit_test_object(self, x: float, y: float) -> "dict | None":
        """Oberstes Objekt unter dem Canvas-Punkt (x, y)."""
        for ann in reversed(self._anns):
            x0, y0, x1, y1 = self._object_box(ann)
            if x0 - 2 <= x <= x1 + 2 and y0 - 2 <= y <= y1 + 2:
                return ann
        return None

    def _object_handle(self, x: float, y: float) -> "str | None":
        """Eckgriff des ausgewählten Objekts unter (x, y): lt, rt, lb oder rb."""
        ann = self.selected_object()
        if ann is None or ann.get("type") == "text":
            return None     # Textgröße steht in der Werkzeugleiste
        x0, y0, x1, y1 = self._object_box(ann)
        tol = self.HANDLE + 3
        for name, (hx, hy) in (("lt", (x0, y0)), ("rt", (x1, y0)),
                               ("lb", (x0, y1)), ("rb", (x1, y1))):
            if abs(x - hx) <= tol and abs(y - hy) <= tol:
                return name
        return None

    def _drag_object(self, e) -> None:
        """Ausgewähltes Objekt verschieben oder an einer Ecke ziehen."""
        drag, ann = self._img_drag, self._img_sel
        if not drag["pushed"]:
            self._push_ann_history()
            drag["pushed"] = True
        x0, y0, x1, y1 = drag["rect"]
        if drag["mode"] == "move":
            sx, sy = drag["start"]
            dx = (e.x - sx) / self._iw
            dy = (e.y - sy) / self._ih
            if x1 - x0 <= 1: dx = max(-x0, min(1 - x1, dx))
            if y1 - y0 <= 1: dy = max(-y0, min(1 - y1, dy))
            ann["coords"] = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
        elif ann.get("type") != "image":
            # Flächen lassen sich frei ziehen.
            rx, ry = self._norm(e.x, e.y)
            gap = 0.004
            if "l" in drag["mode"]: x0 = min(rx, x1 - gap)
            else:                   x1 = max(rx, x0 + gap)
            if "t" in drag["mode"]: y0 = min(ry, y1 - gap)
            else:                   y1 = max(ry, y0 + gap)
            ann["coords"] = (x0, y0, x1, y1)
        else:
            # Gegenüberliegende Ecke bleibt stehen, das Seitenverhältnis auch.
            w, h = (x1 - x0) * self._iw, (y1 - y0) * self._ih
            sx = 1 if "r" in drag["mode"] else -1
            sy = 1 if "b" in drag["mode"] else -1
            ax, ay = self._cv(x0 if sx > 0 else x1, y0 if sy > 0 else y1)
            # Die Richtung mit der größeren Bewegung bestimmt die neue Größe.
            fx, fy = sx * (e.x - ax) / w, sy * (e.y - ay) / h
            scale = fx if abs(fx - 1) >= abs(fy - 1) else fy
            scale = max(scale, 14 / min(w, h))
            scale = min(scale, 3 * self._iw / w, 3 * self._ih / h)
            bx, by = ax + sx * w * scale, ay + sy * h * scale
            nx = sorted(((ax - self._ix) / self._iw, (bx - self._ix) / self._iw))
            ny = sorted(((ay - self._iy) / self._ih, (by - self._iy) / self._ih))
            ann["coords"] = (nx[0], ny[0], nx[1], ny[1])
        self._render()

    def _draw_image_annotation(self, ann: dict, cache: dict) -> None:
        """Zeichnet ein eingefügtes Bild. Nur der sichtbare Teil wird berechnet."""
        x0, y0 = self._cv(ann["coords"][0], ann["coords"][1])
        x1, y1 = self._cv(ann["coords"][2], ann["coords"][3])
        w, h = x1 - x0, y1 - y0
        cw, ch = max(self.winfo_width(), 10), max(self.winfo_height(), 10)
        vx0, vy0 = max(x0, 0), max(y0, 0)
        vx1, vy1 = min(x1, cw), min(y1, ch)
        tw, th = round(vx1 - vx0), round(vy1 - vy0)
        if w >= 1 and h >= 1 and tw >= 1 and th >= 1:
            try:
                src = overlay_image(ann["path"], ann.get("rot", 0))
            except (OSError, ValueError):
                src = None
            if src is None:
                self.create_rectangle(x0, y0, x1, y1, outline=RED, dash=(3, 3), tags="ann")
                self.create_text((x0 + x1) / 2, (y0 + y1) / 2, text="Bild fehlt",
                                 fill=RED, font=canvas_font(self, 12), tags="ann")
            else:
                box = ((vx0 - x0) / w * src.width,  (vy0 - y0) / h * src.height,
                       (vx1 - x0) / w * src.width,  (vy1 - y0) / h * src.height)
                key = (ann["path"], ann.get("rot", 0), tw, th, tuple(round(v, 1) for v in box))
                photo = self._img_tk.get(key)
                if photo is None:
                    photo = ImageTk.PhotoImage(
                        src.resize((tw, th), Image.Resampling.BILINEAR, box=box))
                cache[key] = photo
                self.create_image(round(vx0), round(vy0), anchor="nw", image=photo, tags="ann")

    def _draw_object_frame(self, ann: dict) -> None:
        """Rahmen im Objekt-Modus: zeigt, was sich anfassen lässt."""
        x0, y0, x1, y1 = self._object_box(ann)
        if ann is self._img_sel:
            self.create_rectangle(x0, y0, x1, y1, outline=CROP_C, width=2,
                                  dash=(6, 3), tags="ann")
            if ann.get("type") == "text":
                return
            r = self.HANDLE
            for hx, hy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                self.create_rectangle(hx - r, hy - r, hx + r, hy + r,
                                      fill=CROP_C, outline="#000000", tags="ann")
        else:
            self.create_rectangle(x0, y0, x1, y1, outline=SUB, dash=(2, 4), tags="ann")

    def text_props(self) -> "tuple[int, str] | None":
        """Größe und Farbe des Textes, der ausgewählt oder in Arbeit ist."""
        ann = self._text_edit or self.selected_object()
        if ann is None or ann.get("type") != "text":
            return None
        return ann.get("size", 14), ann.get("color", "#000000")

    def set_highlight_color(self, color: str) -> None:
        self._hl_color = color

    def commit_text(self) -> None:
        """Offene Texteingabe übernehmen, zum Beispiel vor dem Speichern."""
        self._confirm_text_entry()

    def _push_ann_history(self) -> None:
        """Stand der Annotations für Undo merken."""
        self.history.record(kind="ann", anns=copy.deepcopy(self._anns))

    def _crop_unrotated(self):
        """Auswahl in den Koordinaten des ungedrehten Bildes."""
        rx0, ry0, rx1, ry1 = self._crop
        if self._rot == 90:  return (ry0, 1 - rx1, ry1, 1 - rx0)
        if self._rot == 180: return (1 - rx1, 1 - ry1, 1 - rx0, 1 - ry0)
        if self._rot == 270: return (1 - ry1, rx0, 1 - ry0, rx1)
        return self._crop

    def get_crop_mm(self):
        """Scanbereich (left, top, width, height) in mm auf dem Scannerglas.

        Liefert None ohne Auswahl oder wenn das Bild keine Vorschau ist.
        Eine gedrehte Vorschau wird auf die Lage des Glases zurückgerechnet.
        """
        if not self._crop or not self._bed: return None
        u0, v0, u1, v1 = self._crop_unrotated()
        bl, bt, bw, bh = self._bed
        l, t = round(bl + u0*bw, 1), round(bt + v0*bh, 1)
        w, h = round((u1-u0)*bw, 1), round((v1-v0)*bh, 1)
        if w < 3 or h < 3: return None
        return (l, t, w, h)

    def crop_size_mm(self):
        """Breite und Höhe der Auswahl in mm, so wie sie angezeigt wird."""
        if not self._crop or not self._disp: return None
        rx0, ry0, rx1, ry1 = self._crop
        if self._bed:
            bw, bh = self._bed[2], self._bed[3]
            if self._rot in (90, 270): bw, bh = bh, bw
        elif self._dpi:
            bw = self._disp.width  / self._dpi * 25.4
            bh = self._disp.height / self._dpi * 25.4
        else:
            return None
        return ((rx1-rx0)*bw, (ry1-ry0)*bh)

    def crop_box(self):
        """Auswahl als Pixelrechteck des angezeigten Bildes oder None."""
        if not self._crop or not self._disp: return None
        rx0, ry0, rx1, ry1 = self._crop
        ow, oh = self._disp.size
        box = (max(0, round(rx0*ow)), max(0, round(ry0*oh)),
               min(ow, round(rx1*ow)), min(oh, round(ry1*oh)))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8: return None
        return box

    def get_rotation(self): return self._rot

    def has_image(self) -> bool:
        """True wenn ein Bild geladen ist."""
        return self._disp is not None

    def has_crop(self) -> bool:
        """True wenn eine Crop-Auswahl aktiv ist."""
        return self._crop is not None

    def has_bed(self) -> bool:
        """True wenn das Bild eine Vorschau des Scannerglases ist."""
        return self._bed is not None

    def image_copy(self):
        return self._disp.copy() if self._disp else None

    # ── intern ────────────────────────────────────────────────────────────────
    def _fit_size(self, cw, ch):
        ow, oh = self._disp.size
        scale = min((cw - 8) / ow, (ch - 8) / oh) * self._zoom
        return max(1, round(ow * scale)), max(1, round(oh * scale))

    def _zoom_step(self, f, x=None, y=None):
        if not self._disp: return
        cw = max(self.winfo_width(),  10)
        ch = max(self.winfo_height(), 10)
        x = cw / 2 if x is None else x
        y = ch / 2 if y is None else y
        # Der Bildpunkt unter dem Mauszeiger bleibt beim Zoomen an seiner Stelle.
        u = (x - self._ix) / self._iw
        v = (y - self._iy) / self._ih
        self._zoom = max(0.2, min(8.0, self._zoom * f))
        iw, ih = self._fit_size(cw, ch)
        self._pan = [round(x - u*iw) - (cw - iw)//2, round(y - v*ih) - (ch - ih)//2]
        self._render()

    def _pan_press(self, e):
        self._pan_start = (e.x, e.y, self._pan[0], self._pan[1])

    def _pan_move(self, e):
        if not self._pan_start or not self._disp: return
        x, y, px, py = self._pan_start
        self._pan = [px + e.x - x, py + e.y - y]
        self._render()

    @staticmethod
    def _place(canvas, size, pan):
        """Position und begrenzte Verschiebung einer Achse."""
        centered = (canvas - size) // 2
        if size <= canvas:
            return centered, 0
        pos = max(canvas - size, min(0, centered + pan))
        return pos, pos - centered

    def _render(self):
        # Die laufende Texteingabe überlebt das Neuzeichnen.
        self.addtag_all("old")
        if self._text_entry_id is not None:
            self.dtag(self._text_entry_id, "old")
        self.delete("old")
        cw = max(self.winfo_width(),  10)
        ch = max(self.winfo_height(), 10)
        if not self._disp:
            self.create_text(cw//2, ch//2,
                text="Noch keine Seite\n\n"
                     "Links scannen oder eine Datei öffnen.\n"
                     "Hier bearbeiten, dann als PDF speichern.",
                fill=SUB, font=canvas_font(self, 18), justify="center")
            return

        ow, oh = self._disp.size
        iw, ih = self._fit_size(cw, ch)
        self._ix, self._pan[0] = self._place(cw, iw, self._pan[0])
        self._iy, self._pan[1] = self._place(ch, ih, self._pan[1])
        self._iw = iw; self._ih = ih

        # Nur den sichtbaren Teil skalieren: bleibt auch bei starkem Zoom schnell.
        vx0, vy0 = max(0, self._ix), max(0, self._iy)
        vx1, vy1 = min(cw, self._ix + iw), min(ch, self._iy + ih)
        if vx1 > vx0 and vy1 > vy0:
            sx, sy = ow / iw, oh / ih
            box = (round((vx0 - self._ix) * sx, 2), round((vy0 - self._iy) * sy, 2),
                   round((vx1 - self._ix) * sx, 2), round((vy1 - self._iy) * sy, 2))
            key = (vx1 - vx0, vy1 - vy0, box)
            if key != self._tk_key:
                img = self._view.resize((vx1 - vx0, vy1 - vy0), Image.LANCZOS,
                                        box=box, reducing_gap=2.0)
                self._tk = ImageTk.PhotoImage(img)
                self._tk_key = key
            self.create_image(vx0, vy0, anchor="nw", image=self._tk)
        self.create_rectangle(self._ix, self._iy,
                               self._ix+iw, self._iy+ih,
                               outline=RULE_C, width=1, dash=(4, 4))
        if self._crop:
            self._draw_crop()
        self._draw_annotations()
        self.create_text(cw-8, ch-8, text=f"{round(self._zoom*100)}%",
                         anchor="se", fill=SUB, font=canvas_font(self, 12))
        if self._text_entry_id is not None:
            self.coords(self._text_entry_id, *self._cv(self._text_rx, self._text_ry))
            self.tag_raise(self._text_entry_id)

    def _text_px(self, size) -> int:
        """Schriftgröße in Canvas-Pixeln. size ist in pt auf dem Papier."""
        dpi = self._dpi or (self._disp.width / (A4_W_MM / 25.4) if self._disp else 96)
        return max(6, round(size * dpi / 72 * self._iw / max(1, self._disp.width)))

    # ── Inline-Texteingabe ────────────────────────────────────────────────────
    def _open_text_entry(self, rx: float, ry: float, edit: "dict | None" = None) -> None:
        """Platziert ein mehrzeiliges Textfeld auf dem Canvas an der Klickposition.

        Kein Modal-Dialog, kein wait_window(), das Textfeld lebt
        als create_window()-Kind des Canvas im normalen Event-Loop.
        Eingefügter Text behält Zeilenumbrüche und Einrückungen.
        """
        self._confirm_text_entry()      # vorherigen Text übernehmen
        self._text_edit = edit
        if edit is not None:            # vorhandenen Text mit seinen Werten zeigen
            self._text_size  = edit.get("size", 14)
            self._text_color = edit.get("color", "#000000")
        self._text_rx = rx
        self._text_ry = ry
        cx, cy = self._cv(rx, ry)
        px = self._text_px(self._text_size)

        # Hintergrundfarbe: Schrift bleibt beim Tippen immer lesbar
        entry_bg = "#FFFFFF" if self._text_color in ("#000000", "#1C1C1E") else "#1C1C1E"
        entry = tk.Text(
            self,
            font=(ANNOTATION_FAMILY, -px, "bold"),
            fg=self._text_color,
            bg=entry_bg,
            insertbackground=self._text_color,
            relief="flat", bd=0, padx=0, pady=0,
            highlightbackground=self._text_color,
            highlightcolor=self._text_color,
            highlightthickness=1,
            wrap="none", undo=True,
            spacing1=0, spacing3=max(0, round(px * (TEXT_LINE_FACTOR - 1.2))),
            width=10, height=1,
        )
        win_id = self.create_window(cx, cy, window=entry, anchor="nw",
                                    tags="text_entry_win")
        self._text_entry    = entry
        self._text_entry_id = win_id
        if edit is not None:
            if self._on_select: self._on_select()   # Größe und Farbe anzeigen
            entry.insert("1.0", edit.get("text", ""))
            self._render()              # der Text selbst ist solange ausgeblendet

        def confirm(_e):
            self._confirm_text_entry()
            return "break"

        def newline(_e):
            entry.insert("insert", "\n")
            entry.see("insert")
            self._fit_text_entry()
            return "break"

        def cancel(_e):
            self._cancel_text_entry()
            return "break"

        entry.bind("<Return>",          confirm)
        entry.bind("<KP_Enter>",        confirm)
        entry.bind("<Shift-Return>",    newline)
        entry.bind("<Shift-KP_Enter>",  newline)
        entry.bind("<Escape>",          cancel)
        entry.bind("<<Paste>>",         self._paste_text)
        entry.bind("<Tab>",             lambda _e: (entry.insert("insert", " " * TEXT_TAB_WIDTH), "break")[1])
        entry.bind("<KeyRelease>",      lambda _e: self._fit_text_entry())
        entry.bind("<ButtonRelease-2>", lambda _e: self.after_idle(self._fit_text_entry))
        entry.bind("<FocusOut>",  lambda _e, w=entry: self.after(80, lambda: self._focusout_text(w)))
        self._fit_text_entry()
        entry.focus_set()

    def _paste_text(self, _e=None) -> str:
        """Zwischenablage einfügen: Umbrüche und Einrückungen bleiben erhalten."""
        entry = self._text_entry
        if entry is None:
            return "break"
        try:
            raw = entry.clipboard_get()
        except tk.TclError:
            try:
                raw = entry.selection_get(selection="CLIPBOARD")
            except tk.TclError:
                return "break"      # Zwischenablage leer oder kein Text
        for brk in ("\r\n", "\r", "\u2028", "\u2029", "\x0b", "\x0c", "\x85"):
            raw = raw.replace(brk, "\n")
        raw = "\n".join(line.expandtabs(TEXT_TAB_WIDTH) for line in raw.split("\n"))
        try:
            entry.delete("sel.first", "sel.last")   # markierten Text ersetzen
        except tk.TclError:
            pass
        entry.insert("insert", raw)
        entry.see("insert")
        self._fit_text_entry()
        return "break"

    def _fit_text_entry(self) -> None:
        """Textfeld an den Inhalt anpassen, höchstens bis zum Canvas-Rand."""
        entry = self._text_entry
        if entry is None:
            return
        import tkinter.font as tkfont
        try:
            lines = entry.get("1.0", "end-1c").split("\n")
            font = tkfont.Font(font=entry.cget("font"))
            unit = max(1, font.measure("0"))
            line_h = max(1, font.metrics("linespace") + int(entry.cget("spacing3")))
            cx, cy = self._cv(self._text_rx, self._text_ry)
            max_w = max(10, int((self.winfo_width() - cx - 8) / unit))
            max_h = max(1, int((self.winfo_height() - cy - 8) / line_h))
            want_w = max(font.measure(line) for line in lines) // unit + 3
            entry.config(width=max(10, min(max_w, want_w)),
                         height=max(1, min(max_h, len(lines))))
        except tk.TclError:
            pass

    def _focusout_text(self, entry) -> None:
        """Klick außerhalb: getippten Text übernehmen statt verwerfen."""
        if self._text_entry is not entry:
            return
        try:
            focused = self.focus_get()
        except (KeyError, tk.TclError):
            focused = None
        # None: ein anderes Programm ist vorn, etwa um dort Text zu kopieren.
        if focused is not None and focused is not entry:
            self._confirm_text_entry()

    def _wrap_to_page(self, txt: str) -> str:
        """Zu breite Zeilen am rechten Seitenrand umbrechen."""
        if not self._disp:
            return txt
        page_w = self._disp.width
        dpi = self._dpi or page_w / (A4_W_MM / 25.4)
        px = max(8, round(self._text_size * dpi / 72))
        room = (1 - self._text_rx) * page_w - 0.02 * page_w
        return wrap_text(txt, max(room, px * 6), annotation_font(px))

    def _confirm_text_entry(self) -> None:
        """Text als Annotation übernehmen, Textfeld entfernen."""
        if not self._text_entry: return
        txt = normalize_text(self._text_entry.get("1.0", "end-1c"))
        edit = self._text_edit
        self._cancel_text_entry()
        if edit is not None:
            if txt == edit.get("text") or not any(a is edit for a in self._anns):
                return
            self._push_ann_history()
            if txt.strip():
                edit["text"] = txt if edit.get("rot") else self._wrap_to_page(txt)
            else:
                self._anns[:] = [a for a in self._anns if a is not edit]    # geleert = gelöscht
            self._render(); self._edited()
            return
        if not txt.strip(): return
        txt = self._wrap_to_page(txt)

        self._push_ann_history()
        # coords: (rx, ry, rx, ry), nur Ankerpunkt (linke obere Ecke der
        # ersten Zeile). "text" darf Zeilenumbrüche enthalten.
        self._anns.append({
            "type":   "text",
            "coords": (self._text_rx, self._text_ry,
                       self._text_rx, self._text_ry),
            "text":   txt,
            "size":   self._text_size,
            "color":  self._text_color,
        })
        self._render(); self._edited()

    def _cancel_text_entry(self) -> None:
        """Textfeld entfernen ohne zu speichern."""
        edit, self._text_edit = self._text_edit, None
        try:
            # Nur zurückholen, wenn der Fokus nicht schon woanders liegt.
            typing = self._text_entry is not None and self.focus_get() is self._text_entry
        except (KeyError, tk.TclError):
            typing = False
        if self._text_entry_id is not None:
            try: self.delete(self._text_entry_id)
            except tk.TclError: pass
            self._text_entry_id = None
        if self._text_entry is not None:
            try: self._text_entry.destroy()
            except tk.TclError: pass
            self._text_entry = None
            if typing:
                self.focus_set()    # Tastenkürzel greifen sofort wieder
        if edit is not None:
            self._render()          # ausgeblendeten Text wieder zeigen

    def _hit_test_text(self, rx: float, ry: float) -> "dict | None":
        """Gibt die Text-Annotation zurück, die (rx, ry) trifft, oder None.

        Trefferzone: alle Zeilen des Textes samt Griff links davon.
        Umgekehrte Reihenfolge → zuletzt platzierter Text hat Vorrang.
        """
        x, y = self._cv(rx, ry)
        for ann in reversed(self._anns):
            if ann.get("type") != "text":
                continue
            ax, ay = self._cv(ann["coords"][0], ann["coords"][1])
            px, width, height = self._text_metrics(ann)
            # Punkt in die Richtung des (gedrehten) Textes umrechnen
            turn = math.radians(ann.get("rot", 0))
            u = (x - ax) * math.cos(turn) + (y - ay) * math.sin(turn)
            v = (y - ay) * math.cos(turn) - (x - ax) * math.sin(turn)
            if -px * 1.6 <= u <= max(px * 2, width) and -px * 0.3 <= v <= height + px * 0.2:
                return ann
        return None

    def _crop_hit(self, x, y):
        """Welcher Teil der Auswahl liegt unter dem Mauszeiger?"""
        if not self._crop: return None
        x0, y0 = self._cv(self._crop[0], self._crop[1])
        x1, y1 = self._cv(self._crop[2], self._crop[3])
        tol = self.HANDLE + 3
        if not (x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol):
            return None
        edges = ""
        if abs(x - x0) <= tol:   edges += "l"
        elif abs(x - x1) <= tol: edges += "r"
        if abs(y - y0) <= tol:   edges += "t"
        elif abs(y - y1) <= tol: edges += "b"
        return edges or "move"

    def _hover(self, e) -> None:
        """Mausbewegung ohne Klick: Cursor zeigt, was ein Klick bewirkt."""
        if not self._disp:
            return
        if self._tool is None:
            self.config(cursor=self._CURSORS.get(self._crop_hit(e.x, e.y), "crosshair"))
        elif self._tool == "text":
            rx, ry = self._norm(e.x, e.y)
            self.config(cursor="fleur" if self._in_image(e.x, e.y)
                        and self._hit_test_text(rx, ry) else "xterm")
        elif self._tool == "object":
            handle = self._object_handle(e.x, e.y)
            if handle:
                self.config(cursor=self._CURSORS[handle])
            else:
                self.config(cursor="fleur" if self._hit_test_object(e.x, e.y) else "arrow")

    def _draw_annotations(self) -> None:
        """Zeichnet alle gespeicherten Annotations als Canvas-Overlays."""
        anns = list(self._anns)
        if self._ann_preview:
            anns = anns + [self._ann_preview]
        photos: dict = {}
        for ann in anns:
            if ann is self._text_edit:
                continue            # steht gerade im Textfeld
            rx0, ry0, rx1, ry1 = ann["coords"]
            x0, y0 = self._cv(rx0, ry0)
            x1, y1 = self._cv(rx1, ry1)
            t = ann.get("type")
            if t == "image":
                self._draw_image_annotation(ann, photos)
            elif t == "redact":
                self.create_rectangle(x0, y0, x1, y1,
                                      fill="#000000", outline="#FF453A", width=1,
                                      tags="ann")
            elif t == "erase":
                self.create_rectangle(x0, y0, x1, y1,
                                      fill="#FFFFFF", outline="#8E8E93", width=1,
                                      tags="ann")
            elif t == "highlight":
                col = ann.get("color", "#FFD60A")
                # Stipple-basierte Transparenz (nearest approximation in Tk)
                self.create_rectangle(x0, y0, x1, y1,
                                      fill=col, outline=col, width=1,
                                      stipple="gray50", tags="ann")
            elif t == "text":
                txt  = ann.get("text", "")
                col  = ann.get("color", "#000000")
                # Negative Größe = Pixel, damit die Anzeige zum PDF passt
                px   = self._text_px(ann.get("size", 14))
                # Jede Zeile einzeln, im selben Raster wie im PDF
                rot  = ann.get("rot", 0)
                turn = math.radians(rot)
                for i, line in enumerate(txt.split("\n")):
                    if line:
                        down = i * px * TEXT_LINE_FACTOR
                        self.create_text(x0 - down * math.sin(turn), y0 + down * math.cos(turn),
                                         text=line, anchor="nw", angle=-rot % 360,
                                         fill=col, font=(ANNOTATION_FAMILY, -px, "bold"),
                                         tags="ann")
                # Im Text-Modus: kleines Verschiebe-Handle (⠿) anzeigen
                if self._tool == "text" and not rot:
                    self.create_text(x0 - px * 0.3, y0, text="⠿", anchor="ne",
                                     fill=col, font=(UI_FONT, -max(8, px - 2)),
                                     tags="ann")
            if self._tool == "object":
                self._draw_object_frame(ann)
        self._img_tk = photos       # nur die gezeigten Bilder im Speicher halten

    # ── Koordinaten ───────────────────────────────────────────────────────────
    def _in_image(self, x, y) -> bool:
        return (self._ix <= x <= self._ix + self._iw and
                self._iy <= y <= self._iy + self._ih)

    def _norm(self, ex, ey):
        """Maus-Event → normalisiert [0..1], geclampt auf Bildfläche."""
        return (max(0.0, min(1.0, (ex - self._ix) / self._iw)),
                max(0.0, min(1.0, (ey - self._iy) / self._ih)))

    def _cv(self, rx, ry):
        """Normalisiert → Canvas-Pixel."""
        return self._ix + rx*self._iw, self._iy + ry*self._ih

    # ── Maus ──────────────────────────────────────────────────────────────────
    def _press(self, e):
        if not self._disp: return
        in_img = self._in_image(e.x, e.y)
        rx, ry = self._norm(e.x, e.y)
        if self._tool == "text":
            if not in_img:
                self._confirm_text_entry()
                return
            # Bestehenden Text treffen → verschieben; sonst neue Texteingabe
            hit = self._hit_test_text(rx, ry)
            if hit:
                self._confirm_text_entry()
                self.focus_set()
                self._text_drag_pushed = False
                self._text_drag_ann    = hit
                self._text_drag_offset = (rx - hit["coords"][0],
                                          ry - hit["coords"][1])
            else:
                self._open_text_entry(rx, ry)
            return
        # Fokus von Eingabefeldern nehmen, damit Tastenkürzel wieder greifen
        self.focus_set()
        if self._tool == "object":
            self._confirm_text_entry()
            handle = self._object_handle(e.x, e.y)
            hit = self._img_sel if handle else self._hit_test_object(e.x, e.y)
            self._select(hit)
            self._img_drag = hit and {"mode": handle or "move", "start": (e.x, e.y),
                                      "rect": tuple(hit["coords"]), "pushed": False}
            self._render()
            return
        if self._tool in ("redact", "erase", "highlight"):
            if in_img:
                self._ann_drag = (rx, ry)
            return
        # Standard: Auswahl neu ziehen, verschieben oder an den Griffen ändern
        hit = self._crop_hit(e.x, e.y)
        if hit is None and not in_img: return
        self._drag = {"mode": hit or "new", "start": (rx, ry), "crop": self._crop}

    def _double(self, e):
        """Doppelklick auf einen Text öffnet ihn zum Bearbeiten."""
        if self._disp and self._tool in ("text", "object"):
            hit = self._hit_test_text(*self._norm(e.x, e.y))
            if hit is not None:
                self._text_drag_ann = self._img_drag = None
                self._open_text_entry(hit["coords"][0], hit["coords"][1], edit=hit)
                return
        self._press(e)

    def _motion(self, e):
        if not self._disp: return
        rx1, ry1 = self._norm(e.x, e.y)
        if self._tool in ("redact", "erase", "highlight") and self._ann_drag:
            rx0, ry0 = self._ann_drag
            coords = (min(rx0, rx1), min(ry0, ry1),
                      max(rx0, rx1), max(ry0, ry1))
            self._ann_preview = {"type": self._tool, "coords": coords,
                                 "color": self._hl_color}
            self._render()
        elif self._tool == "object":
            if self._img_drag:
                self._drag_object(e)
        elif self._tool == "text" and self._text_drag_ann is not None:
            if not self._text_drag_pushed:
                self._push_ann_history()
                self._text_drag_pushed = True
            ox, oy = self._text_drag_offset
            nx = max(0.0, min(1.0, rx1 - ox))
            ny = max(0.0, min(1.0, ry1 - oy))
            self._text_drag_ann["coords"] = (nx, ny, nx, ny)
            self._render()
        elif self._drag:
            mode = self._drag["mode"]
            sx, sy = self._drag["start"]
            if mode == "new":
                self._crop = (min(sx, rx1), min(sy, ry1), max(sx, rx1), max(sy, ry1))
            else:
                x0, y0, x1, y1 = self._drag["crop"]
                if mode == "move":
                    dx = max(-x0, min(1 - x1, rx1 - sx))
                    dy = max(-y0, min(1 - y1, ry1 - sy))
                    x0, x1, y0, y1 = x0 + dx, x1 + dx, y0 + dy, y1 + dy
                else:
                    gap = 0.01
                    if "l" in mode: x0 = min(rx1, x1 - gap)
                    if "r" in mode: x1 = max(rx1, x0 + gap)
                    if "t" in mode: y0 = min(ry1, y1 - gap)
                    if "b" in mode: y1 = max(ry1, y0 + gap)
                self._crop = (x0, y0, x1, y1)
            self._render()

    def _release(self, e):
        if not self._disp: return
        rx1, ry1 = self._norm(e.x, e.y)
        if self._tool in ("redact", "erase", "highlight") and self._ann_drag:
            rx0, ry0 = self._ann_drag
            w = abs(rx1 - rx0); h = abs(ry1 - ry0)
            added = w > 0.002 and h > 0.002
            if added:
                self._push_ann_history()
                coords = (min(rx0, rx1), min(ry0, ry1),
                          max(rx0, rx1), max(ry0, ry1))
                ann: dict = {"type": self._tool, "coords": coords}
                if self._tool == "highlight":
                    ann["color"] = self._hl_color
                self._anns.append(ann)
            self._ann_drag = None
            self._ann_preview = None
            self._render()
            if added: self._edited()
        elif self._tool == "object":
            moved = self._img_drag and self._img_drag["pushed"]
            self._img_drag = None
            if moved: self._edited()
        elif self._tool == "text" and self._text_drag_ann is not None:
            self._text_drag_ann    = None
            self._text_drag_offset = None
            if self._text_drag_pushed: self._edited()
        elif self._drag:
            before = self._drag["crop"]
            if self._drag["mode"] == "new":
                rx0, ry0 = self._drag["start"]
                if abs(rx1-rx0) < 0.007 or abs(ry1-ry0) < 0.007:
                    self._crop = None       # einfacher Klick hebt die Auswahl auf
                else:
                    self._crop = (min(rx0,rx1), min(ry0,ry1),
                                  max(rx0,rx1), max(ry0,ry1))
            self._drag = None
            if self._crop != before:
                self.history.record(kind="crop", crop=before)
            self._render(); self._fire()

    # ── Crop-Overlay ──────────────────────────────────────────────────────────
    def _draw_crop(self):
        if not self._crop: return
        rx0, ry0, rx1, ry1 = self._crop
        x0, y0 = self._cv(rx0, ry0)
        x1, y1 = self._cv(rx1, ry1)
        ix, iy, iw, ih = self._ix, self._iy, self._iw, self._ih

        # Abgedunklung außerhalb
        for bx0, by0, bx1, by1 in [
            (ix,    iy,    ix+iw, y0   ),
            (ix,    y1,    ix+iw, iy+ih),
            (ix,    y0,    x0,    y1   ),
            (x1,    y0,    ix+iw, y1   ),
        ]:
            if bx1 > bx0+0.5 and by1 > by0+0.5:
                self.create_rectangle(bx0, by0, bx1, by1,
                                      fill="#000000", stipple="gray50",
                                      outline="", tags="ov")
        # Drittelregel
        for frac in (1/3, 2/3):
            self.create_line(x0+(x1-x0)*frac, y0, x0+(x1-x0)*frac, y1,
                             fill=RULE_C, dash=(3,5), tags="ov")
            self.create_line(x0, y0+(y1-y0)*frac, x1, y0+(y1-y0)*frac,
                             fill=RULE_C, dash=(3,5), tags="ov")
        # Rahmen
        self.create_rectangle(x0, y0, x1, y1,
                               outline=CROP_C, width=2, tags="crop")
        # Griffe
        hr = self.HANDLE
        mx, my = (x0+x1)/2, (y0+y1)/2
        for hx, hy in [(x0,y0),(x1,y0),(x0,y1),(x1,y1),
                       (mx,y0),(mx,y1),(x0,my),(x1,my)]:
            self.create_rectangle(hx-hr, hy-hr, hx+hr, hy+hr,
                                  fill=CROP_C, outline=BG, width=1, tags="ov")
        # Maß-Label
        size = self.crop_size_mm()
        if size:
            lbl = f"  {size[0]:.0f} × {size[1]:.0f} mm  "
            mid = (x0+x1)/2
            scale = getattr(self._root(), "ui_scale", 1.0)
            ly = y0 - 16 * scale if y0 > 24 * scale else y1 + 16 * scale
            label = self.create_text(mid, ly, text=lbl, fill=CROP_C,
                                     font=canvas_font(self, 14, "bold"), tags="ov")
            bounds = self.bbox(label)
            background = self.create_rectangle(*bounds, fill=PANEL, outline=BORDER, tags="ov")
            self.tag_lower(background, label)

    def _fire(self):
        if self._on_change: self._on_change()


# ─────────────────────────────────────────────────────────────────────────────
# ThumbnailStrip
# ─────────────────────────────────────────────────────────────────────────────
class ThumbnailStrip(tk.Canvas):
    TW, TH, PAD = 140, 190, 8

    def __init__(self, master, on_select=None, on_move=None, on_menu=None,
                 annotations=None, **kw):
        super().__init__(master, **kw)
        self._on_select = on_select
        self._on_move = on_move             # (von, nach) nach dem Ziehen
        self._on_menu = on_menu             # (Index, Ereignis) bei Rechtsklick
        self._annotations = annotations or (lambda _path: [])
        self._press_at = self._drop = None  # Ziehen: Start (Index, y) und Ziel
        self._thumbs = []; self._paths = []; self._sel = -1
        self._gen = 0            # verwirft Ergebnisse überholter Ladevorgänge
        self._cache = {}         # (Pfad, Änderungszeit, Größe) → PIL-Bild
        self.bind("<Configure>", lambda _: self._draw())
        self.bind("<Button-1>",  self._click)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Button-3>",  self._menu)
        self.bind("<Button-4>",  lambda _e: self.yview_scroll(-1, "units"))
        self.bind("<Button-5>",  lambda _e: self.yview_scroll(1, "units"))
        self.config(yscrollincrement=40)

    def _row(self):
        return self.TH + self.PAD * 2

    def set_ui_scale(self, factor):
        self.TW, self.TH, self.PAD = (round(n * factor) for n in (140, 190, 8))
        self.config(yscrollincrement=round(40 * factor))
        self.set_pages(self._paths, self._sel)

    def set_pages(self, paths: list[str], selected: int | None = None) -> None:
        self._paths = list(paths)
        n = len(self._paths)
        self._sel = -1 if not n else (n - 1 if selected is None else min(selected, n - 1))
        self._gen += 1
        self._press_at = self._drop = None
        for key in list(self._cache):       # entfernte Seiten nicht im Speicher halten
            if key[0] not in self._paths:
                self._cache.pop(key, None)
        self._thumbs = [None] * n   # Platzhalter; werden im Hintergrund befüllt
        self.config(scrollregion=(0, 0, self.TW + self.PAD * 2,
                                  max(1, n) * self._row() + self.PAD))
        self._draw()
        self._see(self._sel)
        # Thumbnails asynchron laden, kein GUI-Freeze bei vielen Seiten
        threading.Thread(target=self._load_thumbs_bg,
                         args=(list(self._paths), self._gen, self.TW, self.TH,
                               [copy.deepcopy(self._annotations(p)) for p in self._paths]),
                         daemon=True).start()

    def _thumb(self, path, tw, th, anns):
        """PIL-Miniatur mit Markierungen. Das Seitenbild kommt aus dem Cache."""
        key = (path, os.stat(path).st_mtime_ns, tw, th)
        cached = self._cache.get(key)
        if cached is None:
            with Image.open(path) as im:
                dpi, width = image_dpi(im), im.width
                img = im.convert("L") if im.mode in ("1", "I", "I;16", "F") else im.copy()
            img.thumbnail((tw, th), Image.LANCZOS, reducing_gap=2.0)
            for old in [k for k in list(self._cache) if k[0] == path]:
                self._cache.pop(old, None)
            cached = self._cache[key] = (img, dpi * img.width / width)
        img, dpi = cached
        if anns:
            img = img.convert("RGB")
            draw_annotations(img, dpi, anns, warn=lambda _msg: None)
        return img

    def _load_thumbs_bg(self, paths, gen: int, tw: int, th: int, anns) -> None:
        """Thread: PIL-Bilder laden + skalieren, dann an den Hauptthread übergeben."""
        for i, p in enumerate(paths):
            if gen != self._gen:
                return
            try:
                img = self._thumb(p, tw, th, anns[i])
                # PhotoImage MUSS im Hauptthread erzeugt werden (Tk-Constraint)
                post_ui(lambda i=i, im=img: self._set_thumb_pil(gen, i, im))
            except Exception:
                pass    # korrupte Datei → Platzhalter bleibt None

    def _set_thumb_pil(self, gen: int, idx: int, img) -> None:
        """Hauptthread: PIL-Bild → PhotoImage, Streifen aktualisieren."""
        if gen == self._gen and idx < len(self._thumbs):
            self._thumbs[idx] = ImageTk.PhotoImage(img)
            self._draw()

    def refresh_thumb(self, idx):
        """Einzelnes Thumbnail nach einer Änderung der Seite aktualisieren."""
        if 0 <= idx < len(self._paths):
            try:
                self._thumbs[idx] = ImageTk.PhotoImage(
                    self._thumb(self._paths[idx], self.TW, self.TH,
                                self._annotations(self._paths[idx])))
                self._draw()
            except Exception: pass

    def select(self, idx: int) -> None:
        self._sel = idx if 0 <= idx < len(self._paths) else -1
        self._draw()
        self._see(self._sel)

    def _see(self, idx: int) -> None:
        """Markierte Seite in den sichtbaren Bereich holen."""
        height = self.winfo_height()
        if idx < 0 or height <= 1: return
        total = max(1, len(self._paths)) * self._row() + self.PAD
        top, bottom = idx * self._row(), (idx + 1) * self._row() + self.PAD
        if top < self.canvasy(0):
            self.yview_moveto(top / total)
        elif bottom > self.canvasy(height):
            self.yview_moveto(max(0, bottom - height) / total)

    def _draw(self):
        self.delete("all")
        for i, tkimg in enumerate(self._thumbs):
            y  = self.PAD + i*self._row()
            x  = self.PAD
            bg = BLUE if i == self._sel else ACCENT
            self.create_rectangle(x-2, y-2, x+self.TW+2, y+self.TH+2, fill=bg, outline="")
            if tkimg:
                tw, th = tkimg.width(), tkimg.height()
                self.create_image(x+(self.TW-tw)//2, y+(self.TH-th)//2,
                                  anchor="nw", image=tkimg)
            self.create_text(x+self.TW//2, y+self.TH+2, text=str(i+1), anchor="n",
                             fill=TEXT if i == self._sel else SUB,
                             font=canvas_font(self, 12))
        if self._drop is not None:
            y = self.PAD // 2 + self._drop * self._row()
            self.create_line(0, y, self.TW + self.PAD * 2, y, fill=YELLOW, width=4)

    def _index_at(self, e) -> int:
        return int(self.canvasy(e.y)) // self._row()

    def _drag(self, e):
        """Seite mit gedrückter Maustaste an eine andere Stelle ziehen."""
        if self._press_at is None or abs(e.y - self._press_at[1]) < 12:
            return
        if e.y < 0: self.yview_scroll(-1, "units")
        elif e.y > self.winfo_height(): self.yview_scroll(1, "units")
        gap = (self.canvasy(e.y) + self._row() / 2) // self._row()
        self._drop = max(0, min(len(self._paths), int(gap)))
        self._draw()

    def _release(self, _e):
        start, drop = self._press_at, self._drop
        self._press_at = self._drop = None
        if start is None or drop is None:
            return
        target = drop - 1 if drop > start[0] else drop
        self._draw()
        if target != start[0] and self._on_move:
            self._on_move(start[0], target)

    def _menu(self, e):
        self._click(e)
        self._press_at = None
        idx = self._index_at(e)
        if 0 <= idx < len(self._paths) and self._on_menu:
            self._on_menu(idx, e)

    def _click(self, e):
        self.focus_set()            # Tastenkürzel wirken danach auf die Seite
        idx = self._index_at(e)
        self._press_at = (idx, e.y) if 0 <= idx < len(self._paths) else None
        if 0 <= idx < len(self._paths):
            self._sel = idx; self._draw()
            if self._on_select: self._on_select(idx, self._paths[idx])


# ─────────────────────────────────────────────────────────────────────────────
# Haupt-App
# ─────────────────────────────────────────────────────────────────────────────
class App(tk.Tk):

    def __init__(self):
        super().__init__()
        # System-DPI vor der Vereinheitlichung der Tk-Maße erfassen.
        system_dpi = self.winfo_fpixels("1i")
        self._automatic_scale = automatic_scale(self.winfo_screenwidth(), self.winfo_screenheight(), system_dpi)
        self.tk.call("tk", "scaling", 96 / 72)

        # Beste verfügbare Systemschrift ermitteln (Apple-Priorität)
        import tkinter.font as _tkf
        _avail = set(_tkf.families())
        global UI_FONT
        for _c in (".AppleSystemUIFont", "SF Pro Display", "Inter",
                   "Helvetica Neue", "Cantarell", "Ubuntu",
                   "Liberation Sans", "DejaVu Sans", "Helvetica"):
            if _c in _avail:
                UI_FONT = _c
                break

        self.title("Scanner Programm  ·  OCR  ·  PDF")
        self.configure(bg=BG)
        global _ui_queue
        self._ui_queue = _ui_queue = UiQueue(self)
        self.cfg = load_config()
        self.ui_scale = 1.0
        self._ui_scaler = UIScaler(self)
        self._scale_choice = tk.StringVar(value=self.cfg.get("ui_scale", "Automatisch"))
        self.geometry(self._safe_geometry(self.cfg.get("window")))
        self.minsize(1100, 700)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.device    = self.cfg.get("device", DEFAULTS["device"])
        self.pages     = []       # Liste der gescannten TIFF-Pfade
        self.busy      = False
        self.scan_date = date.today()
        self._active_idx = -1     # welche Seite gerade im Canvas angezeigt wird
        # Seitenpfad → Markierungen beim letzten Speichern. Fehlt die Seite, ist
        # sie neu oder ihre Datei wurde seither verändert.
        self._saved_pages: dict[str, list[dict]] = {}
        self._order_changed = False     # Seiten seit dem Speichern umsortiert
        self._scan_area = None    # (l, t, w, h) in mm aus der Vorschau, None = ganze Seite
        self._preview_path = None
        # Alle Arbeitsdateien an einem Ort, beim Beenden wird er gelöscht.
        self._workdir  = tempfile.mkdtemp(prefix="scanner_ocr_")
        self._procs: set[subprocess.Popen] = set()   # laufende externe Programme
        self._proc_lock = threading.Lock()
        self._cancel   = threading.Event()
        self._history: dict[str, PageHistory] = {}      # Seitenpfad → Undo/Redo
        self._removed: list[dict] = []                  # entfernte Seiten für Undo

        # ── Annotations ───────────────────────────────────────────────────────
        # Key = Seitenpfad, Value = Liste von Annotation-Dicts. Der Pfad bleibt
        # beim Verschieben und Entfernen von Seiten gültig, ein Index nicht.
        self._annotations: dict[str, list[dict]] = {}
        self._current_tool: str | None = None
        self._syncing = False           # Leiste folgt gerade der Auswahl
        self._tool_btns: dict[str, tk.Button] = {}   # für Highlight-Feedback
        self._hl_color_var: tk.StringVar | None = None
        self._config_loading = True
        self._meta_save_job = None

        self._controls: list = []       # (Bedienelement, Bedingung) für _upd_controls
        self._sources: dict[str, str] = {}      # Papierquellen des Scanners, leer = unbekannt
        self._primary: dict = {}        # Hauptknopf → seine Farbe
        self._log_open = bool(self.cfg.get("show_log", False))
        stored = self.cfg.get("open_dialog")
        # Ansicht des Öffnen-Dialogs; open_dir stammt aus älteren Einstellungen
        self._open_state = (dict(stored) if isinstance(stored, dict)
                            else {"folder": str(self.cfg.get("open_dir") or "")})
        stored = self.cfg.get("save_dialog")
        self._save_state = dict(stored) if isinstance(stored, dict) else {}
        for state in (self._open_state, self._save_state):
            if not isinstance(state.get("recent"), list):
                state["recent"] = []
        # Schlichte Knöpfe ohne hellen Rahmen, mit Tastaturfokus in Blau
        for kind in ("Button", "Radiobutton", "Checkbutton", "Entry", "Spinbox", "Listbox", "Text"):
            self.option_add(f"*{kind}.highlightThickness", 1)
            self.option_add(f"*{kind}.highlightBackground", BORDER)
            self.option_add(f"*{kind}.highlightColor", BLUE)
        self.option_add("*Button.borderWidth", 0)
        self.option_add("*Button.activeBackground", "#48484A")
        self.option_add("*Button.activeForeground", TEXT)
        self.option_add("*Button.disabledForeground", "#636366")

        self._ttk_style()
        self._build()
        self._apply_config()
        self._set_ui_scale()
        self._config_loading = False
        self._set_tool(None)
        self._upd_controls()
        self._bind_keys()
        self._log(f"Konfig: {CONFIG_FILE}")
        self._log(f"Bereit  ·  Gerät: {self.device}")

    def _safe_geometry(self, value) -> str:
        """Gespeicherte Fenstergeometrie prüfen: nie außerhalb des Bildschirms."""
        match = re.fullmatch(r"(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?", str(value or ""))
        if not match:
            return DEFAULTS["window"]
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(int(match[1]), sw), min(int(match[2]), sh)
        if match[3] is None:
            return f"{w}x{h}"
        # Nach einem Monitorwechsel kann die alte Position unsichtbar sein.
        x = max(0, min(int(match[3]), sw - w))
        y = max(0, min(int(match[4]), sh - h))
        return f"{w}x{h}+{x}+{y}"

    def _bind_keys(self) -> None:
        key = self._shortcut
        self.bind("<Control-z>", key(self._undo_action))
        self.bind("<Control-y>", key(self._redo_action))
        self.bind("<Control-Shift-Z>", key(self._redo_action))
        self.bind("<Control-s>", key(self._save_pdf, True))
        self.bind("<Control-o>", key(self._open_files, True))
        self.bind("<Control-i>", key(self._insert_files, True))
        self.bind("<Control-n>", key(self._add_blank_page, True))
        self.bind("<F1>", lambda _e: self._show_help())
        self.bind("<F5>", key(self._scan, True))
        self.bind("<Control-plus>",  key(self._zoom_in))
        self.bind("<Control-KP_Add>", key(self._zoom_in))
        self.bind("<Control-minus>", key(self._zoom_out))
        self.bind("<Control-KP_Subtract>", key(self._zoom_out))
        self.bind("<Control-0>",     key(self._zoom_fit))
        self.bind("<Delete>",        key(self._delete_key))
        self.bind("<Prior>",         key(lambda: self._step_page(-1)))
        self.bind("<Next>",          key(lambda: self._step_page(1)))
        self.bind("<Escape>",        key(self._escape))

    def _delete_key(self) -> None:
        """Entf: ausgewähltes Bild löschen, sonst die Seite entfernen."""
        if self._cc.remove_selected():
            self._log("Objekt entfernt")
        else:
            self._remove_page()

    def _escape(self) -> None:
        """Esc: laufenden Vorgang abbrechen, sonst Werkzeug oder Auswahl aufheben."""
        if self.busy:
            self._cancel_job()
        elif self._cc.selected_object() is not None:
            self._cc._select(None)
            self._cc._render()
        elif self._current_tool is not None:
            self._set_tool(None)
        else:
            self._cc.reset_crop()

    # ── TTK-Stil ──────────────────────────────────────────────────────────────
    def _ttk_style(self):
        s = ttk.Style(self)
        s.theme_use("default")
        px = lambda value: round(value * self.ui_scale)

        # Progressbar, subtiler Apple-Stil
        s.configure("P.Horizontal.TProgressbar",
                    troughcolor=ACCENT, background=BLUE,
                    thickness=px(3), borderwidth=0)

        # Scrollbar, schmal und dezent
        s.configure("TScrollbar",
                    troughcolor=PANEL, background=ACCENT,
                    borderwidth=0, arrowsize=px(12),
                    relief="flat")
        s.map("TScrollbar", background=[("active", BORDER)])
        s.configure("TCombobox", arrowsize=px(14), padding=px(3))

        # Notebook, Apple Tab-Leiste
        s.configure("Dark.TNotebook",
                    background=PANEL, borderwidth=0,
                    tabmargins=[0, px(4), 0, 0])
        s.configure("Dark.TNotebook.Tab",
                    background=PANEL, foreground=SUB,
                    font=(UI_FONT, -px(15)),
                    padding=[px(8), px(8)], borderwidth=0)
        s.map("Dark.TNotebook.Tab",
              background=[("selected", CARD),  ("active", ACCENT)],
              foreground=[("selected", TEXT),   ("active", TEXT)])

    # ─────────────────────────────────────────────────────────────────────────
    # UI
    # ─────────────────────────────────────────────────────────────────────────
    def _build(self):
        hdr = tk.Frame(self, bg=PANEL, height=52)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        # Dünne Trennlinie unter dem Header
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")

        tk.Label(hdr, text="Scanner  ·  OCR  ·  PDF",
                 font=(UI_FONT, -22, "bold"), bg=PANEL, fg=TEXT
                 ).pack(side="left", padx=20, pady=10)
        self._dot = tk.Label(hdr, text="●", bg=PANEL, fg=GREEN,
                             font=(UI_FONT, -14))
        self._dot.pack(side="right", padx=8)
        self._dev_hdr = tk.Button(hdr, text="", command=lambda: self._tabs.select(2),
                                  font=(UI_FONT, -14), bg=PANEL, fg=SUB,
                                  relief="flat", cursor="hand2")
        self._dev_hdr.pack(side="right", padx=6)
        Tooltip(self._dev_hdr, "Aktiver Scanner. Klick zeigt die Geräteliste.")
        tk.Button(hdr, text="Hilfe", command=self._show_help, bg=PANEL, fg=LBLUE,
                  relief="flat", font=(UI_FONT, -14), cursor="hand2").pack(side="right", padx=6)

        sizes = tk.Frame(hdr, bg=PANEL)
        sizes.pack(side="right", padx=16)
        self._scale_label = tk.Label(sizes, text="Oberfläche", bg=PANEL, fg=TEXT, font=(UI_FONT, -14))
        self._scale_label.pack(side="left", padx=(0, 8))
        self._scale_combo = ttk.Combobox(sizes, textvariable=self._scale_choice, state="readonly",
            values=("Automatisch", "100 %", "125 %", "150 %", "175 %", "200 %", "225 %", "250 %"),
            width=13, font=(UI_FONT, -14))
        self._scale_combo.pack(side="left")
        self._scale_combo.bind("<<ComboboxSelected>>", self._set_ui_scale)

        self._build_statusbar()
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=8, pady=8)

        # ── PanedWindow: drei resizable Spalten ───────────────────────────────
        self._paned = tk.PanedWindow(body, orient="horizontal",
                                     sashwidth=6, sashrelief="flat",
                                     bg=BORDER, handlepad=20)
        self._paned.pack(fill="both", expand=True)

        left  = tk.Frame(self._paned, bg=BG)
        mid   = tk.Frame(self._paned, bg=BG)
        right = tk.Frame(self._paned, bg=BG)

        self._paned.add(left, minsize=340, width=370, stretch="never")
        self._paned.add(mid, minsize=480, stretch="always", padx=6)
        self._paned.add(right, minsize=140, width=165, stretch="never")

        self._build_left(left)
        self._build_mid(mid)
        self._build_right(right)

        # Sash-Positionen nach vollständigem Aufbau wiederherstellen
        saved = self.cfg.get("sash_positions", None)
        if self.cfg.get("layout_version") == 3 and saved and len(saved) >= 2:
            self.after(100, lambda: self._restore_sash(saved, self.cfg.get("layout_scale", 1.0)))

    # ── Hilfsmethoden ─────────────────────────────────────────────────────────
    def _card(self, p, title):
        # Abstand oben als separator statt LabelFrame-Rahmen
        tk.Frame(p, bg=BORDER, height=1).pack(fill="x", pady=(4, 0))
        f = tk.Frame(p, bg=CARD,
                     highlightbackground=BORDER, highlightthickness=0,
                     padx=10, pady=8)
        f.pack(fill="x", pady=(0, 6))
        tk.Label(f, text=title,
                 bg=CARD, fg=SUB,
                 font=(UI_FONT, -14, "bold"),
                 anchor="w").pack(fill="x", pady=(0, 4))
        return f

    def _slbl(self, p, t):
        tk.Label(p, text=t, bg=CARD, fg=SUB,
                 font=(UI_FONT, -14)
                 ).pack(anchor="w", pady=(5, 1))

    def _check(self, p, text, var, command=None):
        """Häkchen als Text: bleibt auch auf 4K gut erkennbar."""
        button = tk.Checkbutton(p, variable=var, indicatoron=False, bd=0,
                                bg=CARD, fg=TEXT, selectcolor=CARD, relief="flat",
                                offrelief="flat", activebackground=CARD, activeforeground=BLUE,
                                font=(UI_FONT, -14), cursor="hand2", highlightbackground=CARD,
                                anchor="w", justify="left", wraplength=310)
        show = lambda *_: button.config(text=("☑  " if var.get() else "☐  ") + text)
        var.trace_add("write", show)
        show()
        if command:
            button.config(command=command)
        button.pack(anchor="w", pady=(4, 0))
        return button

    def _radios(self, p, var, items):
        """Auswahl als Reihe gleich breiter Knöpfe, die gewählte Option ist blau."""
        f = tk.Frame(p, bg=CARD); f.pack(fill="x")
        for i, (lbl, val) in enumerate(items):
            tk.Radiobutton(f, text=lbl, variable=var, value=val, indicatoron=False,
                           bg=ACCENT, fg=TEXT, selectcolor=BLUE, bd=0,
                           relief="flat", offrelief="flat",
                           activebackground="#48484A", activeforeground=TEXT,
                           disabledforeground="#636366",
                           font=(UI_FONT, -14), cursor="hand2", pady=5
                           ).grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 3, 0))
        f.columnconfigure(tuple(range(len(items))), weight=1, uniform="wahl")
        return f

    def _button(self, p, text, command, fg=TEXT, bg=ACCENT, tip="", when=None, size=14, **kw):
        """Einheitlicher Knopf. when() sagt, ob er gerade etwas bewirken kann."""
        button = tk.Button(p, text=text, command=command, bg=bg, fg=fg, relief="flat",
                           font=(UI_FONT, -size, *kw.pop("style", ())), cursor="hand2",
                           **{"padx": 9, "pady": 6, **kw})
        if tip:
            Tooltip(button, tip)
        if when:
            self._controls.append((button, when))
        return button

    def _slider(self, p, title, var):
        row = tk.Frame(p, bg=CARD); row.pack(fill="x", pady=(5, 0))
        tk.Label(row, text=title, bg=CARD, fg=SUB, font=(UI_FONT, -14), width=10,
                 anchor="w").pack(side="left")
        value = tk.Label(row, bg=CARD, fg=LBLUE, font=(UI_FONT, -13), width=5, anchor="e")
        value.pack(side="right")
        tk.Scale(row, variable=var, from_=50, to=200, orient="horizontal", bg=CARD, fg=TEXT,
                 troughcolor=ACCENT, highlightthickness=0, bd=0, sliderlength=18, width=14,
                 showvalue=False).pack(side="left", fill="x", expand=True)
        show = lambda *_: value.config(text=f"{var.get()} %")
        var.trace_add("write", show)
        show()

    # ── Linke Spalte ──────────────────────────────────────────────────────────
    def _build_left(self, parent):
        idle  = lambda: not self.busy
        ready = lambda: not self.busy and bool(self.pages)
        self._action_buttons = []

        def group(title, side):
            box = tk.Frame(parent, bg=PANEL, padx=8, pady=6)
            box.pack(side=side, fill="x")
            box.columnconfigure((0, 1), weight=1, uniform="actions")
            tk.Label(box, text=title, bg=PANEL, fg=SUB, anchor="w",
                     font=(UI_FONT, -13, "bold")).grid(row=0, column=0, columnspan=2,
                                                       sticky="w", padx=4)
            return box

        def action(box, row, column, text, command, tip, when, span=1, **kw):
            button = self._button(box, text, command, tip=tip, when=when,
                                  style=("bold",), **kw)
            button.grid(row=row, column=column, columnspan=span, sticky="ew", padx=3, pady=3)
            self._action_buttons.append(button)
            if "bg" in kw:
                self._primary[button] = kw["bg"]
            return button

        add = group("Seiten hinzufügen", "top")
        self._scan_btn = action(add, 1, 0, "Seite scannen", self._scan,
                                "Scannt mit den Einstellungen im Tab „Scan“. Bei Einzug ADF oder "
                                "Duplex wird der ganze Stapel eingezogen. (F5)",
                                idle, span=2, bg=BLUE, size=16, pady=8)
        action(add, 2, 0, "Vorschau", self._do_preview,
               "Schneller Blick auf das Scannerglas. Ein gezogener Bereich gilt dann "
               "für die nächsten Scans.", idle)
        action(add, 2, 1, "Schnellscan", self._quick_scan,
               "Scannt und speichert sofort als PDF im Speicherordner, ohne Rückfrage.", idle)
        action(add, 3, 0, "Datei öffnen", self._open_files,
               "PDF oder Bilder zum Bearbeiten öffnen. (Strg+O)", idle)
        action(add, 3, 1, "Datei hinzufügen", self._insert_files,
               "PDF oder Bilder hinter der markierten Seite einfügen. (Strg+I)", idle)

        save = group("Speichern", "bottom")
        action(save, 1, 0, "PDF speichern", self._save_pdf,
               "Alle Seiten in ein PDF speichern. (Strg+S)", ready, span=2,
               bg="#1F7A3A", size=16, pady=8)
        action(save, 2, 0, "Als Bild", self._save_images,
               "Alle Seiten als PNG, JPEG oder TIFF speichern.", ready)
        action(save, 2, 1, "E-Rechnung", self._open_einvoice,
               "XRechnung oder ZUGFeRD im Browser erstellen, mit den Seiten als Vorlage.", idle)

        nb = self._tabs = ttk.Notebook(parent, style="Dark.TNotebook")
        nb.pack(fill="both", expand=True)
        inner = self._scroll_tab(nb, "Scan")
        file_inner = self._scroll_tab(nb, "Speichern")
        device_inner = self._scroll_tab(nb, "Scanner")

        # ── Gerät / Geräteliste ───────────────────────────────────────────────
        cg = self._card(device_inner, "Scanner auswählen")

        # Aktives Gerät, Anzeige
        af = tk.Frame(cg, bg=ACCENT,
                      highlightbackground=TEAL, highlightthickness=1)
        af.pack(fill="x", pady=(0, 8))
        tk.Label(af, text=" Aktiv:",
                 bg=ACCENT, fg=SUB,
                 font=(UI_FONT, -10, "bold")).pack(side="left", padx=(8, 0), pady=5)
        self._dev_lbl = tk.Label(af, text=self.device,
                                  bg=ACCENT, fg=TEAL,
                                  font=(UI_FONT, -12),
                                  wraplength=280, justify="left", anchor="w")
        self._dev_lbl.pack(side="left", padx=(4, 8), pady=5, fill="x", expand=True)
        self._dev_lbl.bind("<Configure>", lambda e: self._dev_lbl.config(wraplength=max(80, e.width)))

        # Geräteliste
        tk.Label(cg, text="Bekannte Scanner:", bg=CARD, fg=SUB,
                 font=(UI_FONT, -10, "bold")).pack(anchor="w", pady=(0, 2))
        lf2 = tk.Frame(cg, bg=ACCENT, highlightbackground=BORDER, highlightthickness=1)
        lf2.pack(fill="x")
        lf2_sb = ttk.Scrollbar(lf2, orient="vertical")
        lf2_sb.pack(side="right", fill="y")
        self._dev_list = tk.Listbox(
            lf2, bg=ACCENT, fg=TEXT,
            selectbackground=BLUE, selectforeground=BG,
            font=(UI_FONT, -12), relief="flat", bd=0,
            yscrollcommand=lf2_sb.set, activestyle="none",
            height=4, exportselection=False)
        lf2_sb.config(command=self._dev_list.yview)
        self._dev_list.pack(fill="x", expand=True, padx=3, pady=3)
        dev_x = ttk.Scrollbar(cg, orient="horizontal", command=self._dev_list.xview)
        dev_x.pack(fill="x")
        self._dev_list.config(xscrollcommand=dev_x.set)
        self._dev_list.bind("<Double-Button-1>",
                            lambda _e: self._activate_selected_device())

        # Aktions-Buttons unter der Liste
        dbf = tk.Frame(cg, bg=CARD); dbf.pack(fill="x", pady=(4, 0))
        bkd = dict(relief="flat", font=(UI_FONT, -12, "bold"),
                   cursor="hand2", pady=4)
        tk.Button(dbf, text="✓  Verwenden",
                  command=self._activate_selected_device,
                  bg=BLUE, fg=BG, **bkd
                  ).pack(side="left", fill="x", expand=True, padx=(0, 2))
        tk.Button(dbf, text="✕  Entfernen",
                  command=self._remove_selected_device,
                  bg=ACCENT, fg=RED, **bkd
                  ).pack(side="left", fill="x", expand=True, padx=(2, 0))

        tk.Button(cg, text="Scanner suchen / hinzufügen",
                  command=self._open_scanner_search,
                  bg=ACCENT, fg=BLUE, relief="flat",
                  font=(UI_FONT, -14, "bold"), cursor="hand2", pady=6
                  ).pack(fill="x", pady=(6, 0))

        # ── Scan-Einstellungen ────────────────────────────────────────────────
        c = self._card(inner, "Scan-Einstellungen")
        self._slbl(c, "Auflösung (dpi):")
        self.dpi_var = tk.StringVar()
        self._radios(c, self.dpi_var, [("150","150"),("200","200"),("300","300"),("600","600")])
        self._slbl(c, "Farbmodus:")
        self.color_var = tk.StringVar()
        self._radios(c, self.color_var, [("Farbe","Color"),("Grau","Gray"),("S/W","Lineart")])
        self._slbl(c, "Papierquelle:")
        self.source_var = tk.StringVar()
        self._source_row = self._radios(c, self.source_var, [("Flachbett","Flatbed"),("Einzug","ADF"),("Beidseitig","ADF Duplex")])
        self.source_var.trace_add("write", lambda *_: self._scan_btn.config(
            text="Stapel scannen" if self.source_var.get().startswith("ADF") else "Seite scannen"))

        self.skip_blank_var = tk.BooleanVar(value=False)
        self._check(c, "Leere Seiten beim Einzug weglassen", self.skip_blank_var)

        # Scanbereich: ganze A4-Seite oder die Auswahl aus der Vorschau
        tk.Frame(c, bg=BORDER, height=1).pack(fill="x", pady=(8,4))
        fmtf = tk.Frame(c, bg=CARD); fmtf.pack(fill="x")
        tk.Label(fmtf, text="Scanbereich:", bg=CARD, fg=SUB, font=(UI_FONT, -12)).pack(side="left")
        self._area_btn = tk.Button(fmtf, text="Ganze Seite", command=self._reset_scan_area,
                                   bg=ACCENT, fg=YELLOW, relief="flat",
                                   font=(UI_FONT, -12), cursor="hand2")
        self._area_lbl = tk.Label(c, text="", bg=CARD, fg=GREEN, anchor="w",
                                  justify="left", font=(UI_FONT, -12, "bold"))
        self._area_lbl.pack(fill="x")

        self._slbl(c, "Sprache der Texterkennung:")
        self.lang_var = tk.StringVar()
        self.lang_var.trace_add("write", lambda *_: self._sync_invoice_context())
        self._radios(c, self.lang_var, [("Deutsch","deu"),("Englisch","eng"),("Beides","deu+eng")])

        # ── Seitenzahl begrenzen ──────────────────────────────────────────────
        self._multi_var = tk.BooleanVar(value=False)
        self._check(c, "Seitenzahl begrenzen", self._multi_var, self._toggle_multi)
        self._multi_body = tk.Frame(c, bg=CARD)
        self._multi_n = tk.IntVar(value=2)
        tk.Label(self._multi_body, text="Höchstens", bg=CARD, fg=SUB,
                 font=(UI_FONT, -14)).pack(side="left")
        tk.Spinbox(self._multi_body, from_=1, to=99, textvariable=self._multi_n, width=4,
                   bg=ACCENT, fg=TEXT, insertbackground=BLUE,
                   buttonbackground=ACCENT, font=(UI_FONT, -15), relief="flat"
                   ).pack(side="left", padx=6)
        tk.Label(self._multi_body, text="Seiten im Dokument", bg=CARD, fg=SUB,
                 font=(UI_FONT, -14)).pack(side="left")
        self._multi_hint = tk.Label(c, text="", bg=CARD, fg=YELLOW, anchor="w", justify="left",
                                     font=(UI_FONT, -12), wraplength=300)
        self._multi_hint.pack(fill="x")
        self._multi_n.trace_add("write", lambda *_: self._upd_limit_hint())

        # ── Helligkeit und Kontrast ───────────────────────────────────────────
        c2 = self._card(inner, "Helligkeit und Kontrast")
        self.br_var = tk.IntVar(value=100)
        self.co_var = tk.IntVar(value=100)
        self._slider(c2, "Helligkeit", self.br_var)
        self._slider(c2, "Kontrast", self.co_var)
        self.enhance_var = tk.BooleanVar(value=False)
        self._check(c2, "Automatisch verbessern (Kontrast, Schärfe)", self.enhance_var)
        tk.Label(c2, text="Gilt für neue Scans. Eine vorhandene Seite ändert der linke Knopf.",
                 bg=CARD, fg=SUB, font=(UI_FONT, -12), anchor="w", justify="left",
                 wraplength=300).pack(fill="x", pady=(4, 4))
        row = tk.Frame(c2, bg=CARD); row.pack(fill="x")
        self._button(row, "Auf Seite anwenden", self._correct_page, fg=LBLUE,
                     tip="Wendet die Regler einmal auf die angezeigte Seite an. Strg+Z nimmt es zurück.",
                     when=lambda: not self.busy and self._is_page_active()
                     ).pack(side="left", fill="x", expand=True, padx=(0, 3))
        self._button(row, "Regler zurücksetzen", self._reset_correction, fg=SUB
                     ).pack(side="left", fill="x", expand=True, padx=(3, 0))

        # ── Dateiname & Datum ─────────────────────────────────────────────────
        c3 = self._card(file_inner, "Dateiname und Ort")
        df = tk.Frame(c3, bg=CARD); df.pack(fill="x", pady=(2,6))
        self._date_lbl = tk.Label(df, text=self.scan_date.strftime("%d.%m.%Y"),
                                  bg=ACCENT, fg=YELLOW,
                                  font=(UI_FONT, -15, "bold"), width=11, relief="flat", pady=4)
        self._date_lbl.pack(side="left", padx=(0,5))
        tk.Button(df, text="Datum …", command=self._pick_date,
                  bg=ACCENT, fg=YELLOW, relief="flat",
                  font=(UI_FONT, -15), cursor="hand2", pady=3).pack(side="left")
        tk.Button(df, text="Heute", command=self._set_today,
                  bg=CARD, fg=SUB, relief="flat",
                  font=(UI_FONT, -12), cursor="hand2").pack(side="left", padx=(6,0))

        self._slbl(c3, "Dateiname:")
        self.pfx_var = tk.StringVar()
        tk.Entry(c3, textvariable=self.pfx_var, bg=ACCENT, fg=TEXT,
                 insertbackground=BLUE, font=(UI_FONT, -15), relief="flat", bd=0
                 ).pack(fill="x", ipady=4)

        self._slbl(c3, "Speicherordner:")
        sf = tk.Frame(c3, bg=CARD); sf.pack(fill="x", pady=(2,0))
        self.dir_var = tk.StringVar(value=str(Path.home()))
        tk.Entry(sf, textvariable=self.dir_var, bg=ACCENT, fg=LBLUE,
                 font=(UI_FONT, -12), relief="flat", bd=0
                 ).pack(side="left", fill="x", expand=True, ipady=3)
        tk.Button(sf, text="Wählen …", command=self._pick_dir, bg=ACCENT, fg=TEXT,
                  relief="flat", font=(UI_FONT, -13), cursor="hand2"
                  ).pack(side="left", padx=(4,0))

        self._fn_lbl = tk.Label(c3, text="", bg=CARD, fg=LBLUE,
                                font=(UI_FONT, -12), wraplength=280)
        self._fn_lbl.pack(fill="x", pady=(6,0))
        self._fn_lbl.config(justify="left", anchor="w")
        self._fn_lbl.bind("<Configure>", lambda e: self._fn_lbl.config(wraplength=max(100, e.width)))
        self.pfx_var.trace_add("write", lambda *_: self._upd_fn())
        self.dir_var.trace_add("write", lambda *_: self._upd_fn())

        # ── PDF-Ausgabe ───────────────────────────────────────────────────────
        c4 = self._card(file_inner, "PDF")
        self.ocr_var = tk.BooleanVar(value=True)
        self._check(c4, "Text erkennen (PDF wird durchsuchbar)", self.ocr_var)
        self.txt_var = tk.BooleanVar(value=False)
        txt = self._check(c4, "Erkannten Text zusätzlich als .txt speichern", self.txt_var)
        self.ocr_var.trace_add("write", lambda *_: txt.config(
            state="normal" if self.ocr_var.get() else "disabled"))
        self._slbl(c4, "Dateigröße:")
        self.quality_var = tk.StringVar(value="original")
        self._radios(c4, self.quality_var, PDF_QUALITIES)
        tk.Label(c4, text="Original ist verlustfrei. Hoch: 300 dpi, Mittel: 150 dpi, "
                          "Klein: 72 dpi, nur zum Lesen am Bildschirm.",
                 bg=CARD, fg=SUB, font=(UI_FONT, -12), anchor="w", justify="left",
                 wraplength=300).pack(fill="x", pady=(2, 4))
        self.clear_var = tk.BooleanVar(value=False)
        self._check(c4, "Seiten nach dem Speichern entfernen", self.clear_var)

        tab_meta = tk.Frame(nb, bg=BG)
        nb.add(tab_meta, text="PDF-Infos")
        self._build_meta_tab(tab_meta)

    def _scroll_tab(self, notebook, title):
        tab = tk.Frame(notebook, bg=BG)
        notebook.add(tab, text=title)
        return self._scroll_content(tab)

    def _scroll_content(self, parent):
        cv = tk.Canvas(parent, bg=BG, bd=0, highlightthickness=0)
        sb = ttk.Scrollbar(parent, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        cv.pack(fill="both", expand=True)
        inner = tk.Frame(cv, bg=BG)
        window = cv.create_window((0, 0), window=inner, anchor="nw")
        cv.bind("<Configure>", lambda e: cv.itemconfigure(window, width=e.width))
        inner.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        def wheel(event):
            widget = event.widget
            while widget is not None:
                if widget == inner or widget == cv:
                    delta = -1 if event.num == 4 else 1 if event.num == 5 else (-1 if event.delta > 0 else 1)
                    cv.yview_scroll(delta, "units")
                    return
                widget = getattr(widget, "master", None)
        for sequence in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.bind(sequence, wheel, add="+")
        return inner

    def _open_einvoice(self):
        if self.busy:
            return
        self._cc.commit_text()
        try:
            prefill = self._ask_invoice_start() if self.pages else ""
            if prefill is None: return
            self._invoice_prefill = prefill
            from einvoice_bridge import InvoiceBridge
            if not hasattr(self, "_invoice_bridge"):
                self._invoice_bridge = InvoiceBridge()
            self._sync_invoice_context()
            self._invoice_bridge.open()
            self._log("E-Rechnung: Invoice Kit im Browser geöffnet. Exporte werden lokal geprüft.")
        except Exception as exc:
            messagebox.showerror("E-Rechnung", str(exc))

    def _sync_invoice_context(self):
        if hasattr(self, "_invoice_bridge"):
            self._invoice_bridge.set_context(self.pages, self._save_dir(), self.lang_var.get(),
                                             render=self._render_for_invoice,
                                             prefill=getattr(self, "_invoice_prefill", ""))

    def _ask_invoice_start(self) -> "str | None":
        """Womit die E-Rechnung beginnt. None bei Abbruch."""
        dlg = tk.Toplevel(self)
        dlg.title("E-Rechnung")
        dlg.configure(bg=PANEL)
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.choice = None

        def choose(value):
            dlg.choice = value
            dlg.destroy()
        tk.Label(dlg, text="Womit möchtest du beginnen?", bg=PANEL, fg=TEXT,
                 font=(UI_FONT, -17, "bold")).pack(anchor="w", padx=22, pady=(18, 8))
        first = None
        for value, title, text, color in (
                ("own", "Eigene Rechnung aus dem Scan",
                 "Du hast sie ausgestellt. Die gelesenen Daten werden in das Formular übernommen.", BLUE),
                ("received", "Erhaltene Rechnung aus dem Scan",
                 "Ein anderer hat sie ausgestellt. Es entsteht eine digitale Abschrift mit Hinweis. "
                 "Sie ersetzt das Original nicht, bitte beides aufbewahren.", ACCENT),
                ("", "Leeres Formular", "Der Scan steht nur als Vorlage daneben.", ACCENT)):
            button = tk.Button(dlg, text=title, bg=color, fg=TEXT, relief="flat", cursor="hand2",
                               font=(UI_FONT, -15, "bold"), pady=8, padx=14, anchor="w",
                               command=lambda v=value: choose(v))
            button.pack(fill="x", padx=22, pady=(8, 2))
            tk.Label(dlg, text=text, bg=PANEL, fg=SUB, font=(UI_FONT, -13), wraplength=520,
                     justify="left").pack(anchor="w", padx=24)
            first = first or button
        tk.Button(dlg, text="Abbrechen", bg=PANEL, fg=SUB, relief="flat", cursor="hand2",
                  font=(UI_FONT, -14), command=dlg.destroy).pack(anchor="e", padx=18, pady=(8, 14))
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        scale_dialog(dlg)
        self._center(dlg)
        first.focus_set()
        try:
            dlg.grab_set()
        except tk.TclError:
            pass
        dlg.wait_window()
        return dlg.choice

    def _render_for_invoice(self, path: str) -> str:
        """Seite so, wie sie im PDF erscheint. Läuft im Thread der E-Rechnung."""
        return self._bake_annotations(path, copy.deepcopy(self._annotations.get(path, [])))

    # ── Metadaten-Tab ─────────────────────────────────────────────────────────
    def _build_meta_tab(self, parent):
        """Baut den PDF-Metadaten-Tab auf."""

        inner = self._scroll_content(parent)
        cd = self._card(inner, "Angaben im PDF")
        self.meta_auto_var = tk.BooleanVar(value=True)
        self._check(cd, "Leere Felder automatisch füllen", self.meta_auto_var)
        tk.Label(cd, text="Titel, Betreff und Stichwörter entstehen dann für jedes PDF neu aus "
                          "Dateiname, Datum und erkanntem Text. Was du hier einträgst, hat "
                          "Vorrang und gilt für jedes PDF. Eigene Stichwörter kommen dazu.",
                 bg=CARD, fg=SUB, font=(UI_FONT, -12),
                 anchor="w", justify="left", wraplength=300).pack(fill="x")

        def field(parent, label, attr):
            self._slbl(parent, label)
            var = tk.StringVar()
            setattr(self, attr, var)
            tk.Entry(parent, textvariable=var, bg=ACCENT, fg=TEXT, insertbackground=BLUE,
                     font=(UI_FONT, -15), relief="flat", bd=0).pack(fill="x", ipady=4)

        field(cd, "Titel", "meta_title_var")
        field(cd, "Betreff", "meta_subject_var")
        field(cd, "Verfasser", "meta_author_var")
        field(cd, "Eigene Stichwörter, mit ; getrennt", "meta_keywords_var")
        self._slbl(cd, "Erstellungsdatum")
        self._meta_date_lbl = tk.Label(cd, text=self._creation_date_display(), bg=CARD,
                                       fg=YELLOW, font=(UI_FONT, -14, "bold"), anchor="w")
        self._meta_date_lbl.pack(fill="x")
        tk.Label(cd, text="Kommt vom Datum im Tab „Speichern“.", bg=CARD, fg=SUB,
                 font=(UI_FONT, -12), anchor="w").pack(fill="x")
        self._button(cd, "Felder leeren", self._clear_meta, fg=SUB).pack(anchor="w", pady=(8, 2))
        self._button(cd, "Vorhandenes PDF …", self._edit_pdf_info, fg=LBLUE,
                     tip="Angaben eines fertigen PDFs ansehen, vorschlagen lassen und ändern."
                     ).pack(anchor="w", pady=2)
        self._meta_saved_lbl = tk.Label(cd, text="", bg=CARD, fg=GREEN, font=(UI_FONT, -12))
        self._meta_saved_lbl.pack(anchor="w")

        # Selten gebraucht, deshalb erst auf Wunsch sichtbar
        self._meta_more = tk.BooleanVar(value=False)
        self._check(cd, "Technische Angaben zeigen", self._meta_more, self._toggle_meta)
        ct = self._meta_tech = tk.Frame(cd, bg=CARD)
        field(ct, "Erstellendes Programm (Creator)", "meta_creator_var")
        field(ct, "PDF-Erzeuger (Producer)", "meta_producer_var")
        self._slbl(ct, "Überfüllung für den Druck (Trapped)")
        self.meta_trapped_var = tk.StringVar(value="Unknown")
        self._radios(ct, self.meta_trapped_var,
                     [("Unbekannt", "Unknown"), ("Ja", "True"), ("Nein", "False")])

        # Auto-Save: bei jeder Änderung eines Metadaten-Felds wird die Konfig
        # geschrieben, ohne Blockierung des UI (after(0, ...))
        for _attr in ("meta_title_var", "meta_subject_var", "meta_author_var",
                      "meta_keywords_var", "meta_producer_var", "meta_creator_var",
                      "meta_trapped_var", "meta_auto_var"):
            getattr(self, _attr).trace_add(
                "write", self._schedule_meta_save)

    def _schedule_meta_save(self, *_):
        if self._config_loading:
            return
        if self._meta_save_job is not None:
            self.after_cancel(self._meta_save_job)
        self._meta_save_job = self.after(200, self._autosave_meta)

    def _creation_date_display(self):
        """Lesbare Darstellung des Erstellungsdatums für den Metadaten-Tab."""
        return self.scan_date.strftime("%d.%m.%Y")

    def _upd_creation_date_lbl(self):
        """Aktualisiert das Anzeige-Label, wenn scan_date geändert wird."""
        try:
            self._meta_date_lbl.config(text=self._creation_date_display())
        except AttributeError:
            pass   # Label noch nicht gebaut (früher Aufruf beim Init)

    def _clear_meta(self):
        for key in ("title", "subject", "author", "keywords"):
            getattr(self, f"meta_{key}_var").set("")

    def _edit_pdf_info(self, path: str = "") -> None:
        """Angaben eines fertigen PDFs bearbeiten."""
        if not path:
            path = next(iter(self._ask_files("PDF wählen", "Angaben zeigen")), "")
            if not path: return
        try:
            info = read_pdf_info(path)
        except Exception as e:
            messagebox.showwarning("PDF nicht lesbar", f"{os.path.basename(path)}\n\n{e}")
            return
        self._center(PdfInfoDialog(self, path, info))

    def _toggle_meta(self):
        if self._meta_more.get(): self._meta_tech.pack(fill="x")
        else:                     self._meta_tech.pack_forget()

    def _autosave_meta(self) -> None:
        """Stilles Auto-Speichern bei Änderungen (via trace)."""
        self._meta_save_job = None
        try:
            save_config(self._collect())
            self._meta_saved_lbl.config(
                text=f"✓  Gespeichert  {datetime.now().strftime('%H:%M:%S')}")
        except OSError as e:
            print(f"Auto-save fehlgeschlagen: {e}")

    # ── Mittelspalte ──────────────────────────────────────────────────────────
    def _build_mid(self, parent):
        page  = lambda: not self.busy and self._is_page_active()
        shown = lambda: self._cc.has_image()

        # ── Leiste 1: Ansicht und Seite ───────────────────────────────────────
        bar = self._bar = FlowBar(parent, bg=PANEL)
        bar.pack(fill="x", pady=(0, 2))
        flat = dict(bg=PANEL)
        for text, command, tip, when in [
            ("↩ Rückgängig", self._undo_action, "Letzten Schritt zurücknehmen, auch "
             "entfernte Seiten. (Strg+Z)",
             lambda: not self.busy and bool(self._cc.history.undo or self._removed)),
            ("↪", self._redo_action, "Schritt wiederholen. (Strg+Y)",
             lambda: not self.busy and bool(self._cc.history.redo)),
            ("−", self._zoom_out, "Verkleinern. (Strg+Minus oder Mausrad)", shown),
            ("+", self._zoom_in, "Vergrößern. (Strg+Plus oder Mausrad)", shown),
            ("Einpassen", self._zoom_fit, "Ganze Seite zeigen. (Strg+0)", shown),
            ("↺ Links", lambda: self._rotate(-90), "90° gegen den Uhrzeigersinn drehen.",
             lambda: shown() and not self.busy),
            ("↻ Rechts", lambda: self._rotate(90), "90° im Uhrzeigersinn drehen.",
             lambda: shown() and not self.busy),
            ("Gerade richten", self._deskew, "Erkennt schief eingezogene Seiten an den "
             "Textzeilen und richtet sie aus (bis 5°).", page),
            ("Rand erkennen", self._auto_crop, "Wählt den Inhalt ohne leeren Rand aus. "
             "Danach auf „Zuschneiden“ klicken.", lambda: shown() and not self.busy),
        ]:
            bar.add(self._button(bar, text, command, tip=tip, when=when, **flat))

        # ── Leiste 2: Werkzeuge ───────────────────────────────────────────────
        tools = self._tool_bar = FlowBar(parent, bg=PANEL)
        tools.pack(fill="x", pady=(0, 2))
        for key, text, color, tip in [
            (None, "Auswahl", TEXT, "Bereich ziehen: auf einer Seite zum Zuschneiden, "
             "auf der Vorschau als Scanbereich."),
            ("object", "Bearbeiten", YELLOW, "Vorhandene Texte, Bilder und Flächen anklicken, "
             "verschieben, ändern oder mit Entf löschen."),
            ("text", "Text", LBLUE, "Auf die Seite klicken und schreiben."),
            ("highlight", "Markieren", YELLOW, "Textmarker: Bereich ziehen."),
            ("redact", "Schwärzen", RED, "Bereich ziehen. Im gespeicherten PDF ist der "
             "Inhalt darunter wirklich entfernt."),
            ("erase", "Radieren", TEXT, "Bereich ziehen, er wird weiß überdeckt."),
        ]:
            button = self._button(tools, text, lambda k=key: self._set_tool(k), fg=color,
                                  tip=tip, when=page if key else None, **flat)
            self._tool_btns[key] = tools.add(button)
        tools.add(self._button(tools, "Bild einfügen …", self._insert_image, fg=GREEN,
                               tip="Unterschrift, Stempel oder Logo auf die Seite legen.",
                               when=page, **flat))

        # ── Leiste 3: passend zum Werkzeug ────────────────────────────────────
        ctx = self._ctx = tk.Frame(parent, bg=CARD, height=40)
        ctx.pack(fill="x", pady=(0, 3)); ctx.pack_propagate(False)

        self._cut_frame = tk.Frame(ctx, bg=CARD)        # nur bei gewähltem Ausschnitt
        self._cut_btn = self._button(self._cut_frame, "✂ Zuschneiden", self._apply_crop,
                                     fg="#1C1C1E", bg=CROP_C, style=("bold",), pady=3)
        self._cut_btn.pack(side="left", padx=(6, 3), pady=4)
        self._crop_clear = self._button(ctx, "Auswahl aufheben", self._reset_crop, pady=3)

        def colors(box, var, values, command):
            for value in values:
                tk.Radiobutton(box, text="●", variable=var, value=value, fg=value, bg=CARD,
                               activebackground=CARD, activeforeground=value,
                               selectcolor="#636366", indicatoron=False, relief="flat",
                               offrelief="flat", bd=0, font=(UI_FONT, -18), cursor="hand2",
                               width=2, command=command).pack(side="left", padx=1)

        self._text_opts = tk.Frame(ctx, bg=CARD)
        tk.Label(self._text_opts, text="Größe", bg=CARD, fg=SUB,
                 font=(UI_FONT, -13)).pack(side="left", padx=(8, 4))
        self._txt_size_var = tk.IntVar(value=16)
        tk.Spinbox(self._text_opts, values=(8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 48, 64),
                   textvariable=self._txt_size_var, width=3, bg=ACCENT, fg=TEXT,
                   buttonbackground=ACCENT, font=(UI_FONT, -14), relief="flat", bd=0,
                   command=self._update_text_props).pack(side="left", padx=(0, 6))
        # Tk setzt die Variable beim Anlegen auf den ersten Listenwert (8).
        self._txt_size_var.set(16)
        self._txt_size_var.trace_add("write", lambda *_: self._update_text_props())
        self._txt_color_var = tk.StringVar(value="#000000")
        colors(self._text_opts, self._txt_color_var,
               ("#000000", "#FF453A", "#0A84FF", "#30D158", "#FFFFFF"), self._update_text_props)

        self._hl_opts = tk.Frame(ctx, bg=CARD)
        tk.Label(self._hl_opts, text="Farbe", bg=CARD, fg=SUB,
                 font=(UI_FONT, -13)).pack(side="left", padx=(8, 4))
        self._hl_color_var = tk.StringVar(value="#FFD60A")
        colors(self._hl_opts, self._hl_color_var,
               ("#FFD60A", "#30D158", "#0A84FF", "#FF2D55"),
               lambda: self._set_hl_color(self._hl_color_var.get()))

        self._del_btn = self._button(ctx, "Löschen", self._delete_object, fg=RED, pady=3)
        self._crop_info = tk.Label(ctx, text="", bg=CARD, fg=SUB, font=(UI_FONT, -13),
                                   anchor="w", justify="left")
        self._crop_info.bind("<Configure>", lambda e: self._crop_info.config(
            wraplength=max(80, e.width - 4)))

        # ── Vorschau ──────────────────────────────────────────────────────────
        pf = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        pf.pack(fill="both", expand=True)
        self._cc = CropCanvas(pf, on_change=self._crop_changed, on_edit=self._annotations_changed,
                              on_select=self._object_selected,
                              bg="#080814", bd=0, highlightthickness=0, cursor="crosshair")
        self._cc.pack(fill="both", expand=True, padx=3, pady=3)

        # ── Protokoll, über die Statuszeile einblendbar ───────────────────────
        lf = self._log_frame = tk.Frame(parent, bg=CARD, height=130)
        lf.pack_propagate(False)
        self._log_t = tk.Text(lf, bg=CARD, fg=TEXT, font=(UI_FONT, -12),
                              relief="flat", wrap="word", state="disabled")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self._log_t.yview)
        self._log_t.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._log_t.pack(fill="both", expand=True, padx=4, pady=4)
        self._log_t.tag_config("ok",   foreground=GREEN)
        self._log_t.tag_config("err",  foreground=RED)
        self._log_t.tag_config("warn", foreground=YELLOW)
        if self._log_open:
            lf.pack(side="bottom", fill="x", pady=(4, 0), before=pf)
        self._preview_frame = pf

    # ── Zustand der Bedienelemente ────────────────────────────────────────────
    def _upd_controls(self) -> None:
        """Nur anbieten, was gerade etwas bewirkt."""
        for button, when in self._controls:
            state = "normal" if when() else "disabled"
            if str(button.cget("state")) != state:
                button.config(state=state)
                if button in self._primary:     # farbige Fläche nur, wenn nutzbar
                    button.config(bg=self._primary[button] if state == "normal" else ACCENT)
        self._upd_context()

    def _upd_context(self) -> None:
        """Dritte Leiste an Werkzeug und Auswahl anpassen."""
        tool, text = self._current_tool, self._cc.text_props()
        crop = tool is None and self._cc.has_crop()
        hint, color = "", SUB
        if crop:
            size = self._cc.crop_size_mm()
            label = "Ausschnitt" if self._is_page_active() else "Scanbereich für die nächsten Scans"
            hint = f"{label}: {size[0]:.0f} × {size[1]:.0f} mm" if size else label
            color = YELLOW
        elif not self._cc.has_image():
            hint = "Scanne eine Seite oder öffne eine Datei."
        elif tool is None:
            hint = ("Bereich ziehen, um die Seite zuzuschneiden." if self._is_page_active()
                    else "Bereich ziehen, um nur diesen Teil zu scannen.")
        else:
            hint = {"text": "Klicken und schreiben. Enter übernimmt, Umschalt+Enter: neue Zeile.",
                    "highlight": "Bereich ziehen.",
                    "redact": "Bereich ziehen. Der Inhalt fehlt danach im gespeicherten PDF.",
                    "erase": "Bereich ziehen, er wird weiß.",
                    "object": "Text, Bild oder Fläche anklicken."}[tool]
            if tool == "object" and self._cc.selected_object() is not None:
                hint = ("Ziehen verschiebt, Doppelklick ändert den Text." if text
                        else "Ziehen verschiebt, die Ecken ändern die Größe.")
        for widget in (self._cut_frame, self._crop_clear, self._text_opts, self._hl_opts,
                       self._del_btn, self._crop_info):
            widget.pack_forget()
        if crop:
            if self._is_page_active():
                self._cut_frame.pack(side="left")
            self._crop_clear.pack(side="left", padx=4)
        if tool == "text" or text:
            self._text_opts.pack(side="left")
        if tool == "highlight":
            self._hl_opts.pack(side="left")
        if self._cc.selected_object() is not None:
            self._del_btn.pack(side="left", padx=6)
        self._crop_info.config(text=hint, fg=color)
        self._crop_info.pack(side="left", fill="x", expand=True, padx=8)

    def _object_selected(self) -> None:
        """Größe und Farbe des ausgewählten Textes in die Leiste übernehmen."""
        props = self._cc.text_props()
        if props:
            size, color = props
            self._syncing = True
            try:
                self._txt_size_var.set(size)
                self._txt_color_var.set(color)
            finally:
                self._syncing = False
            self._cc.set_text_props(size, color)
        self._upd_context()

    def _delete_object(self) -> None:
        if self._cc.remove_selected():
            self._log("Objekt entfernt")

    def _reset_correction(self) -> None:
        self.br_var.set(100); self.co_var.set(100); self.enhance_var.set(False)

    def _toggle_log(self) -> None:
        self._log_open = not self._log_open
        if self._log_open:
            self._log_frame.pack(side="bottom", fill="x", pady=(4, 0), before=self._preview_frame)
            self._log_t.see("end")
        else:
            self._log_frame.pack_forget()

    def _page_menu(self, idx: int, event) -> None:
        """Rechtsklick auf eine Seite in der Seitenleiste."""
        menu = tk.Menu(self, tearoff=False, bg=CARD, fg=TEXT, activebackground=BLUE,
                       activeforeground=TEXT, disabledforeground="#636366",
                       font=canvas_font(self, 14), bd=0)
        state = "disabled" if self.busy else "normal"
        last = len(self.pages) - 1
        for label, command, usable in [
            ("Nach links drehen", lambda: self._rotate(-90), True),
            ("Nach rechts drehen", lambda: self._rotate(90), True),
            ("Um 180° drehen", lambda: self._rotate(180), True),
            (None, None, True),
            ("Leere Seite dahinter einfügen", self._add_blank_page, True),
            ("An den Anfang", lambda: self._move_page_to(idx, 0), idx > 0),
            ("Ans Ende", lambda: self._move_page_to(idx, last), idx < last),
            (None, None, True),
            ("Nur diese Seite als PDF …", lambda: self._save_pdf(only=idx), True),
            ("Nur diese Seite als Bild …", lambda: self._save_images(only=idx), True),
            (None, None, True),
            ("Seite entfernen", self._remove_page, True),
        ]:
            if label is None: menu.add_separator()
            else: menu.add_command(label=label, command=command,
                                   state=state if usable else "disabled")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _show_help(self) -> None:
        dlg = tk.Toplevel(self)
        dlg.title("Hilfe")
        dlg.configure(bg=PANEL)
        dlg.transient(self)
        dlg.resizable(False, False)
        tk.Label(dlg, text="So geht’s", bg=PANEL, fg=TEXT, font=(UI_FONT, -18, "bold")
                 ).pack(anchor="w", padx=20, pady=(16, 6))
        tk.Label(dlg, justify="left", bg=PANEL, fg=TEXT, font=(UI_FONT, -14), wraplength=520,
                 text="1.  Links Seiten scannen oder eine Datei öffnen.\n"
                      "2.  In der Mitte zuschneiden, beschriften, markieren oder schwärzen.\n"
                      "3.  Rechts die Reihenfolge ändern: Seiten mit der Maus ziehen, "
                      "Rechtsklick zeigt mehr.\n"
                      "4.  Links unten als PDF oder Bild speichern.").pack(anchor="w", padx=20)
        keys = tk.Frame(dlg, bg=PANEL); keys.pack(anchor="w", padx=20, pady=12)
        for i, (key, text) in enumerate([
            ("F5", "Scannen"), ("Strg+O", "Datei öffnen"), ("Strg+I", "Datei hinzufügen"),
            ("Strg+N", "Leere Seite einfügen"),
            ("Strg+S", "PDF speichern"), ("Strg+Z, Strg+Y", "Rückgängig, wiederholen"),
            ("Bild auf, Bild ab", "Seite wechseln"),
            ("Entf", "Ausgewähltes Objekt löschen, sonst die Seite entfernen"),
            ("Esc", "Vorgang abbrechen, Auswahl oder Werkzeug aufheben"),
            ("Mausrad", "Zoom an der Mausposition"),
            ("Rechte Maustaste ziehen", "Vergrößerte Seite verschieben")]):
            tk.Label(keys, text=key, bg=PANEL, fg=LBLUE, font=(UI_FONT, -14, "bold")
                     ).grid(row=i, column=0, sticky="w", padx=(0, 18), pady=1)
            tk.Label(keys, text=text, bg=PANEL, fg=TEXT, font=(UI_FONT, -14)
                     ).grid(row=i, column=1, sticky="w", pady=1)
        ok = self._button(dlg, "Schließen", dlg.destroy, bg=BLUE)
        ok.pack(pady=(0, 16))
        support = tk.Label(dlg, text="Projekt unterstützen", bg=PANEL, fg=SUB, cursor="hand2",
                           font=(UI_FONT, -12, "underline"))
        support.pack(anchor="e", padx=20, pady=(0, 10))
        support.bind("<Button-1>", lambda _e: webbrowser.open("https://github.com/sponsors/ghostfanman"))
        for key in ("<Escape>", "<Return>", "<F1>"):
            dlg.bind(key, lambda _e: dlg.destroy())
        scale_dialog(dlg)
        self._center(dlg)
        ok.focus_set()

    def _center(self, dlg) -> None:
        dlg.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width()  - dlg.winfo_reqwidth())  // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_reqheight()) // 2
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")

    # ── Rechts: Thumbnails ────────────────────────────────────────────────────
    def _build_right(self, parent):
        tk.Label(parent, text="Seiten", bg=BG, fg=SUB,
                 font=(UI_FONT, -13, "bold")).pack(pady=(4,2))
        footer = tk.Frame(parent, bg=PANEL, padx=6, pady=6)
        footer.pack(side="bottom", fill="x")
        self._pages_lbl = tk.Label(footer, text="Keine Seiten", bg=PANEL, fg=SUB,
                                   font=(UI_FONT, -12), justify="left", wraplength=145)
        self._pages_lbl.pack(fill="x", pady=6)
        self._pages_lbl.bind("<Configure>", lambda e: self._pages_lbl.config(wraplength=max(80, e.width)))
        page = lambda: not self.busy and self._is_page_active()
        move = tk.Frame(footer, bg=PANEL); move.pack(fill="x", pady=2)
        self._button(move, "▲", lambda: self._move_page(-1), pady=4, padx=2,
                     tip="Seite nach oben. Oder mit der Maus ziehen.",
                     when=lambda: page() and self._active_idx > 0
                     ).pack(side="left", fill="x", expand=True, padx=(0, 2))
        self._button(move, "▼", lambda: self._move_page(1), pady=4, padx=2,
                     tip="Seite nach unten. Oder mit der Maus ziehen.",
                     when=lambda: page() and self._active_idx < len(self.pages) - 1
                     ).pack(side="left", fill="x", expand=True, padx=(2, 0))
        self._blank_btn = self._button(
            footer, "Leere Seite", self._add_blank_page, fg=LBLUE, pady=4, padx=2, size=13,
            tip="Leere Seite hinter der markierten einfügen, im selben Format. "
                "Ohne Seiten entsteht ein A4-Blatt. (Strg+N)",
            when=lambda: not self.busy)
        self._blank_btn.pack(fill="x", pady=2)
        some = lambda: not self.busy and bool(self.pages)
        for label, command, tip in [
            ("Entfernen", self._remove_page, "Markierte Seite entfernen. Strg+Z holt sie zurück."),
            ("Alle entfernen", self._rm_all, "Von vorn beginnen.")]:
            self._button(footer, label, command, fg=RED, pady=4, padx=2, size=13, tip=tip,
                         when=some).pack(fill="x", pady=2)
        inner = tk.Frame(parent, bg=BG); inner.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(inner, orient="vertical")
        sb.pack(side="right", fill="y")
        self._strip = ThumbnailStrip(inner, on_select=self._thumb_select,
                                      on_move=self._move_page_to, on_menu=self._page_menu,
                                      annotations=lambda p: self._annotations.get(p, []),
                                      bg=PANEL, bd=0, highlightthickness=0,
                                      yscrollcommand=sb.set)
        sb.config(command=self._strip.yview)
        self._strip.pack(side="left", fill="both", expand=True)

    def _build_statusbar(self):
        sb = tk.Frame(self, bg=PANEL)
        sb.pack(fill="x", side="bottom")
        self._cancel_btn = self._button(sb, "Abbrechen", self._cancel_job, fg=RED, pady=3,
                                        tip="Laufenden Vorgang beenden. (Esc)",
                                        when=lambda: self.busy)
        self._prog = ttk.Progressbar(sb, mode="indeterminate", length=160,
                                     style="P.Horizontal.TProgressbar")
        self._button(sb, "Protokoll", self._toggle_log, bg=PANEL, fg=LBLUE, pady=3, size=13,
                     tip="Alle Meldungen ein- oder ausblenden."
                     ).pack(side="right", padx=4, pady=3)
        self._pg_lbl = tk.Label(sb, text="0 Seiten", bg=PANEL, fg=SUB,
                                font=(UI_FONT, -13), anchor="e")
        self._pg_lbl.pack(side="right", padx=10)
        self._st_lbl = tk.Label(sb, text="Bereit", bg=PANEL, fg=SUB,
                                font=(UI_FONT, -13), anchor="w")
        self._st_lbl.pack(side="left", padx=10, fill="x", expand=True)

    # ── Konfig ────────────────────────────────────────────────────────────────
    @staticmethod
    def _cfg_int(value, default, low, high):
        try:
            return max(low, min(high, int(float(value))))
        except (TypeError, ValueError):
            return default

    def _apply_config(self):
        c = self.cfg
        pick = lambda key, allowed: c.get(key) if c.get(key) in allowed else DEFAULTS[key]
        self.dpi_var.set(pick("dpi", ("150", "200", "300", "600")))
        self.color_var.set(pick("color", ("Color", "Gray", "Lineart")))
        self.source_var.set(pick("source", ("Flatbed", "ADF", "ADF Duplex")))
        self.lang_var.set(pick("lang", ("deu", "eng", "deu+eng")))
        self.quality_var.set(pick("pdf_quality", [value for _label, value in PDF_QUALITIES]))
        self.br_var.set(self._cfg_int(c.get("brightness"), 100, 50, 200))
        self.co_var.set(self._cfg_int(c.get("contrast"), 100, 50, 200))
        self.enhance_var.set(bool(c.get("auto_enhance", False)))
        self.skip_blank_var.set(bool(c.get("skip_blank", False)))
        self.txt_var.set(bool(c.get("save_txt", False)))
        self.ocr_var.set(bool(c.get("ocr", True)))
        self.clear_var.set(bool(c.get("clear_after_save", False)))
        # Das Präfix trägt immer das gewählte Datum, ein gespeichertes wäre veraltet.
        self.pfx_var.set(prefix_with_date(c.get("prefix", ""), self.scan_date))
        self.dir_var.set(str(c.get("save_dir") or Path.home()))
        self.device        = str(c.get("device") or DEFAULTS["device"])
        known = c.get("known_devices")
        self.known_devices = [
            {"device": str(d["device"]), "desc": str(d.get("desc", ""))}
            for d in (known if isinstance(known, list) else [])
            if isinstance(d, dict) and d.get("device")]
        # Aktives Gerät immer in der Liste sicherstellen
        if not any(d["device"] == self.device for d in self.known_devices):
            self.known_devices.insert(0, {"device": self.device, "desc": ""})
        self._dev_lbl.config(text=self.device)
        self._dev_hdr.config(text=self._device_name())
        self._rebuild_device_list()
        for key in ("title", "subject", "author", "keywords", "producer", "creator"):
            value = str(c.get(f"meta_{key}", ""))
            # Vor der Automatik stand oft der Name in jedem Feld. Er bleibt nur Verfasser.
            if "meta_auto" not in c and key != "author" and value == c.get("meta_author"):
                value = ""
            getattr(self, f"meta_{key}_var").set(value)
        self.meta_auto_var.set(bool(c.get("meta_auto", True)))
        self.meta_trapped_var.set(
            c.get("meta_trapped") if c.get("meta_trapped") in ("True", "False") else "Unknown")
        self._upd_fn()
        self._upd_scan_area()

    def _collect(self):
        return {
            **self.cfg,
            "layout_version": 3,
            "ui_scale": self._scale_choice.get(),
            "layout_scale": self.ui_scale,
            "device":        self.device,
            "known_devices": self.known_devices,
            "dpi":           self.dpi_var.get(),
            "color":         self.color_var.get(),
            "source":        self.source_var.get(),
            "lang":          self.lang_var.get(),
            "prefix":        self.pfx_var.get(),
            "save_dir":      self.dir_var.get(),
            "brightness":    self.br_var.get(),
            "contrast":      self.co_var.get(),
            "auto_enhance":  self.enhance_var.get(),
            "skip_blank":    self.skip_blank_var.get(),
            "pdf_quality":   self.quality_var.get(),
            "save_txt":      self.txt_var.get(),
            "ocr":           self.ocr_var.get(),
            "show_log":      self._log_open,
            "open_dialog":   self._open_state,
            "save_dialog":   self._save_state,
            "clear_after_save": self.clear_var.get(),
            "window":        self.geometry(),
            "meta_title":    self.meta_title_var.get(),
            "meta_subject":  self.meta_subject_var.get(),
            "meta_author":   self.meta_author_var.get(),
            "meta_keywords": self.meta_keywords_var.get(),
            "meta_producer": self.meta_producer_var.get(),
            "meta_creator":  self.meta_creator_var.get(),
            "meta_trapped":  self.meta_trapped_var.get(),
            "meta_auto":     self.meta_auto_var.get(),
            "sash_positions": self._get_sash_positions(),
        }

    def _multi_target(self) -> int:
        """Gewünschte Seitenzahl des Mehrseitenscans, 0 = unbegrenzt oder aus."""
        if not self._multi_var.get():
            return 0
        try:
            return max(0, int(self._multi_n.get()))
        except (tk.TclError, ValueError):
            return 0    # leeres oder ungültiges Eingabefeld

    def _save_dir(self) -> str:
        """Speicherordner als vollständiger Pfad, «~» steht für den eigenen Ordner."""
        return os.path.abspath(os.path.expanduser(self.dir_var.get().strip() or "~"))

    def _snapshot_runtime_settings(self) -> dict[str, Any]:
        """Liest Tk-gebundene Werte im Hauptthread aus.

        Worker-Threads sollen keine tkinter-Variablen lesen. Diese Methode wird
        vor dem Thread-Start aufgerufen und liefert nur Plain-Daten zurück.
        """
        return {
            "device": self.device,
            "dpi": self.dpi_var.get(),
            "color": self.color_var.get(),
            "source": self.source_var.get(),
            "source_names": dict(self._sources),
            "lang": self.lang_var.get(),
            "prefix": safe_filename(self.pfx_var.get()),
            "save_dir": self._save_dir(),
            "brightness": self.br_var.get(),
            "contrast": self.co_var.get(),
            "enhance": self.enhance_var.get(),
            "skip_blank": self.skip_blank_var.get(),
            "quality": self.quality_var.get(),
            "save_txt": self.txt_var.get(),
            "ocr": self.ocr_var.get(),
            "clear_after_save": self.clear_var.get(),
            "multi_target": self._multi_target(),
            "page_count": len(self.pages),
            "scan_date": self.scan_date,
            "meta_title": self.meta_title_var.get(),
            "meta_subject": self.meta_subject_var.get(),
            "meta_author": self.meta_author_var.get(),
            "meta_keywords": self.meta_keywords_var.get(),
            "meta_producer": self.meta_producer_var.get(),
            "meta_creator": self.meta_creator_var.get(),
            "meta_trapped": self.meta_trapped_var.get(),
            "meta_auto": self.meta_auto_var.get(),
            "scan_area": self._scan_area,
        }

    def _mark_saved(self, annotations: dict[str, list[dict]]) -> None:
        """Diese Seiten sind mit diesen Markierungen gespeichert."""
        self._saved_pages.update(copy.deepcopy(annotations))
        if set(self.pages) <= set(annotations):
            self._order_changed = False

    def _has_unsaved_changes(self) -> bool:
        """Neue oder geänderte Seiten, auch Markierungen nach dem Speichern."""
        return bool(self.pages) and (self._order_changed or any(
            p not in self._saved_pages or self._annotations.get(p, []) != self._saved_pages[p]
            for p in self.pages))

    def _close(self) -> None:
        self._cc.commit_text()
        if self.busy:
            if not messagebox.askyesno(
                "Vorgang aktiv",
                "Ein Scan oder eine OCR-Verarbeitung läuft noch.\n"
                "Trotzdem beenden? (Ergebnis kann unvollständig sein.)"):
                return
        elif self.pages and self._has_unsaved_changes():
            if not messagebox.askyesno(
                "Seiten nicht gespeichert",
                "Es gibt neue oder geänderte Seiten, die noch nicht gespeichert sind.\n"
                "Beim Beenden gehen die Änderungen verloren. Trotzdem beenden?"):
                return
        self._abort_procs()
        save_config(self._collect())
        if hasattr(self, "_invoice_bridge"):
            self._invoice_bridge.close()
        self.destroy()

    def destroy(self):
        if getattr(self, "_ui_queue", None) is not None:
            self._ui_queue.close()
        if getattr(self, "_meta_save_job", None) is not None:
            self.after_cancel(self._meta_save_job)
            self._meta_save_job = None
        # Alle Arbeitsdateien (Seiten, Vorschau, Undo-Kopien) liegen hier.
        shutil.rmtree(getattr(self, "_workdir", ""), ignore_errors=True)
        super().destroy()

    def _get_sash_positions(self) -> list[int]:
        """Aktuelle Sash-Positionen des PanedWindow auslesen."""
        try:
            return [self._paned.sash_coord(i)[0] for i in range(2)]
        except Exception:
            return [340, 900]

    def _restore_sash(self, positions, saved_scale=1.0):
        """Breiten beim Monitor- oder Skalierungswechsel proportional übernehmen."""
        try:
            factor = self.ui_scale / float(saved_scale)
            width = self._paned.winfo_width()
            left = max(round(340 * self.ui_scale), min(round(positions[0] * factor), width - round(640 * self.ui_scale)))
            right = max(left + round(486 * self.ui_scale), min(round(positions[1] * factor), width - round(146 * self.ui_scale)))
            self._paned.sash_place(0, left, 1)
            self._paned.sash_place(1, right, 1)
        except (ValueError, TypeError, tk.TclError, ZeroDivisionError):
            pass

    def _set_ui_scale(self, _event=None):
        choice = self._scale_choice.get()
        try:
            requested = self._automatic_scale if choice == "Automatisch" else float(choice.rstrip(" %")) / 100
            if not 1.0 <= requested <= 2.5:
                raise ValueError
        except ValueError:
            requested = self._automatic_scale
            self._scale_choice.set("Automatisch")
        # Auch bei einer zu großen manuellen Wahl müssen alle Aktionen erreichbar bleiben.
        limit = max(1.0, min(self.winfo_screenwidth() / 1100, (self.winfo_screenheight() - 100) / 700))
        self.ui_scale = min(requested, limit)
        self._ui_scaler.apply(self, self.ui_scale)
        self._ttk_style()
        self.option_add("*TCombobox*Listbox.font", (UI_FONT, -round(14 * self.ui_scale)))
        show_actual = choice == "Automatisch" or requested != self.ui_scale
        self._scale_label.config(text=f"Oberfläche ({round(self.ui_scale * 100)} %)" if show_actual else "Oberfläche")
        self.minsize(round(1100 * self.ui_scale), round(700 * self.ui_scale))
        panes = self._paned.panes()
        for pane, minimum, width in zip(panes, (340, 480, 140), (370, 600, 165)):
            self._paned.paneconfigure(pane, minsize=round(minimum * self.ui_scale))
            if pane != panes[1]:
                self._paned.paneconfigure(pane, width=round(width * self.ui_scale))
        self.update_idletasks()
        self._paned.sash_place(0, round(370 * self.ui_scale), 1)
        self._paned.sash_place(1, self._paned.winfo_width() - round(171 * self.ui_scale), 1)
        self._strip.set_ui_scale(self.ui_scale)
        for bar in (self._bar, self._tool_bar):
            bar.arrange()
        self._cc.HANDLE = round(7 * self.ui_scale)
        self._cc._render()

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _log(self, msg, tag=""):
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_t.config(state="normal")
        self._log_t.insert("end", f"[{ts}]  {msg}\n", tag)
        self._log_t.config(state="disabled")
        self._log_t.see("end")
        color = GREEN if tag=="ok" else (RED if tag=="err" else
                (YELLOW if tag=="warn" else SUB))
        self._st_lbl.config(text=msg.strip(), fg=color)

    def _ui(self, fn) -> None:
        """Funktion im Hauptthread ausführen. tkinter ist nicht thread-safe."""
        post_ui(fn)

    def _log_safe(self, msg: str, tag: str = "") -> None:
        """Thread-sicherer Wrapper: leitet _log() immer in den Hauptthread."""
        if threading.current_thread() is threading.main_thread():
            self._log(msg, tag)
        else:
            self._ui(lambda m=msg, t=tag: self._log(m, t))

    def _busy(self, on):
        self.busy = on
        self._upd_controls()
        self._dot.config(fg=YELLOW if on else GREEN)
        if on:
            self._cancel_btn.pack(side="right", padx=8, pady=3)
            self._prog.pack(side="right", padx=8)
            self._prog.start(10)
        else:
            self._prog.stop()
            self._prog.pack_forget()
            self._cancel_btn.pack_forget()

    def _start_job(self, target, *args) -> None:
        """Hintergrundvorgang starten. Aufruf nur im Hauptthread."""
        self._cancel.clear()
        self._busy(True)
        threading.Thread(target=target, args=args, daemon=True).start()

    def _tmp(self, prefix: str, suffix: str = ".tiff") -> str:
        fd, path = tempfile.mkstemp(suffix=suffix, prefix=prefix + "_", dir=self._workdir)
        os.close(fd)
        return path

    def _typing(self) -> bool:
        """True, wenn der Fokus in einem Eingabefeld liegt."""
        try:
            return isinstance(self.focus_get(), (tk.Entry, tk.Spinbox, tk.Text, ttk.Combobox))
        except (KeyError, tk.TclError):
            return True

    def _shortcut(self, action, in_fields=False):
        """Tastenkürzel. In Eingabefeldern nur, wenn es dort nichts anderes bedeutet."""
        def handler(_event):
            if not self._typing() or (in_fields and self._cc._text_entry is None):
                action()
                return "break"
        return handler

    def _upd_fn(self):
        pfx = safe_filename(self.pfx_var.get()) or self.scan_date.strftime("%Y-%m-%d")
        self._fn_lbl.config(text=f"Datei: {pfx}.pdf")
        self._sync_invoice_context()

    def _upd_scan_area(self):
        if self._scan_area:
            l, t, w, h = self._scan_area
            self._area_lbl.config(
                text=f"{w:.0f} × {h:.0f} mm  (links {l:.0f}, oben {t:.0f})", fg=YELLOW)
            self._area_btn.pack(side="right")
        else:
            self._area_lbl.config(text=f"ganze Seite, DIN A4 ({A4_W_MM} × {A4_H_MM} mm)", fg=GREEN)
            self._area_btn.pack_forget()

    def _reset_scan_area(self):
        self._scan_area = None
        if self._cc.has_bed():
            self._cc.reset_crop()
        self._upd_scan_area()
        self._log("Scanbereich: wieder ganze Seite")

    def _upd_pages(self):
        self._sync_invoice_context()
        n = len(self.pages)
        self._pg_lbl.config(text="1 Seite" if n == 1 else f"{n} Seiten")
        self._strip.set_pages(self.pages, self._active_idx)
        self._upd_page_info()
        self._upd_limit_hint()

    def _upd_limit_hint(self):
        target = self._multi_target()
        left = target - len(self.pages)
        self._multi_hint.config(
            text="" if not target else f"Noch {left} frei" if left > 0 else "✓ Alle Seiten da",
            fg=YELLOW if left > 0 else GREEN)

    def _upd_page_info(self):
        n = len(self.pages)
        if n == 0:
            self._pages_lbl.config(text="Keine Seiten", fg=SUB)
        elif 0 <= self._active_idx < n:
            self._pages_lbl.config(text=f"Seite {self._active_idx + 1} von {n}", fg=GREEN)
        else:
            self._pages_lbl.config(text=f"{n} Seite(n), Vorschau aktiv", fg=GREEN)

    def _set_scan_date(self, new_date):
        """Datum setzen. Das Präfix übernimmt es, eigener Text bleibt dahinter."""
        self.scan_date = new_date
        self._date_lbl.config(text=new_date.strftime("%d.%m.%Y"))
        self.pfx_var.set(prefix_with_date(self.pfx_var.get(), new_date))
        self._upd_fn()
        self._upd_creation_date_lbl()

    def _pick_date(self):
        dlg = DatePicker(self, self.scan_date)
        if dlg.result:
            self._set_scan_date(dlg.result)

    def _set_today(self):
        self._set_scan_date(date.today())

    def _pick_dir(self):
        current = self.dir_var.get()
        d = filedialog.askdirectory(
            initialdir=current if os.path.isdir(current) else str(Path.home()))
        if d: self.dir_var.set(d)

    def _toggle_multi(self):
        if self._multi_var.get():
            self._multi_body.pack(fill="x", before=self._multi_hint)
        else:
            self._multi_body.pack_forget()
        self._upd_limit_hint()

    # ── Geräteliste verwalten ─────────────────────────────────────────────────
    def _query_sources(self) -> None:
        """Im Hintergrund fragen, welche Papierquellen der Scanner hat."""
        dev = self.device

        def ask():
            try:
                r = subprocess.run(["scanimage", f"--device={dev}", "-A"],
                                   capture_output=True, text=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired):
                return      # Scanner aus oder nicht da: nichts einschränken
            self._ui(lambda: self._apply_sources(dev, parse_sources(r.stdout)))

        threading.Thread(target=ask, daemon=True).start()

    def _apply_sources(self, dev: str, sources: dict[str, str]) -> None:
        if dev != self.device:
            return          # inzwischen ist ein anderer Scanner aktiv
        self._sources = sources
        for button in self._source_row.winfo_children():
            usable = not sources or str(button.cget("value")) in sources
            button.config(state="normal" if usable else "disabled")
        current = self.source_var.get()
        if sources and current not in sources:
            self.source_var.set("ADF" if current == "ADF Duplex" and "ADF" in sources
                                else next(iter(sources)))
            self._log("Dieser Scanner kennt die gewählte Papierquelle nicht, "
                      "sie wurde umgestellt", "warn")

    def _device_name(self) -> str:
        """Name des aktiven Scanners, ohne Bezeichnung die Adresse."""
        name = next((d["desc"] for d in self.known_devices
                     if d["device"] == self.device and d["desc"]), self.device)
        return name if len(name) <= 42 else name[:41] + "…"

    def _rebuild_device_list(self):
        """Listbox im GERÄT-Card neu befüllen."""
        self._dev_list.delete(0, "end")
        for i, d in enumerate(self.known_devices):
            dev  = d["device"]
            desc = d.get("desc", "")
            active = (dev == self.device)
            sym  = "●" if active else "○"
            col  = TEAL  if active else TEXT
            hint = f"{desc}  ({dev})" if desc else dev
            self._dev_list.insert("end", f"{sym} {hint}")
            self._dev_list.itemconfig("end", fg=col)
            if active:
                self._dev_list.selection_set(i)
                self._dev_list.see(i)

    def _activate_selected_device(self):
        """Markierten Listbox-Eintrag als aktives Gerät übernehmen."""
        sel = self._dev_list.curselection()
        if not sel: return
        idx = sel[0]
        if 0 <= idx < len(self.known_devices):
            d = self.known_devices[idx]
            self._set_active_device(d["device"], d.get("desc", ""))

    def _remove_selected_device(self):
        """Markierten Eintrag aus der Geräteliste entfernen."""
        sel = self._dev_list.curselection()
        if not sel: return
        idx = sel[0]
        if 0 <= idx < len(self.known_devices):
            d = self.known_devices[idx]
            if d["device"] == self.device:
                messagebox.showwarning(
                    "Aktives Gerät",
                    "Das aktive Gerät kann nicht entfernt werden.\n"
                    "Bitte zuerst ein anderes Gerät auswählen.")
                return
            self.known_devices.pop(idx)
            self._rebuild_device_list()
            save_config(self._collect())
            self._log(f"Gerät entfernt: {d['device']}", "warn")

    def _add_to_known(self, dev, desc):
        """Gerät dauerhaft in die Geräteliste aufnehmen (falls noch nicht vorhanden)."""
        if not any(d["device"] == dev for d in self.known_devices):
            self.known_devices.append({"device": dev, "desc": desc})
            self._rebuild_device_list()
            save_config(self._collect())
            self._log(f"★ In Geräteliste aufgenommen: {dev}", "ok")

    def _set_active_device(self, dev, desc=""):
        """Aktives Gerät wechseln, Labels + Liste aktualisieren, Konfig speichern."""
        self.device = dev
        self._dev_lbl.config(text=dev)
        # Gerät auch in die bekannte Liste aufnehmen, falls neu
        if not any(d["device"] == dev for d in self.known_devices):
            self.known_devices.append({"device": dev, "desc": desc})
        self._dev_hdr.config(text=self._device_name())
        self._apply_sources(dev, {})
        self._query_sources()
        self._rebuild_device_list()
        save_config(self._collect())
        self._log(f"Gerät gewechselt: {dev}", "ok")

    # ── Scanner-Suchdialog öffnen ─────────────────────────────────────────────
    def _open_scanner_search(self):
        ScannerSearchDialog(
            self,
            current_device = self.device,
            on_select      = self._on_device_selected,
            known_devices  = self.known_devices,
            on_add_known   = self._add_to_known,
        )

    def _on_device_selected(self, dev, desc):
        """Callback aus ScannerSearchDialog, Gerät aktivieren."""
        self._set_active_device(dev, desc)

    # ── Crop-Callbacks ────────────────────────────────────────────────────────
    def _is_page_active(self) -> bool:
        return 0 <= self._active_idx < len(self.pages)

    def _crop_changed(self):
        """Callback von CropCanvas: Scanbereich und Leiste zur Auswahl."""
        if self._cc.has_bed():
            # Auswahl auf der Vorschau = Scanbereich für die nächsten Scans
            self._scan_area = self._cc.get_crop_mm()
            self._upd_scan_area()
        self._upd_controls()

    def _reset_crop(self):
        self._cc.reset_crop()

    def _undo_action(self):
        self._step_history("undo")

    def _redo_action(self):
        self._step_history("redo")

    def _step_history(self, direction: str) -> None:
        """Letzten Schritt zurücknehmen oder wiederholen, in zeitlicher Reihenfolge."""
        self._cc.commit_text()
        history = self._cc.history
        source, target = ((history.undo, history.redo) if direction == "undo"
                          else (history.redo, history.undo))
        if direction == "undo" and self._removed and (
                not source or self._removed[-1]["seq"] > source[-1]["seq"]):
            self._restore_removed()
            return
        if not source:
            self._log("Nichts rückgängig zu machen" if direction == "undo"
                      else "Nichts zu wiederholen")
            return
        if source[-1]["kind"] != "page":
            getattr(self._cc, direction)()
            return
        if self.busy or not self._is_page_active():
            return
        path = self.pages[self._active_idx]
        entry = source.pop()
        current = self._tmp("undo")
        try:
            shutil.copy2(path, current)
            os.replace(entry["file"], path)
        except OSError as e:
            self._log(f"✗ Wiederherstellen fehlgeschlagen: {e}", "err")
            return
        anns = self._annotations.setdefault(path, [])
        target.append({**entry, "file": current, "anns": copy.deepcopy(anns)})
        anns[:] = entry["anns"]
        self._saved_pages.pop(path, None)
        self._reload_page(self._active_idx)
        self._log(f"Seite {self._active_idx + 1}: Änderung "
                  + ("zurückgenommen" if direction == "undo" else "wiederholt"), "ok")

    def _restore_removed(self) -> None:
        """Zuletzt entfernte Seiten an ihre Stelle zurücklegen."""
        if self.busy: return
        for item in self._removed.pop()["pages"]:
            try:
                os.replace(item["file"], item["path"])
            except OSError as e:
                self._log(f"✗ Seite nicht wiederherstellbar: {e}", "err")
                continue
            path = item["path"]
            self._active_idx = min(item["index"], len(self.pages))
            self.pages.insert(self._active_idx, path)
            self._annotations[path] = item["anns"]
            self._history[path] = item["history"]
        self._order_changed = True
        self._upd_pages()
        if self._is_page_active():
            self._show_page(self._active_idx)
        self._log("Entfernte Seite(n) wiederhergestellt", "ok")

    # ── Annotation-Tools ──────────────────────────────────────────────────────
    def _set_tool(self, tool: str | None) -> None:
        """Werkzeug wählen und hervorheben. Werkzeuge wirken nur auf Seiten."""
        if tool is not None and not self._is_page_active():
            self._log("Werkzeuge wirken auf Seiten. Bitte rechts eine Seite wählen "
                      "oder scannen", "warn")
            tool = None
        self._current_tool = tool
        self._cc.set_tool(tool)
        for name, btn in self._tool_btns.items():
            btn.config(bg="#48484A" if name == tool else PANEL)
        if tool == "text":
            self._update_text_props()
        self._upd_context()

    def _insert_image(self) -> None:
        """Bilddatei wählen und als verschiebbares Bild auf die aktive Seite legen."""
        if self.busy:
            return
        if not self._is_page_active():
            messagebox.showinfo("Keine Seite",
                "Ein Bild lässt sich nur auf eine Seite legen.\n"
                "Bitte eine Seite im rechten Streifen auswählen.")
            return
        files = self._ask_files("Bild auf die Seite einfügen", "Einfügen", image=True)
        if files:
            self._place_image(files[0])

    def _place_image(self, source: str) -> "dict | None":
        """Kopiert das Bild in den Arbeitsordner und legt es auf die aktive Seite."""
        try:
            with Image.open(source) as im:
                dpi = image_dpi(im, None)
                img = ImageOps.exif_transpose(im)
                has_alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
                img = img.convert("RGBA" if has_alpha else "RGB")
            # Aufnahmen ohne brauchbare Auflösung bekommen eine Startgröße.
            if dpi and not 5 <= max(img.size) / dpi * 25.4 <= 450:
                dpi = None
            copy_path = self._tmp("bild", ".png")
            img.save(copy_path)
        except (OSError, ValueError) as e:
            self._log(f"✗ Bild konnte nicht gelesen werden: {e}", "err")
            return None
        self._set_tool("object")
        ann = self._cc.add_image(copy_path, img.size, dpi)
        if ann is not None:
            self._log(f"✓ Bild eingefügt: {Path(source).name}", "ok")
        return ann

    def _set_hl_color(self, color: str) -> None:
        self._cc.set_highlight_color(color)

    def _update_text_props(self, *_) -> None:
        """Schriftgröße und -farbe weitergeben, auch an den ausgewählten Text."""
        if self._syncing:
            return
        try:
            size  = max(6, min(96, int(self._txt_size_var.get())))
            color = self._txt_color_var.get()
        except (ValueError, tk.TclError):
            return      # leeres Eingabefeld während des Tippens
        self._cc.set_text_props(size, color)
        ann = self._cc.selected_object()
        if ann is not None and ann.get("type") == "text":
            self._cc.change_selected(size=size, color=color)


    def _bake_annotations(self, src: str, anns: list[dict] | None, fallback_dpi: int = 300) -> str:
        """
        Rendert die Annotations einer Seite via PIL auf eine neue Temp-Datei.
        Das Original-TIFF bleibt unverändert. Gibt den Pfad zur gebakten
        Datei zurück (oder src, wenn es nichts zu zeichnen gibt).
        """
        if not anns:
            return src
        with Image.open(src) as im:
            mode = im.mode
            dpi = image_dpi(im, fallback_dpi)
            img = im.convert("RGB")
        needs_color, needs_gray = draw_annotations(
            img, dpi, anns, warn=lambda msg: self._log_safe(msg, "warn"))

        # Graustufen- und S/W-Seiten bleiben klein, solange keine Farbe dazukommt.
        if not needs_color and mode in ("1", "L"):
            img = img.convert("L")
            if mode == "1" and not needs_gray:
                img = img.point(lambda p: 255 if p > 127 else 0, "1")
        out = self._tmp("baked")
        save_tiff(img, out, dpi)
        return out

    def _zoom_in(self):  self._cc.zoom_in()
    def _zoom_out(self): self._cc.zoom_out()
    def _zoom_fit(self): self._cc.zoom_fit()

    # ── Seite drehen und zuschneiden (direkt in der Seitendatei) ──────────────

    @staticmethod
    def _map_annotations(anns: list[dict], fn) -> list[dict]:
        """Annotations in ein gedrehtes oder beschnittenes Bild umrechnen."""
        out = []
        for ann in anns:
            x0, y0, x1, y1 = ann["coords"]
            (ax, ay), (bx, by) = fn(x0, y0), fn(x1, y1)
            nx0, nx1 = sorted((ax, bx))
            ny0, ny1 = sorted((ay, by))
            # In welche Richtung zeigt die obere Kante nach der Änderung?
            (ox, oy), (px, py) = fn(0, 0), fn(1, 0)
            if abs(px - ox) >= abs(py - oy):
                turn = 0 if px > ox else 180
            else:
                turn = 90 if py > oy else 270
            rot = (ann.get("rot", 0) + turn) % 360
            if ann.get("type") == "image":
                if nx1 <= 0 or ny1 <= 0 or nx0 >= 1 or ny0 >= 1:
                    continue    # Bild liegt außerhalb des neuen Bildes
                out.append({**ann, "coords": (nx0, ny0, nx1, ny1), "rot": rot})
                continue
            if ann.get("type") == "text":
                if not (0 <= nx0 <= 1 and 0 <= ny0 <= 1):
                    continue    # Text liegt außerhalb des neuen Bildes
                out.append({**ann, "coords": (nx0, ny0, nx0, ny0), "rot": rot})
                continue
            else:
                nx0, ny0 = max(0.0, nx0), max(0.0, ny0)
                nx1, ny1 = min(1.0, nx1), min(1.0, ny1)
                if nx1 <= nx0 or ny1 <= ny0:
                    continue
                coords = (nx0, ny0, nx1, ny1)
            out.append({**ann, "coords": coords})
        return out

    def _edit_page(self, transform, map_anns, done_msg: str) -> bool:
        """Aktive Seite verändern: transform(PIL-Bild) → neues PIL-Bild.

        map_anns(Annotations, alte Größe) rechnet die Markierungen um.
        """
        if self.busy:
            self._log("Bitte warten, bis der laufende Vorgang beendet ist", "warn")
            return False
        self._cc.commit_text()
        idx = self._active_idx
        path = self.pages[idx]
        anns = self._annotations.setdefault(path, [])
        backup, fresh = self._tmp("undo"), self._tmp("neu")
        try:
            with Image.open(path) as im:
                dpi = image_dpi(im, self._cfg_int(self.dpi_var.get(), 300, 50, 2400))
                result = transform(im)
                size_before = im.size
            save_tiff(result, fresh, dpi)
            shutil.copy2(path, backup)
            os.replace(fresh, path)     # die Seite ist immer vollständig, alt oder neu
        except (OSError, ValueError) as e:
            for file in (backup, fresh):
                try: os.remove(file)
                except OSError: pass
            self._log(f"✗ Seite konnte nicht geändert werden: {e}", "err")
            return False
        self._cc.history.record(kind="page", file=backup, anns=copy.deepcopy(anns))
        anns[:] = map_anns(anns, size_before)
        self._saved_pages.pop(path, None)
        self._reload_page(idx)
        self._log(done_msg.format(n=idx + 1, w=result.width, h=result.height), "ok")
        return True

    def _rotate(self, deg):
        deg %= 360
        if not deg or not self._cc.has_image():
            return
        if not self._is_page_active():
            # Vorschau: nur die Ansicht drehen, der Scanner bleibt wie er ist
            self._cc.rotate(deg)
            self._log(f"Vorschau um {deg}° gedreht")
            return
        # PIL dreht gegen den Uhrzeigersinn, die Oberfläche im Uhrzeigersinn.
        op = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
              270: Image.Transpose.ROTATE_90}[deg]
        point = {90:  lambda u, v: (1 - v, u),
                 180: lambda u, v: (1 - u, 1 - v),
                 270: lambda u, v: (v, 1 - u)}[deg]
        self._edit_page(lambda im: im.transpose(op),
                        lambda anns, _size: self._map_annotations(anns, point),
                        "Seite {n} um %d° gedreht" % deg)

    def _deskew(self):
        """Schief eingezogene Seite gerade richten."""
        if not self._is_page_active() or self.busy: return
        with Image.open(self.pages[self._active_idx]) as im:
            angle = skew_angle(im)
        if not angle:
            self._log("Seite ist gerade, oder es sind keine Zeilen erkennbar")
            return

        def turn(im):
            if im.mode == "1":      # weich drehen, danach wieder reines S/W
                return im.convert("L").rotate(angle, Image.BICUBIC, fillcolor=255).point(
                    lambda p: 255 if p > 127 else 0, "1")
            return im.rotate(angle, Image.BICUBIC,
                             fillcolor=255 if im.mode == "L" else (255, 255, 255))

        def map_anns(anns, size):
            w, h = size
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))

            def point(u, v):
                dx, dy = (u - .5) * w, (v - .5) * h
                return .5 + (dx * c + dy * s) / w, .5 + (dy * c - dx * s) / h

            out = []
            for ann in anns:
                x0, y0, x1, y1 = ann["coords"]
                if ann["type"] in ("image", "text"):
                    # Rechtwinklig lassen, nur mit der Mitte mitwandern.
                    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
                    nx, ny = point(mx, my)
                    coords = (x0 + nx - mx, y0 + ny - my, x1 + nx - mx, y1 + ny - my)
                else:
                    # Alle vier Ecken einschließen: Geschwärztes bleibt verdeckt.
                    corners = [point(x, y) for x in (x0, x1) for y in (y0, y1)]
                    xs, ys = zip(*corners)
                    coords = (max(0.0, min(xs)), max(0.0, min(ys)),
                              min(1.0, max(xs)), min(1.0, max(ys)))
                out.append({**ann, "coords": coords})
            return out

        self._edit_page(turn, map_anns, f"✓ Seite {{n}} um {abs(angle):.1f}° gerade gerichtet")

    def _correct_page(self):
        """Helligkeit, Kontrast und Verbesserung auf die angezeigte Seite anwenden."""
        if not self._is_page_active(): return
        br, co, enhance = self.br_var.get(), self.co_var.get(), self.enhance_var.get()
        if br == 100 and co == 100 and not enhance:
            self._log("Erst Helligkeit, Kontrast oder „Automatisch verbessern“ einstellen", "warn")
            return

        def change(im):
            fixed = correct_image(im, br, co, enhance)
            return binarize(fixed) if im.mode == "1" else fixed

        self._edit_page(change, lambda anns, _size: list(anns), "✓ Seite {n} angepasst")

    def _apply_crop(self):
        """Schneidet die aktive Seite auf die Auswahl zu (mit Undo)."""
        if not self._is_page_active():
            messagebox.showinfo("Keine Seite",
                "Zuschneiden funktioniert auf gescannten Seiten.\n"
                "Bitte eine Seite im rechten Streifen auswählen.")
            return
        box = self._cc.crop_box()
        if not box:
            messagebox.showwarning("Kein Bereich",
                "Bitte zuerst einen ausreichend großen Bereich mit der Maus auswählen.")
            return

        def map_point(size):
            ow, oh = size
            fx0, fy0 = box[0] / ow, box[1] / oh
            fw, fh = (box[2] - box[0]) / ow, (box[3] - box[1]) / oh
            return lambda u, v: ((u - fx0) / fw, (v - fy0) / fh)

        self._edit_page(lambda im: im.crop(box),
                        lambda anns, size: self._map_annotations(anns, map_point(size)),
                        "✓ Seite {n} zugeschnitten → {w}×{h} px")

    # ── Auto-Crop ─────────────────────────────────────────────────────────────
    def _auto_crop(self):
        """Startet Auto-Crop in einem Thread, kein UI-Freeze bei HQ-Scans."""
        disp = self._cc.image_copy()
        if disp is None: return
        token = self._cc._disp
        threading.Thread(target=self._t_auto_crop, args=(disp, token), daemon=True).start()

    def _t_auto_crop(self, disp, token):
        """Thread: sucht den Inhalt und setzt die Auswahl im Hauptthread."""
        try:
            # Verkleinern und Medianfilter: einzelne Staubkörner zählen nicht als Inhalt.
            img = disp.convert("L")
            img.thumbnail((700, 700), Image.BILINEAR)
            img = img.filter(ImageFilter.MedianFilter(5))
            # Pixel < 235 → 255 (Inhalt), sonst 0 (Rand)
            mask = img.point(lambda p: 255 if p < 235 else 0, "L")
            bbox = mask.getbbox()   # (left, top, right, bottom) des Inhalts
            if not bbox:
                self._log_safe("Auto-Crop: kein Inhalt erkannt", "warn")
                return
            ow, oh = img.size
            m = 0.008   # kleiner Rand-Puffer
            crop = (max(0.0, bbox[0] / ow - m), max(0.0, bbox[1] / oh - m),
                    min(1.0, bbox[2] / ow + m), min(1.0, bbox[3] / oh + m))
            if crop == (0.0, 0.0, 1.0, 1.0):
                self._log_safe("Auto-Crop: kein Rand gefunden, Seite ist bereits gefüllt", "warn")
                return

            def _apply():
                if self._cc._disp is not token:
                    return      # inzwischen wird etwas anderes angezeigt
                if self._current_tool is not None:
                    self._set_tool(None)
                self._cc.set_crop(crop)
                size = self._cc.crop_size_mm()
                self._log(f"Auto-Crop: {size[0]:.0f} × {size[1]:.0f} mm" if size
                          else "Auto-Crop: Bereich gewählt", "ok")
            self._ui(_apply)
        except Exception as e:
            self._log_safe(f"Auto-Crop-Fehler: {e}", "err")

    # ── Seiten anzeigen und verwalten ─────────────────────────────────────────
    def _show_page(self, idx: int) -> None:
        self._active_idx = idx
        path = self.pages[idx]
        self._cc.load(path)
        # Dieselben Objekte wie hier: Änderungen landen direkt bei der Seite.
        self._cc.set_annotations(self._annotations.setdefault(path, []),
                                 self._history.setdefault(path, PageHistory()))
        self._strip.select(idx)
        self._upd_page_info()
        self._upd_controls()

    def _reload_page(self, idx: int) -> None:
        self._show_page(idx)
        self._strip.refresh_thumb(idx)

    def _thumb_select(self, idx, _path):
        self._cc.commit_text()
        self._show_page(idx)

    def _step_page(self, delta: int) -> None:
        if not self.pages: return
        idx = self._active_idx + delta if self._is_page_active() else len(self.pages) - 1
        if 0 <= idx < len(self.pages):
            self._thumb_select(idx, None)

    def _add_pages(self, paths: list[str], at: int | None = None) -> None:
        """Neue Seiten anhängen oder ab Position «at» einfügen. Nur im Hauptthread.

        Angehängt wird die letzte neue Seite angezeigt, eingefügt die erste.
        """
        self._cc.commit_text()      # gerade getippten Text nicht verlieren
        if not paths: return
        if at is None:
            self.pages.extend(paths)
            self._active_idx = len(self.pages) - 1
        else:
            at = min(at, len(self.pages))
            self.pages[at:at] = paths
            self._active_idx = at
        self._upd_pages()
        self._show_page(self._active_idx)
        target = self._multi_target()
        if target and len(self.pages) >= target:
            self._log(f"Mehrseitenscan: {target} Seiten erreicht", "ok")

    def _add_blank_page(self) -> None:
        """Leere Seite hinter der markierten einfügen, im selben Format, sonst A4."""
        if self.busy: return
        size, dpi, at = (round(A4_W_MM / 25.4 * 300), round(A4_H_MM / 25.4 * 300)), 300, None
        path = self._tmp("leer")
        try:
            if self._is_page_active():
                at = self._active_idx + 1
                with Image.open(self.pages[self._active_idx]) as im:
                    size, dpi = im.size, image_dpi(im)
            save_tiff(Image.new("L", size, 255), path, dpi)
        except (OSError, ValueError) as e:
            os.remove(path)
            self._log(f"✗ Leere Seite konnte nicht angelegt werden: {e}", "err")
            return
        self._add_pages([path], at)
        self._log(f"✓ Leere Seite {self._active_idx + 1} eingefügt", "ok")

    def _forget_page_files(self, path: str) -> None:
        self._annotations.pop(path, None)
        self._saved_pages.pop(path, None)
        if path in self._history:
            self._history.pop(path).clear()
        try: os.remove(path)
        except OSError: pass

    def _discard_pages(self, indices: list[int]) -> None:
        """Seiten entfernen. Undo holt sie zurück (die letzten zehn Male)."""
        items = []
        for idx in sorted(indices, reverse=True):
            path = self.pages.pop(idx)
            file = self._tmp("entfernt")
            os.replace(path, file)
            self._saved_pages.pop(path, None)
            items.append({"index": idx, "path": path, "file": file,
                          "anns": self._annotations.pop(path, []),
                          "history": self._history.pop(path, None) or PageHistory()})
        self._removed.append({"seq": PageHistory.stamp(), "pages": items[::-1]})
        while len(self._removed) > 10:
            for item in self._removed.pop(0)["pages"]:
                item["history"].clear()
                try: os.remove(item["file"])
                except OSError: pass
        self._order_changed = True

    def _after_page_removal(self, idx: int) -> None:
        self._active_idx = min(idx, len(self.pages) - 1)
        self._upd_pages()
        if self.pages:
            self._show_page(self._active_idx)
        else:
            self._order_changed = False
            self._set_tool(None)
            self._cc.clear()
        self._upd_controls()

    def _remove_page(self):
        """Ausgewählte Seite entfernen (ohne Auswahl: die letzte)."""
        if self.busy or not self.pages: return
        idx = self._active_idx if self._is_page_active() else len(self.pages) - 1
        self._cc.commit_text()
        self._discard_pages([idx])
        self._after_page_removal(idx)
        self._log(f"Seite {idx + 1} entfernt. Strg+Z holt sie zurück")

    def _remove_paths(self, paths: list[str]) -> None:
        """Bestimmte Seiten entfernen, zum Beispiel nach dem Speichern."""
        gone = set(paths)
        for path in [p for p in self.pages if p in gone]:
            self.pages.remove(path)
            self._forget_page_files(path)
        self._after_page_removal(len(self.pages) - 1)

    def _move_page(self, delta: int) -> None:
        if self._is_page_active():
            self._move_page_to(self._active_idx, self._active_idx + delta)

    def _move_page_to(self, idx: int, new: int) -> None:
        if self.busy or not 0 <= idx < len(self.pages) or not 0 <= new < len(self.pages):
            return
        self._cc.commit_text()
        self.pages.insert(new, self.pages.pop(idx))
        self._active_idx = new
        self._order_changed = True
        self._upd_pages()
        self._upd_controls()
        self._log(f"Seite {idx + 1} an Position {new + 1} verschoben")

    def _annotations_changed(self) -> None:
        """Markierungen geändert: Miniatur auffrischen."""
        if self._is_page_active():
            self._strip.refresh_thumb(self._active_idx)
        self._upd_controls()

    def _rm_all(self):
        if self.busy or not self.pages: return
        if not messagebox.askyesno(
                "Alle Seiten entfernen",
                f"{len(self.pages)} Seite(n) wirklich entfernen?"):
            return
        self._cc.commit_text()
        self._discard_pages(list(range(len(self.pages))))
        self._after_page_removal(-1)
        self._log("Alle Seiten entfernt. Strg+Z holt sie zurück")

    # ── Externe Programme ─────────────────────────────────────────────────────
    def _run(self, cmd: list[str], timeout: int, env=None) -> tuple[int, str, str]:
        """Programm ausführen. Lässt sich über «Abbrechen» beenden."""
        if self._cancel.is_set():
            raise Cancelled()
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, errors="replace", env=env)
        except FileNotFoundError:
            raise RuntimeError(f"{cmd[0]} ist nicht installiert")
        with self._proc_lock:
            self._procs.add(proc)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise RuntimeError(f"Zeitüberschreitung nach {timeout} s ({cmd[0]})")
        finally:
            with self._proc_lock:
                self._procs.discard(proc)
        if self._cancel.is_set():
            raise Cancelled()
        return proc.returncode, out, err

    def _abort_procs(self) -> None:
        self._cancel.set()
        with self._proc_lock:
            procs = list(self._procs)
        for proc in procs:
            try: proc.terminate()
            except OSError: pass

    def _cancel_job(self):
        if not self.busy: return
        self._abort_procs()
        self._log("Abbruch angefordert …", "warn")

    @staticmethod
    def _tool_error(stderr: str, default: str = "unbekannter Fehler") -> str:
        """Fehlermeldung ohne die üblichen Hinweiszeilen von scanimage."""
        lines = [line.strip() for line in stderr.splitlines()
                 if line.strip() and "rounded value" not in line
                 and "Output format is not set" not in line]
        return " · ".join(lines[-3:])[:300] or default

    # ── Scan-Befehl ───────────────────────────────────────────────────────────
    def _scan_cmd(self, outfile: str | None, settings: dict[str, Any],
                  source: str | None = None, dpi=None, batch: str | None = None,
                  batch_count: int = 99, full_page: bool = False) -> list[str]:
        # S/W scannt in Graustufen und wird danach selbst in S/W umgerechnet:
        # viele Geräte (eSCL/AirScan) bieten keinen eigenen S/W-Modus an.
        mode = "Gray" if settings["color"] == "Lineart" else settings["color"]
        cmd = ["scanimage", f"--device={settings['device']}",
               f"--resolution={dpi or settings['dpi']}",
               f"--mode={mode}", "--format=tiff"]
        src = source or settings["source"]
        if src != "Flatbed":
            cmd.append(f"--source={settings['source_names'].get(src, src)}")
        if batch:
            cmd += [f"--batch={batch}", f"--batch-count={batch_count}"]
        else:
            cmd.append(f"--output-file={outfile}")
        l, t, w, h = (None if full_page else settings.get("scan_area")) \
            or (0, 0, A4_W_MM, A4_H_MM)
        return cmd + ["-l", str(l), "-t", str(t), "-x", str(w), "-y", str(h)]

    def _postprocess(self, path: str, settings: dict[str, Any]) -> None:
        """Helligkeit, Kontrast, Verbesserung und S/W auf einen Scan anwenden."""
        br, co = settings["brightness"], settings["contrast"]
        lineart = settings["color"] == "Lineart"
        if br == 100 and co == 100 and not settings["enhance"] and not lineart:
            return
        try:
            with Image.open(path) as im:
                dpi = image_dpi(im, self._cfg_int(settings["dpi"], 300, 50, 2400))
                img = correct_image(im, br, co, settings["enhance"], lineart)
            save_tiff(img, path, dpi)
        except (OSError, SyntaxError, ValueError) as e:
            self._log_safe(f"⚠  Bildkorrektur fehlgeschlagen, Scan bleibt unverändert: {e}", "warn")

    def _scan_one(self, settings: dict[str, Any], prefix: str) -> str:
        """Eine Seite scannen und nachbearbeiten. Gibt den Dateipfad zurück."""
        tmp = self._tmp(prefix)
        try:
            rc, _out, err = self._run(self._scan_cmd(tmp, settings), timeout=600)
            if rc != 0:
                raise RuntimeError(self._tool_error(err, "scanimage-Fehler"))
            if os.path.getsize(tmp) < 1000:
                raise RuntimeError("Scan-Datei leer")
            self._postprocess(tmp, settings)
            return tmp
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise

    def _job_failed(self, what: str, error: BaseException) -> None:
        if isinstance(error, Cancelled):
            self._log_safe(f"{what} abgebrochen", "warn")
        else:
            self._log_safe(f"✗ {what}: {error}", "err")

    # ── Vorschau-Scan ─────────────────────────────────────────────────────────
    def _do_preview(self):
        if self.busy: return
        self._cc.commit_text()
        self._start_job(self._t_preview, self._snapshot_runtime_settings())

    def _t_preview(self, settings):
        tmp = self._tmp("prev")
        try:
            self._log_safe(f"Lade Vorschau ({PREVIEW_DPI} dpi, A4, Flachbett) …")
            cmd = self._scan_cmd(tmp, settings, source="Flatbed", dpi=PREVIEW_DPI,
                                 full_page=True)
            rc, _out, err = self._run(cmd, timeout=180)
            if rc != 0:
                raise RuntimeError(self._tool_error(err, "scanimage-Fehler"))
            if os.path.getsize(tmp) < 500:
                raise RuntimeError("Vorschau-Datei leer")
            self._ui(lambda: self._show_preview(tmp))
        except BaseException as e:
            try: os.remove(tmp)
            except OSError: pass
            self._job_failed("Vorschau", e)
        finally:
            self._ui(lambda: self._busy(False))

    def _show_preview(self, path: str) -> None:
        self._cc.commit_text()
        self._set_tool(None)    # Werkzeuge wirken nur auf Seiten
        old, self._preview_path = self._preview_path, path
        if old:
            try: os.remove(old)
            except OSError: pass
        self._active_idx = -1   # Vorschau ist keine gespeicherte Seite
        self._strip.select(-1)
        self._cc.load(path, bed=(0, 0, A4_W_MM, A4_H_MM))
        self._upd_page_info()
        self._upd_controls()
        self._log("✓ Vorschau geladen. Bereich ziehen = Scanbereich für die nächsten Scans", "ok")

    # ── Einzelseite scannen ───────────────────────────────────────────────────
    def _scan(self):
        """Hauptknopf: Flachbett eine Seite, Einzug den ganzen Stapel."""
        if self.source_var.get().startswith("ADF"):
            self._scan_adf()
        else:
            self._scan_page()

    def _page_limit_reached(self) -> bool:
        target = self._multi_target()
        if not target or len(self.pages) < target:
            return False
        messagebox.showinfo("Seitenzahl erreicht",
            f"Es sind schon {len(self.pages)} Seite(n) da, begrenzt auf {target}.\n"
            "Jetzt speichern oder die Grenze im Tab „Scan“ ändern.")
        return True

    def _scan_page(self):
        if self.busy or self._page_limit_reached(): return
        self._cc.commit_text()
        self._start_job(self._t_scan, self._snapshot_runtime_settings())

    def _t_scan(self, settings):
        try:
            self._log_safe(f"Scanne Seite {settings['page_count'] + 1} "
                           f"({settings['dpi']} dpi) …")
            page = self._scan_one(settings, "scan")
            self._ui(lambda: (self._add_pages([page]),
                              self._log(f"✓ Seite {len(self.pages)} gescannt", "ok")))
        except BaseException as e:
            self._job_failed("Scan", e)
        finally:
            self._ui(lambda: self._busy(False))

    # ── ADF ───────────────────────────────────────────────────────────────────
    def _scan_adf(self):
        if self.busy or self._page_limit_reached(): return
        self._cc.commit_text()
        self._start_job(self._t_adf, self._snapshot_runtime_settings())

    def _t_adf(self, settings):
        try:
            pages, note = self._scan_stack(settings)
            self._ui(lambda: (self._add_pages(pages),
                              self._log(f"✓ {len(pages)} Seite(n) via ADF gescannt{note}", "ok")))
        except BaseException as e:
            self._job_failed("ADF-Scan", e)
        finally:
            self._ui(lambda: self._busy(False))

    def _scan_stack(self, settings) -> tuple[list[str], str]:
        """Stapel aus dem Einzug scannen. Gibt die Seiten und einen Hinweis zurück."""
        tmpdir  = tempfile.mkdtemp(prefix="adf_", dir=self._workdir)
        pattern = os.path.join(tmpdir, "page_%04d.tiff")
        # Duplex nur, wenn es als Einzug gewählt ist; sonst einseitiger ADF
        source  = settings["source"] if settings["source"].startswith("ADF") else "ADF"
        count   = 99
        if settings["multi_target"]:
            count = max(1, min(99, settings["multi_target"] - settings["page_count"]))
        self._log_safe(f"ADF-Einzug ({source}, {settings['dpi']} dpi) …")
        cancelled = False
        rc, err = 0, ""
        try:
            rc, _out, err = self._run(
                self._scan_cmd(None, settings, source=source, batch=pattern,
                               batch_count=count), timeout=3600)
        except Cancelled:
            cancelled = True    # bereits eingezogene Seiten behalten
        pages, skipped = [], 0
        for p in sorted(Path(tmpdir).glob("page_*.tiff")):
            try:
                with Image.open(p) as im:
                    im.load()   # unvollständige letzte Datei erkennen
                    blank = settings["skip_blank"] and is_blank_page(im)
            except (OSError, SyntaxError, ValueError):
                p.unlink(missing_ok=True)
                continue
            if blank:
                p.unlink(missing_ok=True)
                skipped += 1
                continue
            self._postprocess(str(p), settings)
            pages.append(str(p))
        # SANE: returncode 7 = keine weiteren Seiten im ADF (kein Fehler)
        if not pages and not skipped:
            if cancelled:
                raise Cancelled()
            if rc not in (0, 7):
                raise RuntimeError(f"Code {rc}: {self._tool_error(err)}")
            raise RuntimeError("Keine Seiten eingezogen. Liegt Papier im Einzug?")
        if rc not in (0, 7):
            self._log_safe(f"ADF-Warnung (Code {rc}): {self._tool_error(err)}", "warn")
        note = f", {skipped} leere übersprungen" if skipped else ""
        note += ", danach abgebrochen" if cancelled else ""
        return pages, note

    # ── Dateien als Seiten öffnen ─────────────────────────────────────────────
    def _ask_files(self, title: str, action: str = "Öffnen", image: bool = False) -> list[str]:
        """Dateien wählen. Ansicht, Größe und Ordner bleiben für das nächste Mal."""
        # Unterschrift oder Logo liegen meist woanders als die Dokumente.
        key = "image_dir" if image else "folder"
        state = {k: v for k, v in self._open_state.items() if k != "image_dir"}
        files = ask_open_files(self, title, state, str(self._open_state.get(key) or self._save_dir()),
                               multiple=not image, images_only=image, action=action,
                               save_dir=self._save_dir())
        folders = {k: self._open_state[k] for k in ("folder", "image_dir") if k in self._open_state}
        if state.get("folder"):
            folders[key] = state["folder"]
        self._open_state = {**state, **folders}
        save_config(self._collect())
        return files

    def _open_files(self):
        """Dateien öffnen. Vorhandene Seiten werden nur nach Rückfrage ersetzt."""
        if self.busy: return
        files = self._ask_files("Bilder oder PDF öffnen")
        if files:
            self.open_paths(files)

    def _insert_files(self):
        """Dateien hinter der markierten Seite einfügen, sonst am Ende."""
        if self.busy: return
        files = self._ask_files("Bilder oder PDF als Seiten hinzufügen", "Hinzufügen")
        if files:
            self._start_import(files)

    def open_paths(self, files: list[str]) -> None:
        if self.busy: return
        replace = False
        if self.pages:
            replace = messagebox.askyesnocancel(
                "Datei öffnen",
                f"Es sind schon {len(self.pages)} Seite(n) geladen.\n\n"
                "Ja: vorhandene Seiten ersetzen\n"
                "Nein: Datei zu den Seiten hinzufügen")
            if replace is None: return
        self._start_import(files, replace)

    def _start_import(self, files: list[str], replace: bool = False) -> None:
        if self.busy: return
        self._cc.commit_text()
        passwords = {}
        for file in files:
            if file.lower().endswith(".pdf"):
                password = self._ask_pdf_password(file)
                if password is None:
                    self._log(f"{Path(file).name} übersprungen: kein Passwort", "warn")
                    continue
                passwords[file] = password
        files = [f for f in files if f in passwords or not f.lower().endswith(".pdf")]
        if not files: return
        at = self._active_idx + 1 if self._is_page_active() else None
        self._start_job(self._t_import, files, passwords, at, replace)

    def _ask_pdf_password(self, file: str) -> "str | None":
        """Passwort zum Öffnen, "" wenn keines nötig ist, None bei Abbruch."""
        import pikepdf
        password, prompt = "", f"{Path(file).name} ist geschützt.\nPasswort:"
        while True:
            try:
                with pikepdf.Pdf.open(file, password=password):
                    return password
            except pikepdf.PasswordError:
                password = simpledialog.askstring("PDF öffnen", prompt, show="•", parent=self)
                if password is None:
                    return None
                prompt = f"Das Passwort passt nicht.\n{Path(file).name}\nPasswort:"
            except Exception:
                return ""       # beschädigte Datei: der Import meldet den Fehler

    @staticmethod
    def _pdf_dpi(source: str) -> int:
        """300 dpi, bei Plänen und Postern weniger, damit der Speicher reicht."""
        import pikepdf
        try:
            with pikepdf.Pdf.open(source) as pdf:
                inches = max(max(abs(float(p.mediabox[2]) - float(p.mediabox[0])),
                                 abs(float(p.mediabox[3]) - float(p.mediabox[1])))
                             * float(p.obj.get("/UserUnit", 1)) / 72 for p in pdf.pages)
            return max(30, min(300, int(10000 / inches)))
        except (pikepdf.PdfError, ValueError, ZeroDivisionError, TypeError):
            return 300

    def _import_pdf(self, source: str, password: str = "") -> list[str]:
        folder = tempfile.mkdtemp(prefix="pdf_", dir=self._workdir)
        if password:
            # Entsperrte Arbeitskopie: das Passwort erscheint so in keiner Befehlszeile.
            import pikepdf
            unlocked = os.path.join(folder, "offen.pdf")
            with pikepdf.Pdf.open(source, password=password) as pdf:
                pdf.save(unlocked)
            source = unlocked
        dpi = self._pdf_dpi(source)
        cmd = ["pdftoppm", "-r", str(dpi), "-tiff", "-tiffcompression", "lzw"]
        rc, _out, err = self._run(cmd + [source, os.path.join(folder, "p")], timeout=1800)
        files = sorted(Path(folder).glob("p-*.tif"),
                       key=lambda p: int(p.stem.rsplit("-", 1)[1]))
        if rc != 0 or not files:
            raise RuntimeError(self._tool_error(err, "PDF konnte nicht gelesen werden"))
        pages = []
        for file in files:
            with Image.open(file) as im:
                img = im.convert("RGB")
            # Farbe der Vorlage behalten, unabhängig vom Farbmodus des Scanners.
            if not overlay_has_color(img):
                img = img.convert("L")
            save_tiff(img, str(file), dpi)      # Auflösung sicher eintragen
            pages.append(str(file))
        if password:
            os.remove(source)
        return pages

    def _import_image(self, source: str) -> list[str]:
        pages = []
        with Image.open(source) as im:
            for frame in ImageSequence.Iterator(im):
                img = ImageOps.exif_transpose(frame)
                if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
                    rgba = img.convert("RGBA")
                    img = Image.new("RGB", rgba.size, "white")
                    img.paste(rgba, mask=rgba.getchannel("A"))
                elif img.mode not in ("1", "L", "RGB"):
                    img = img.convert("RGB")
                else:
                    img = img.copy()
                long_side = max(img.size)
                dpi = image_dpi(frame, None)
                # Fotos tragen oft keine oder eine unsinnige Auflösung:
                # dann die lange Kante auf A4-Länge legen.
                if not dpi or not 100 <= long_side / dpi * 25.4 <= 450:
                    dpi = max(30, round(long_side / (A4_H_MM / 25.4)))
                out = self._tmp("import")
                save_tiff(img, out, dpi)
                pages.append(out)
        return pages

    def _t_import(self, files, passwords, at=None, replace=False):
        pages, failed, cancelled = [], [], False
        try:
            for file in files:
                self._log_safe(f"Öffne {Path(file).name} …")
                try:
                    if file.lower().endswith(".pdf"):
                        pages += self._import_pdf(file, passwords.get(file, ""))
                    else:
                        pages += self._import_image(file)
                except Cancelled:
                    raise
                except Exception as e:
                    failed.append(Path(file).name)
                    self._log_safe(f"✗ {Path(file).name}: {e}", "err")
        except Cancelled:
            cancelled = True
            self._log_safe("Öffnen abgebrochen", "warn")
        finally:
            def done():
                if replace and cancelled:
                    # Alte Seiten behalten, halb geöffnete Dateien verwerfen.
                    for page in pages:
                        self._forget_page_files(page)
                    pages.clear()
                if replace and pages:
                    self._remove_paths(list(self.pages))
                    self._add_pages(pages, 0)
                else:
                    self._add_pages(pages, at)
                if pages:
                    if len(files) == 1 and self.pages == pages:
                        # Unverändert geöffnet: das Original liegt ja auf der Platte.
                        self._mark_saved({p: [] for p in pages})
                    self._log(f"✓ {len(pages)} Seite(n) aus Dateien übernommen", "ok")
                if failed:
                    messagebox.showwarning(
                        "Datei öffnen", "Nicht lesbar:\n" + "\n".join(failed))
                self._busy(False)
            self._ui(done)

    # ── Schnell-Scan ──────────────────────────────────────────────────────────
    def _quick_scan(self):
        if self.busy: return
        self._cc.commit_text()
        self._start_job(self._t_quick, self._snapshot_runtime_settings(), self._collect())

    def _t_quick(self, settings, config_snapshot):
        try:
            self._log_safe(f"⚡ Schnell-Scan ({settings['dpi']} dpi) …")
            if settings["source"].startswith("ADF"):
                pages, _note = self._scan_stack({**settings, "multi_target": 0})
                if not pages:
                    raise RuntimeError("Nur leere Seiten eingezogen")
            else:
                pages = [self._scan_one(settings, "qs")]
            self._ui(lambda: self._add_pages(pages))
            os.makedirs(settings["save_dir"], exist_ok=True)
            # Das PDF enthält nur die eben gescannten Seiten, keine älteren.
            self._make_pdf(self._auto_path(settings), settings, config_snapshot, pages, {})
        except BaseException as e:
            self._job_failed("Schnell-Scan", e)
            if not isinstance(e, Cancelled):
                self._ui(lambda error=str(e): messagebox.showerror("Schnell-Scan", error))
        finally:
            self._ui(lambda: self._busy(False))

    def _auto_path(self, settings=None):
        if settings is None:
            settings = self._snapshot_runtime_settings()
        pfx = settings.get("prefix") or settings["scan_date"].strftime("%Y-%m-%d")
        d   = settings["save_dir"]
        base = os.path.join(d, f"{pfx}.pdf")
        if not os.path.exists(base): return base
        for i in range(1, 10000):
            c = os.path.join(d, f"{pfx}_{i:03d}.pdf")
            if not os.path.exists(c): return c
        raise RuntimeError("Zu viele Dateien mit gleichem Namen im Speicherordner")

    # ── PDF speichern ─────────────────────────────────────────────────────────
    def _save_pdf(self, only: "int | None" = None):
        pages = self._pages_to_save(only)
        if not pages: return
        settings = self._snapshot_runtime_settings()
        path = self._ask_target("PDF speichern", settings, [("PDF", (".pdf",))])
        if not path: return
        if only is not None:
            settings["clear_after_save"] = False    # die übrigen Seiten bleiben liegen
        annotations = copy.deepcopy({p: self._annotations.get(p, []) for p in pages})
        self._start_job(self._t_save, path, settings, self._collect(), pages, annotations)

    # ── Seiten als Bilder speichern ───────────────────────────────────────────
    def _save_images(self, only: "int | None" = None):
        """Seiten mit Markierungen, Text und Bildern als Bilddateien speichern."""
        pages = self._pages_to_save(only)
        if not pages: return
        settings = self._snapshot_runtime_settings()
        # Mehrere Seiten bekommen Nummern, die Rückfrage dazu folgt unten.
        path = self._ask_target("Seiten als Bild speichern", settings,
                                [("PNG", (".png",)), ("JPEG", (".jpg", ".jpeg")),
                                 ("TIFF", (".tif", ".tiff"))], confirm=len(pages) == 1)
        if not path: return
        target = Path(path)
        targets = [target]
        if len(pages) > 1:
            targets = [target.with_name(f"{target.stem}-{i:02d}{target.suffix}")
                       for i in range(1, len(pages) + 1)]
            # Der Dateidialog hat nur nach dem Namen ohne Nummer gefragt.
            existing = [t.name for t in targets if t.exists()]
            if existing and not messagebox.askyesno(
                    "Dateien überschreiben",
                    f"{len(existing)} Datei(en) gibt es schon, zum Beispiel {existing[0]}.\n"
                    "Überschreiben?"):
                return
        annotations = copy.deepcopy({p: self._annotations.get(p, []) for p in pages})
        fallback = self._cfg_int(settings["dpi"], 300, 50, 2400)
        self._start_job(self._t_save_images, pages, targets, annotations, fallback)

    def _pages_to_save(self, only: "int | None" = None) -> list[str]:
        """Zu speichernde Seiten: alle oder nur eine. Leer, wenn es nicht geht."""
        if self.busy: return []
        self._cc.commit_text()
        if not self.pages:
            messagebox.showwarning("Keine Seiten", "Zuerst Seiten scannen oder Dateien öffnen.")
        return list(self.pages) if only is None else self.pages[only:only + 1]

    def _ask_target(self, title, settings, formats, confirm=True) -> str:
        """Zieldatei erfragen. Die Endung passt immer zu einem der Formate."""
        path = ask_save_file(self, title, self._save_state, settings["save_dir"],
                             settings["prefix"] or self.scan_date.strftime("%Y-%m-%d"),
                             formats, confirm)
        if path:
            self.dir_var.set(str(Path(path).parent))
        save_config(self._collect())
        return path

    def _t_save_images(self, pages, targets, annotations, fallback):
        try:
            for page, target in zip(pages, targets):
                if self._cancel.is_set():
                    raise Cancelled()
                src = self._bake_annotations(page, annotations[page], fallback)
                # Erst vollständig schreiben, dann an den Zielort verschieben.
                part = self._tmp("bildexport", target.suffix.lower())
                try:
                    with Image.open(src) as im:
                        dpi = image_dpi(im, fallback)
                        img = im.copy()
                    if target.suffix.lower() in (".jpg", ".jpeg"):
                        if img.mode not in ("L", "RGB"):
                            img = img.convert("L" if img.mode == "1" else "RGB")
                        img.save(part, quality=95, dpi=(dpi, dpi))
                    elif target.suffix.lower() == ".png":
                        img.save(part, dpi=(dpi, dpi))
                    else:
                        save_tiff(img, part, dpi)
                    shutil.copyfile(part, target)
                finally:
                    os.remove(part)
                    if src != page:
                        os.remove(src)
            where = targets[0].name if len(targets) == 1 else f"{targets[0].name} bis {targets[-1].name}"
            self._log_safe(f"✓ Als Bild gespeichert: {where}", "ok")
            self._ui(lambda: self._mark_saved(annotations))
        except BaseException as e:
            self._job_failed("Bilder speichern", e)
            if not isinstance(e, Cancelled):
                self._ui(lambda error=str(e): messagebox.showerror("Fehler", error))
        finally:
            self._ui(lambda: self._busy(False))

    def _t_save(self, path, settings, config_snapshot, pages, annotations):
        try:
            self._make_pdf(path, settings, config_snapshot, pages, annotations)
        except BaseException as e:
            self._job_failed("OCR/PDF", e)
            if not isinstance(e, Cancelled):
                self._ui(lambda error=str(e): messagebox.showerror("Fehler", error))
        finally:
            self._ui(lambda: self._busy(False))

    def _make_pdf(self, out_path, settings, config_snapshot, pages, annotations):
        """OCR aller Seiten, zusammenfügen, verkleinern, Metadaten, speichern.

        Läuft im Worker-Thread. Die Zieldatei entsteht erst, wenn alles fertig ist.
        """
        lang      = settings["lang"]
        scan_date = settings["scan_date"]
        fallback  = self._cfg_int(settings["dpi"], 300, 50, 2400)
        tmpdir    = tempfile.mkdtemp(prefix="ocr_", dir=self._workdir)
        n         = len(pages)
        workers   = max(1, min(n, 4, (os.cpu_count() or 2) // 2))
        # Mehrere Seiten gleichzeitig: dann je Tesseract-Prozess nur ein Thread.
        env       = dict(os.environ, OMP_THREAD_LIMIT="1") if workers > 1 else None
        ocr       = settings["ocr"]
        save_txt  = ocr and settings["save_txt"]
        outputs   = ["pdf", "txt"] if save_txt else ["pdf"]
        baked     = []

        def ocr_page(i):
            src = self._bake_annotations(pages[i], annotations.get(pages[i]), fallback)
            if src != pages[i]:
                baked.append(src)
            with Image.open(src) as im:
                dpi = image_dpi(im, fallback)
            stem = os.path.join(tmpdir, f"p{i:04d}")
            if not ocr:
                if self._cancel.is_set():
                    raise Cancelled()
                image_to_pdf(src, stem + ".pdf", dpi)
                return stem
            rc, _out, err = self._run(
                ["tesseract", src, stem, "-l", lang, "--dpi", str(dpi)] + outputs,
                timeout=900, env=env)
            if rc != 0 or not os.path.exists(stem + ".pdf"):
                raise RuntimeError(f"Tesseract Seite {i+1}: {self._tool_error(err)}")
            self._log_safe(f"  Seite {i+1}/{n} erkannt")
            return stem

        try:
            self._log_safe(f"OCR … ({lang}, {n} Seite(n))" if ocr
                           else f"PDF ohne Texterkennung … ({n} Seite(n))")
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                stems = list(pool.map(ocr_page, range(n)))
            except BaseException:
                self._abort_procs()     # übrige Seiten nicht mehr zu Ende rechnen
                raise
            finally:
                pool.shutdown(wait=True)

            result = os.path.join(tmpdir, "result.pdf")
            self._merge([stem + ".pdf" for stem in stems], result)
            # Der Text stammt aus dem fertigen PDF, Geschwärztes kommt darin nicht vor.
            text = pdf_plain_text(result) if ocr and settings["meta_auto"] else ""
            if settings["quality"] != "original":
                result = self._compress(result, settings["quality"], tmpdir)
            described = {}
            try:
                described = self._set_pdf_metadata(result, settings, Path(out_path).stem, text)
            except Exception as e:
                self._log_safe(f"⚠  PDF-Metadaten konnten nicht geschrieben werden: {e}", "warn")
            if self._cancel.is_set():
                raise Cancelled()
            replaced = os.path.exists(out_path)
            shutil.move(result, out_path)
            if save_txt:
                text = "".join(Path(stem + ".txt").read_text(encoding="utf-8", errors="replace")
                               for stem in stems)
                target = txt = Path(out_path).with_suffix(".txt")
                # Eine .txt ohne zugehöriges PDF gehört jemand anderem.
                number = 0
                while not replaced and target.exists():
                    number += 1
                    target = txt.with_name(f"{txt.stem}_{number:03d}.txt")
                target.write_text(text, encoding="utf-8")
                self._log_safe(f"✓ Text: {target.name}", "ok")
            # Dateisystem-Zeitstempel (atime + mtime) auf scan_date setzen,
            # damit Nemo und andere Dateimanager das korrekte Datum anzeigen.
            try:
                ts = datetime(scan_date.year, scan_date.month, scan_date.day).timestamp()
                os.utime(out_path, (ts, ts))
            except (OSError, OverflowError, ValueError) as e:
                self._log_safe(f"⚠  Dateidatum konnte nicht gesetzt werden: {e}", "warn")
            size = os.path.getsize(out_path) / 1024
            detail = f"{n} Seite(n)  ·  " + (f"{size/1024:.1f} MB" if size >= 1024 else f"{size:.0f} KB")
            self._log_safe(f"✓ PDF: {Path(out_path).name}  ({detail})", "ok")
            save_config(config_snapshot)

            def done():
                self._mark_saved({p: annotations.get(p, []) for p in pages})
                if settings["clear_after_save"]:
                    self._remove_paths(pages)
                self._done_dialog(out_path, detail, described)
            self._ui(done)
        finally:
            for f in baked:
                try: os.remove(f)
                except OSError: pass
            shutil.rmtree(tmpdir, ignore_errors=True)

    def _compress(self, source: str, quality: str, tmpdir: str) -> str:
        """PDF mit Ghostscript verkleinern. Bei Problemen bleibt das Original."""
        out = os.path.join(tmpdir, "compressed.pdf")
        self._log_safe("Verkleinere PDF …")
        try:
            rc, _out, err = self._run(
                ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite",
                 "-dCompatibilityLevel=1.6", f"-dPDFSETTINGS=/{quality}",
                 f"-sOutputFile={out}", source], timeout=1800)
        except RuntimeError as e:
            self._log_safe(f"⚠  PDF nicht verkleinert: {e}", "warn")
            return source
        if rc != 0 or not os.path.exists(out):
            self._log_safe(f"⚠  PDF nicht verkleinert: {self._tool_error(err)}", "warn")
            return source
        before, after = os.path.getsize(source), os.path.getsize(out)
        if after >= before:
            self._log_safe("PDF war bereits kleiner als die verkleinerte Fassung, Original behalten")
            return source
        self._log_safe(f"PDF verkleinert: {before/1024:.0f} KB → {after/1024:.0f} KB")
        return out

    def _done_dialog(self, path: str, detail: str, described: dict[str, str]) -> None:
        """Abschlussmeldung mit direktem Zugriff auf Datei und Ordner."""
        dlg = tk.Toplevel(self)
        dlg.title("Fertig")
        dlg.configure(bg=PANEL)
        dlg.resizable(False, False)
        dlg.transient(self)
        tk.Label(dlg, text="✓  PDF gespeichert", bg=PANEL, fg=GREEN,
                 font=(UI_FONT, -17, "bold")).pack(anchor="w", padx=22, pady=(18, 6))
        tk.Label(dlg, text=path, bg=PANEL, fg=TEXT, font=(UI_FONT, -14),
                 wraplength=560, justify="left").pack(anchor="w", padx=22)
        tk.Label(dlg, text=detail, bg=PANEL, fg=SUB,
                 font=(UI_FONT, -13)).pack(anchor="w", padx=22, pady=(6, 10))
        lines = [f"{label}: {described[key]}" for key, label in
                 (("title", "Titel"), ("subject", "Betreff"), ("keywords", "Stichwörter"))
                 if described.get(key)]
        if lines:
            tk.Label(dlg, text="\n".join(lines), bg=PANEL, fg=TEXT, font=(UI_FONT, -13),
                     wraplength=560, justify="left").pack(anchor="w", padx=22, pady=(0, 14))
        bf = tk.Frame(dlg, bg=PANEL); bf.pack(padx=18, pady=(0, 16))
        bk = dict(relief="flat", font=(UI_FONT, -14, "bold"), cursor="hand2", pady=6, padx=14)
        tk.Button(bf, text="PDF öffnen", bg=ACCENT, fg=BLUE,
                  command=lambda: open_external(path), **bk).pack(side="left", padx=4)
        tk.Button(bf, text="Ordner öffnen", bg=ACCENT, fg=BLUE,
                  command=lambda: open_external(str(Path(path).parent)), **bk
                  ).pack(side="left", padx=4)
        tk.Button(bf, text="Angaben ändern", bg=ACCENT, fg=BLUE,
                  command=lambda: (dlg.destroy(), self._edit_pdf_info(path)), **bk
                  ).pack(side="left", padx=4)
        ok = tk.Button(bf, text="OK", bg=BLUE, fg=BG, command=dlg.destroy, **bk)
        ok.pack(side="left", padx=4)
        for key in ("<Return>", "<KP_Enter>", "<Escape>"):
            dlg.bind(key, lambda _e: dlg.destroy())
        scale_dialog(dlg)
        self._center(dlg)
        ok.focus_set()

    def _set_pdf_metadata(self, path, settings, stem, text) -> dict[str, str]:
        """Schreibt die Angaben in die fertige Datei und gibt sie zurück.

        CreationDate kommt immer aus dem Scan-Datum. Leere Felder füllt auf Wunsch
        die Automatik aus Dateiname, Datum und erkanntem Text.
        """
        try:
            import pikepdf
        except ImportError:
            self._log_safe("⚠  PDF-Metadaten: pikepdf ist nicht installiert", "warn")
            return {}
        fields = {key: settings[f"meta_{key}"].strip() for key in INFO_KEYS}
        extra = {}
        if settings["meta_auto"]:
            found = describe_document(text, stem, settings["scan_date"])
            for key in ("title", "subject"):
                fields[key] = fields[key] or found[key]
            fields["keywords"] = join_keywords(
                split_keywords(fields["keywords"]) + split_keywords(found["keywords"]))
            fields["creator"] = fields["creator"] or "Scanner OCR PDF"
            engine = f"{tesseract_version()}, " if settings["ocr"] else ""
            fields["producer"] = fields["producer"] or f"{engine}pikepdf {pikepdf.__version__}"
            extra = dict(found["facts"])
        lang = "" if not settings["ocr"] else "en" if settings["lang"] == "eng" else "de-DE"
        write_pdf_info(path, fields, created=settings["scan_date"],
                       trapped=settings["meta_trapped"], lang=lang, extra=extra)
        return fields

    @staticmethod
    def _merge(parts, out):
        """Seiten-PDFs verlustfrei zusammenfügen."""
        if len(parts) == 1:
            shutil.copyfile(parts[0], out)
            return
        try:
            import pikepdf
        except ImportError:
            # Ghostscript schreibt die Bilder neu, daher nur als Ausweichlösung.
            r = subprocess.run(
                ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite",
                 f"-sOutputFile={out}"] + list(parts),
                capture_output=True, timeout=900)
            if r.returncode != 0:
                raise RuntimeError("PDF-Seiten konnten nicht zusammengefügt werden.")
            return
        from contextlib import ExitStack
        with ExitStack() as stack:
            merged = stack.enter_context(pikepdf.Pdf.new())
            for part in parts:
                # Quelle bleibt bis nach dem Speichern geöffnet.
                merged.pages.extend(stack.enter_context(pikepdf.Pdf.open(part)).pages)
            merged.save(out)


# ── Start ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    start_hang_watchdog(CONFIG_DIR / "hang.log")
    app = App()
    app.after(200, app._query_sources)
    # Dateien aus «Öffnen mit» oder von der Befehlszeile
    missing = [text for tool, text in (
        ("scanimage", "scanimage (Paket sane-utils): Scannen"),
        ("tesseract", "tesseract (Pakete tesseract-ocr, tesseract-ocr-deu): Texterkennung"),
        ("pdftoppm", "pdftoppm (Paket poppler-utils): PDF öffnen"),
        ("gs", "gs (Paket ghostscript): kleinere PDF-Dateien")) if not shutil.which(tool)]
    if missing:
        # Der Rest bleibt nutzbar, etwa Dateien bearbeiten ohne Scanner.
        app.after(600, lambda: messagebox.showwarning(
            "Programme fehlen", "Nicht installiert, die Funktion geht deshalb nicht:\n\n"
            + "\n".join(missing)))
    paths = [os.path.abspath(p) for p in sys.argv[1:]]
    if paths:
        app.after(300, lambda: app.open_paths(paths))
    app.mainloop()
