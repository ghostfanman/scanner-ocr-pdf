#!/usr/bin/env python3


import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import subprocess, threading, os, sys, tempfile, shutil, json, copy
from collections import deque
from pathlib import Path
from datetime import datetime, date
from typing import Any
import calendar

try:
    from PIL import Image, ImageTk, ImageEnhance, ImageOps, ImageFilter
except ImportError:
    sys.exit("Fehler: Pillow fehlt  →  pip install pillow")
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
    # PDF-Komprimierung via Ghostscript: "none" | "printer" | "ebook" | "screen"
    "pdf_compression": "ebook",
    # Graustufen/S-W Auto-Enhancement (Autokontrast + Schärfen)
    "auto_enhance":    False,
    # TIFF LZW-Komprimierung für Temp-Dateien (spart Plattenplatz, minimal langsamer)
    "tiff_compress":   True,
    # Persistente Liste bewährter Scanner: [{"device": "...", "desc": "..."}, …]
    "known_devices": [
        {"device": "escl:https://192.0.2.10:443",
         "desc":   "Beispielgerät, im Bereich Scanner ersetzen"}
    ],
}

def load_config() -> dict[str, Any]:
    try:
        if CONFIG_FILE.exists():
            stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            merged = copy.deepcopy(DEFAULTS)
            merged.update(stored)
            # Migration: sicherstellen, dass alle known_devices-Einträge "desc" haben
            for entry in merged.get("known_devices", []):
                entry.setdefault("desc", "")
            return merged
    except json.JSONDecodeError as e:
        print(f"⚠  Config-Datei ungültig ({CONFIG_FILE}): {e} — Standardwerte aktiv")
    except OSError as e:
        print(f"⚠  Config-Lesen fehlgeschlagen ({CONFIG_FILE}): {e} — Standardwerte aktiv")
    return copy.deepcopy(DEFAULTS)

def save_config(cfg: dict[str, Any]) -> None:
    # Atomares Schreiben: erst Temp-Datei befüllen, dann rename – kein korrupter
    # Zustand bei Prozess-Absturz während des Schreibens (POSIX: rename() ist atomar).
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CONFIG_FILE)
    except OSError as e:
        print(f"Config-Fehler: {e}")

# ── Farben  (Apple Human Interface Guidelines – Dark Mode) ───────────────────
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
        self.grab_set()
        self._build()
        self.wait_window()

    def _build(self):
        nav = tk.Frame(self, bg=PANEL)
        nav.pack(fill="x", padx=10, pady=(12, 4))
        tk.Button(nav, text="◀", command=self._prev, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, 11), cursor="hand2").pack(side="left")
        self._lbl = tk.Label(nav, text="", bg=PANEL, fg=TEXT,
                             font=(UI_FONT, 11, "bold"), width=18, anchor="center")
        self._lbl.pack(side="left", expand=True)
        tk.Button(nav, text="▶", command=self._next, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, 11), cursor="hand2").pack(side="right")
        self._grid_f = tk.Frame(self, bg=PANEL)
        self._grid_f.pack(padx=10, pady=(0, 6))
        yf = tk.Frame(self, bg=PANEL); yf.pack(pady=(0, 10))
        tk.Label(yf, text="Jahr:", bg=PANEL, fg=SUB, font=(UI_FONT, 9)).pack(side="left", padx=4)
        self._yv = tk.StringVar(value=str(self._cur.year))
        tk.Entry(yf, textvariable=self._yv, width=6, bg=ACCENT, fg=TEXT,
                 insertbackground=BLUE, font=(UI_FONT, 10), relief="flat").pack(side="left")
        tk.Button(yf, text="→", command=self._jump, bg=ACCENT, fg=BLUE,
                  relief="flat", font=(UI_FONT, 10), cursor="hand2").pack(side="left", padx=4)
        self._render()

    def _render(self):
        for w in self._grid_f.winfo_children(): w.destroy()
        self._lbl.config(text=self._cur.strftime("%B %Y"))
        for c, d in enumerate(["Mo","Di","Mi","Do","Fr","Sa","So"]):
            tk.Label(self._grid_f, text=d, bg=PANEL,
                     fg=BLUE if c < 5 else RED,
                     font=(UI_FONT, 9, "bold"), width=3).grid(row=0, column=c)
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
                          relief="flat", font=(UI_FONT, 10), width=3, cursor="hand2",
                          command=lambda d=day: self._pick(d)
                          ).grid(row=r+1, column=c, padx=1, pady=1)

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
            self._cur = self._cur.replace(year=y,
                          day=min(self._cur.day, calendar.monthrange(y, self._cur.month)[1]))
            self._render()
        except ValueError: pass

    def _pick(self, day):
        self.result = self._cur.replace(day=day)
        self.destroy()


# ─────────────────────────────────────────────────────────────────────────────
# Hilfsfunktion: Gerät tatsächlich anpingen
# ─────────────────────────────────────────────────────────────────────────────
def probe_device(dev: str, timeout: int = 10) -> tuple[bool, str]:
    """
    Prüft ob ein SANE-Gerät wirklich erreichbar und ansprechbar ist.

    Strategie: `scanimage --device=DEV -A` fragt die Geräte-Optionen ab –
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
        if any(kw in out for kw in ("--resolution", "--mode", "--source",
                                     "scanner", "option")):
            return True, "Gerät antwortet"
        return False, out[:120] or "Keine Antwort"
    except subprocess.TimeoutExpired:
        return False, f"Timeout ({timeout} s)"
    except Exception as ex:
        return False, str(ex)[:80]


# ─────────────────────────────────────────────────────────────────────────────
# Scanner-Suche  –  zweiphasig: Aufzählung + Erreichbarkeits-Probe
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
        self.grab_set()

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

        self._build()
        self._start_search()

    # ── UI aufbauen ───────────────────────────────────────────────────────────
    def _build(self):
        # Header
        hdr = tk.Frame(self, bg=ACCENT, height=48)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        tk.Label(hdr, text="SCANNER SUCHEN & PRÜFEN",
                 bg=ACCENT, fg=BLUE, font=(UI_FONT, 12, "bold")
                 ).pack(side="left", padx=16, pady=10)
        tk.Label(hdr, text="Phase 1: Aufzählung  ·  Phase 2: Erreichbarkeit",
                 bg=ACCENT, fg=SUB, font=(UI_FONT, 8)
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
                     font=(UI_FONT, 8)).pack(side="left")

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
            font=(UI_FONT, 9), relief="flat", bd=0,
            yscrollcommand=sb.set, activestyle="none",
            height=9, exportselection=False)
        sb.config(command=self._lst.yview)
        self._lst.pack(fill="both", expand=True, padx=4, pady=4)
        self._lst.bind("<Double-Button-1>", lambda _e: self._select_and_use())

        # Statuszeile
        self._status = tk.Label(
            self, text="Starte Suche …",
            bg=PANEL, fg=YELLOW, font=(UI_FONT, 9))
        self._status.pack(pady=(0, 4))

        # Buttons
        bf = tk.Frame(self, bg=PANEL); bf.pack(pady=(2, 12))
        bk = dict(relief="flat", font=(UI_FONT, 9, "bold"),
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
                  font=(UI_FONT, 9), cursor="hand2",
                  pady=6, padx=16).pack(side="left", padx=4)

    # ── Phase 1: Aufzählung ───────────────────────────────────────────────────
    def _start_search(self):
        """Setzt alles zurück und startet Phase 1 in einem Thread."""
        self._devices = []
        self._probe_done = 0
        self._probe_total = 0
        self._lst.delete(0, "end")
        self._probe_bar["value"] = 0
        self._lst.insert("end", "  ⏳  Suche läuft  (scanimage -L) …")
        self._lst.itemconfig("end", fg=SUB)
        self._status.config(text="Phase 1: Geräte aufzählen …", fg=YELLOW)
        threading.Thread(target=self._t_enumerate, daemon=True).start()

    def _t_enumerate(self):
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
                    found.append((dev, desc))
        except subprocess.TimeoutExpired:
            self.after(0, lambda: self._status.config(
                text="Timeout bei scanimage -L", fg=RED))
            return
        except FileNotFoundError:
            self.after(0, lambda: self._status.config(
                text="scanimage nicht gefunden – SANE installiert?", fg=RED))
            return
        except OSError as ex:
            self.after(0, lambda: self._status.config(
                text=f"Fehler: {ex}", fg=RED))
            return

        self.after(0, lambda f=found: self._on_enumerated(f))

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
                                   "status": st, "info": ""})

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
                args=(dev,),
                daemon=True).start()

    # ── Phase 2: Erreichbarkeits-Probe ────────────────────────────────────────
    def _t_probe(self, dev: str):
        """Thread: ein Gerät anpingen, Ergebnis zurück an Hauptthread."""
        ok, info = probe_device(dev, timeout=10)
        self.after(0, lambda d=dev, o=ok, i=info: self._on_probe_result(d, o, i))

    def _on_probe_result(self, dev: str, ok: bool, info: str):
        """Hauptthread: Probe-Ergebnis einarbeiten, Listbox aktualisieren."""
        for entry in self._devices:
            if entry["dev"] != dev: continue
            entry["info"] = info
            # Status überschreiben – außer aktiv/bekannt bleibt der eigene Status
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
            ok_count   = sum(1 for e in self._devices
                             if e["status"] in ("ok", "active", "known"))
            fail_count = sum(1 for e in self._devices if e["status"] == "fail")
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
        if not self._on_add_known:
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
        dlg.grab_set()
        dlg.transient(self)

        # Icon + Headline
        hf = tk.Frame(dlg, bg=PANEL); hf.pack(fill="x", padx=20, pady=(18, 6))
        tk.Label(hf, text="✓", bg=PANEL, fg=GREEN,
                 font=(UI_FONT, 22, "bold")).pack(side="left", padx=(0, 14))
        tf = tk.Frame(hf, bg=PANEL); tf.pack(side="left", fill="x")
        tk.Label(tf, text="Funktionsfähiger Scanner gefunden",
                 bg=PANEL, fg=GREEN,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w")
        tk.Label(tf, text="Das Gerät ist erreichbar und hat geantwortet.",
                 bg=PANEL, fg=TEXT,
                 font=(UI_FONT, 8)).pack(anchor="w")

        # Geräteinfo-Box
        gf = tk.Frame(dlg, bg=ACCENT,
                      highlightbackground=TEAL, highlightthickness=1)
        gf.pack(fill="x", padx=20, pady=(4, 12))
        tk.Label(gf, text=dev,
                 bg=ACCENT, fg=TEAL,
                 font=(UI_FONT, 9, "bold"),
                 anchor="w", padx=10, pady=6).pack(fill="x")
        if desc:
            tk.Label(gf, text=f"  {desc}",
                     bg=ACCENT, fg=SUB,
                     font=(UI_FONT, 8),
                     anchor="w", padx=10, pady=(0, 6)).pack(fill="x")

        tk.Label(dlg,
                 text="Soll dieses Gerät in die Liste der verwendeten\n"
                      "Scanner aufgenommen werden?",
                 bg=PANEL, fg=TEXT,
                 font=(UI_FONT, 9),
                 justify="center").pack(pady=(0, 14))

        bf = tk.Frame(dlg, bg=PANEL); bf.pack(pady=(0, 18))
        bk = dict(relief="flat", font=(UI_FONT, 9, "bold"),
                  cursor="hand2", pady=7, padx=20)

        def yes():
            self._on_add_known(dev, desc)
            self._known_devs[dev] = desc   # lokal merken → Symbol updaten
            self._redraw_list()
            dlg.destroy()

        def no():
            dlg.destroy()

        tk.Button(bf, text="  Ja, aufnehmen  ", command=yes,
                  bg=GREEN, fg=BG, **bk).pack(side="left", padx=8)
        tk.Button(bf, text="  Nein, überspringen  ", command=no,
                  bg=ACCENT, fg=SUB, **bk).pack(side="left", padx=8)

        # Fenster mittig über dem Dialog positionieren
        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width()  - dlg.winfo_width())  // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{px}+{py}")
        dlg.wait_window()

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

        # Selektion wiederherstellen – nur wenn vorher eine aktiv war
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
# CropCanvas  –  pixel-exakter Crop, normalisiert gespeichert
#
# _crop = (rx0, ry0, rx1, ry1) als Verhältnisse zum Bild [0..1].
# Niemals Pixel zwischengespeichert → korrekt bei jedem Zoom / HiDPI.
# Neu v4: _press() prüft ob Mausklick wirklich im Bild liegt;
#          crop_and_save() schneidet TIFF physisch zu.
# ─────────────────────────────────────────────────────────────────────────────
class CropCanvas(tk.Canvas):
    HANDLE = 7

    def __init__(self, master, on_change=None, **kw):
        super().__init__(master, **kw)
        self._on_change = on_change   # Callback(mm_tuple | None)

        self._orig = None   # PIL-Originalbild
        self._disp = None   # PIL nach Rotation
        self._tk   = None   # PhotoImage (GC-Schutz)
        self._rot  = 0

        self._ix = self._iy = 0
        self._iw = self._ih = 1
        self._zoom = 1.0

        self._crop = None   # (rx0, ry0, rx1, ry1) normalisiert | None
        self._drag = None   # Startpunkt normalisiert
        # Undo-Stack: speichert bis zu 20 vorherige Crop-Zustände (None = kein Crop)
        self._crop_history: deque[tuple[float, float, float, float] | None] = deque(maxlen=20)

        # ── Annotations ───────────────────────────────────────────────────────
        # Aktives Tool: None | "redact" | "erase" | "highlight" | "text"
        self._tool: str | None = None
        # Aktuelle Annotations-Liste (Referenz auf App._annotations[page])
        self._anns: list[dict] = []
        # Undo-Stack für Annotations: Snapshots der _anns-Liste
        self._ann_history: deque[list[dict]] = deque(maxlen=20)
        # Drag-Startpunkt für Annotation-Rechtecke
        self._ann_drag: tuple[float, float] | None = None
        # Aktive Highlight-Farbe
        self._hl_color: str = "#FFD60A"
        # Vorschau-Annotation während Drag
        self._ann_preview: dict | None = None

        # ── Inline-Texteingabe (kein Modal-Dialog, kein wait_window) ──────────
        # Der Benutzer klickt im Text-Modus auf das Bild → Entry-Widget erscheint
        # direkt an der Klickposition. Enter = bestätigen, Escape = abbrechen.
        self._text_entry:    tk.Entry | None = None   # das Entry-Widget
        self._text_entry_id: int | None      = None   # canvas.create_window()-ID
        self._text_rx: float = 0.0    # normalisierte Anker-X
        self._text_ry: float = 0.0    # normalisierte Anker-Y
        self._text_size:  int = 16    # Schriftgröße in pt (von App setzbar)
        self._text_color: str = "#000000"   # Farbe (von App setzbar) – Standard: Schwarz

        # ── Text-Drag (verschieben bestehender Text-Annotations) ──────────────
        self._text_drag_ann:    dict | None           = None
        self._text_drag_offset: tuple[float, float] | None = None

        self.bind("<ButtonPress-1>",   self._press)
        self.bind("<B1-Motion>",       self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>",          self._hover)
        self.bind("<Configure>",       lambda _e: self._render())
        self.bind("<Button-4>",        lambda _e: self._zoom_step(1.15))
        self.bind("<Button-5>",        lambda _e: self._zoom_step(1/1.15))
        self.bind("<Control-z>",       lambda _e: self._undo_all())
        self._render()

    # ── öffentliche API ───────────────────────────────────────────────────────
    def load(self, path: str | Path) -> None:
        try:
            self._orig = Image.open(str(path))
        except (OSError, SyntaxError) as e:
            print(f"CropCanvas.load: Bild nicht lesbar ({path}): {e}")
            self._orig = None
        self._rot  = 0
        self._crop = None
        self._crop_history.clear()
        self._ann_history.clear()
        self._anns = []
        self._ann_preview = None
        self._zoom = 1.0
        self._disp = self._orig
        self._render(); self._fire()

    def clear(self) -> None:
        self._orig = self._disp = None
        self._crop = None
        self._crop_history.clear()
        self._ann_history.clear()
        self._anns = []
        self._ann_preview = None
        self._render(); self._fire()

    def rotate(self, deg: int) -> None:
        if not self._orig: return
        self._rot  = (self._rot + deg) % 360
        self._disp = (self._orig if self._rot == 0
                      else self._orig.rotate(-self._rot, expand=True))
        self._push_history()        # Crop vor dem Reset merken
        self._crop = None           # Crop nach Rotation zurücksetzen
        self._render(); self._fire()

    def reset_crop(self) -> None:
        self._push_history()
        self._crop = None
        self._render(); self._fire()

    def zoom_in(self):  self._zoom_step(1.25)
    def zoom_out(self): self._zoom_step(1/1.25)
    def zoom_fit(self):
        self._zoom = 1.0; self._render()

    def _push_history(self) -> None:
        """Aktuellen Crop-Zustand auf den Undo-Stack legen."""
        self._crop_history.append(self._crop)

    def _undo_crop(self) -> None:
        """Letzten Crop-Zustand wiederherstellen (Ctrl+Z)."""
        if not self._crop_history:
            return
        self._crop = self._crop_history.pop()
        self._render(); self._fire()

    def _undo_all(self) -> None:
        """Ctrl+Z: Annotation zuerst, dann Crop."""
        if self._ann_history:
            self._anns.clear()
            self._anns.extend(self._ann_history.pop())
            self._render()
        elif self._crop_history:
            self._undo_crop()

    # ── Annotation-API ────────────────────────────────────────────────────────
    def set_annotations(self, anns: list[dict]) -> None:
        """Setzt die Annotations-Liste (Referenz) für die aktuelle Seite."""
        self._anns = anns
        self._ann_history.clear()
        self._ann_preview = None
        self._render()

    def set_text_props(self, size: int, color: str) -> None:
        """Schriftgröße und -farbe für das Inline-Text-Werkzeug setzen."""
        self._text_size  = size
        self._text_color = color

    def set_tool(self, tool: str | None) -> None:
        """Aktiviert ein Annotation-Tool ('redact','erase','highlight','text',None)."""
        self._cancel_text_entry()   # offenes Entry beim Werkzeugwechsel schließen
        self._text_drag_ann    = None
        self._text_drag_offset = None
        self._tool = tool
        cursors = {
            "redact":    "crosshair",
            "erase":     "crosshair",
            "highlight": "crosshair",
            "text":      "xterm",
        }
        self.config(cursor=cursors.get(tool, "crosshair"))

    def set_highlight_color(self, color: str) -> None:
        self._hl_color = color

    def _push_ann_history(self) -> None:
        """Speichert Snapshot der Annotations für Undo."""
        self._ann_history.append(copy.deepcopy(self._anns))

    def get_crop_mm(self):
        """(left_mm, top_mm, width_mm, height_mm) in A4-Koordinaten oder None."""
        if not self._crop: return None
        rx0, ry0, rx1, ry1 = self._crop
        pw = A4_H_MM if self._rot in (90, 270) else A4_W_MM
        ph = A4_W_MM if self._rot in (90, 270) else A4_H_MM
        l, t = round(rx0*pw, 1), round(ry0*ph, 1)
        w, h = round((rx1-rx0)*pw, 1), round((ry1-ry0)*ph, 1)
        if w < 3 or h < 3: return None
        return (l, t, w, h)

    def crop_and_save(self, path):
        """
        Schneidet _disp auf den gewählten Bereich zu und überschreibt path.
        Lädt das neue Bild danach automatisch.  Gibt True bei Erfolg zurück.
        """
        if not self._crop or not self._disp: return False
        rx0, ry0, rx1, ry1 = self._crop
        ow, oh = self._disp.size
        box = (max(0, int(rx0*ow)), max(0, int(ry0*oh)),
               min(ow, int(rx1*ow)), min(oh, int(ry1*oh)))
        if box[2] <= box[0] or box[3] <= box[1]: return False
        cropped = self._disp.crop(box)
        cropped.save(path, format="TIFF")
        # Canvas mit zugeschnittenem Bild neu laden
        self._orig = cropped
        self._disp = cropped
        self._rot  = 0
        self._crop = None
        self._zoom = 1.0
        self._render(); self._fire()
        return True

    def get_rotation(self): return self._rot

    def has_image(self) -> bool:
        """True wenn ein Bild geladen ist."""
        return self._disp is not None

    def has_crop(self) -> bool:
        """True wenn eine Crop-Auswahl aktiv ist."""
        return self._crop is not None

    # ── intern ────────────────────────────────────────────────────────────────
    def _zoom_step(self, f):
        self._zoom = max(0.2, min(6.0, self._zoom * f)); self._render()

    def _render(self):
        self.delete("all")
        cw = max(self.winfo_width(),  10)
        ch = max(self.winfo_height(), 10)
        if not self._disp:
            self.create_text(cw//2, ch//2,
                text="① Vorschau laden  oder  Seite scannen\n"
                     "② Bereich mit Maus ziehen\n"
                     "③  «SEITE BESCHNEIDEN»  klicken",
                fill=SUB, font=(UI_FONT, 12), justify="center")
            return

        ow, oh = self._disp.size
        fit   = min((cw - 8) / ow, (ch - 8) / oh)
        scale = fit * self._zoom
        iw    = max(1, round(ow * scale))
        ih    = max(1, round(oh * scale))
        self._ix = (cw - iw) // 2
        self._iy = (ch - ih) // 2
        self._iw = iw; self._ih = ih

        img = self._disp.resize((iw, ih), Image.LANCZOS)
        self._tk = ImageTk.PhotoImage(img)
        self.create_image(self._ix, self._iy, anchor="nw", image=self._tk)
        self.create_rectangle(self._ix, self._iy,
                               self._ix+iw, self._iy+ih,
                               outline=RULE_C, width=1, dash=(4, 4))
        if self._crop:
            self._draw_crop()
        self._draw_annotations()
        self.create_text(cw-8, ch-8, text=f"{round(self._zoom*100)}%",
                         anchor="se", fill=SUB, font=(UI_FONT, 8))

    # ── Inline-Texteingabe ────────────────────────────────────────────────────
    def _open_text_entry(self, rx: float, ry: float) -> None:
        """Platziert ein tk.Entry direkt auf dem Canvas an der Klickposition.

        Kein Modal-Dialog, kein wait_window() – das Entry-Widget lebt
        als create_window()-Kind des Canvas im normalen Event-Loop.
        """
        self._cancel_text_entry()       # vorheriges Entry ggf. schließen
        self._text_rx = rx
        self._text_ry = ry

        # Canvas-Pixelposition des Ankers
        cx = self._ix + int(rx * self._iw)
        cy = self._iy + int(ry * self._ih)

        # Entry-Breite proportional zum Canvas
        entry_w = max(180, self._iw // 3)

        # Hintergrundfarbe: weiß-transparent-Effekt – Schrift immer lesbar beim Tippen
        entry_bg = "#FFFFFF" if self._text_color in ("#000000", "#1C1C1E") else "#1C1C1E"
        entry = tk.Entry(
            self,
            font=(UI_FONT, self._text_size),
            fg=self._text_color,
            bg=entry_bg,
            insertbackground=self._text_color,
            relief="flat", bd=0,
            highlightbackground=self._text_color,
            highlightthickness=1,
            width=entry_w // max(1, self._text_size),
        )
        win_id = self.create_window(cx, cy, window=entry, anchor="nw",
                                    tags="text_entry_win")
        self._text_entry    = entry
        self._text_entry_id = win_id

        entry.bind("<Return>",    lambda _e: self._confirm_text_entry())
        entry.bind("<KP_Enter>",  lambda _e: self._confirm_text_entry())
        entry.bind("<Escape>",    lambda _e: self._cancel_text_entry())
        entry.bind("<FocusOut>",  lambda _e: self.after(80, self._focusout_text))
        entry.focus_set()

    def _focusout_text(self) -> None:
        """FocusOut-Debounce: Entry nur schließen wenn Fokus wirklich weg."""
        if self._text_entry and not self._text_entry.focus_get():
            self._cancel_text_entry()

    def _confirm_text_entry(self) -> None:
        """Enter gedrückt: Text als Annotation speichern, Entry entfernen."""
        if not self._text_entry: return
        txt = self._text_entry.get().strip()
        self._cancel_text_entry()
        if not txt: return

        self._push_ann_history()
        # coords: (rx, ry, rx, ry) – nur Ankerpunkt; rx1/ry1 werden beim
        # Baking nicht für Text benötigt (draw.text braucht nur x0,y0)
        self._anns.append({
            "type":   "text",
            "coords": (self._text_rx, self._text_ry,
                       self._text_rx, self._text_ry),
            "text":   txt,
            "size":   self._text_size,
            "color":  self._text_color,
        })
        self._render()

    def _cancel_text_entry(self) -> None:
        """Escape oder Werkzeugwechsel: Entry entfernen ohne zu speichern."""
        if self._text_entry_id is not None:
            try: self.delete(self._text_entry_id)
            except Exception: pass
            self._text_entry_id = None
        if self._text_entry is not None:
            try: self._text_entry.destroy()
            except Exception: pass
            self._text_entry = None

    def _hit_test_text(self, rx: float, ry: float) -> "dict | None":
        """Gibt die Text-Annotation zurück, die (rx, ry) trifft, oder None.

        Trefferzone: ±6% der normierten Bildbreite/-höhe um den Ankerpunkt.
        Umgekehrte Reihenfolge → zuletzt platzierter Text hat Vorrang.
        """
        for ann in reversed(self._anns):
            if ann.get("type") != "text":
                continue
            ax, ay = ann["coords"][0], ann["coords"][1]
            if abs(rx - ax) < 0.06 and abs(ry - ay) < 0.06:
                return ann
        return None

    def _hover(self, e) -> None:
        """Mausbewegung ohne Klick: Cursor-Feedback bei Text-Tool."""
        if self._tool != "text" or not self._disp:
            return
        in_img = (self._ix <= e.x <= self._ix + self._iw and
                  self._iy <= e.y <= self._iy + self._ih)
        if not in_img:
            self.config(cursor="xterm")
            return
        rx, ry = self._norm(e.x, e.y)
        self.config(cursor="fleur" if self._hit_test_text(rx, ry) else "xterm")

    def _draw_annotations(self) -> None:
        """Zeichnet alle gespeicherten Annotations als Canvas-Overlays."""
        anns = list(self._anns)
        if self._ann_preview:
            anns = anns + [self._ann_preview]
        for ann in anns:
            rx0, ry0, rx1, ry1 = ann["coords"]
            x0, y0 = self._cv(rx0, ry0)
            x1, y1 = self._cv(rx1, ry1)
            t = ann["type"]
            if t == "redact":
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
                size = ann.get("size", 14)
                # size in pt; A4 = 595pt breit → konsistent mit _bake_annotations
                px   = max(6, round(size * self._iw / 595))
                self.create_text(x0, y0, text=txt, anchor="nw",
                                 fill=col, font=(UI_FONT, px, "bold"),
                                 tags="ann")
                # Im Text-Modus: kleines Verschiebe-Handle (⠿) anzeigen
                if self._tool == "text":
                    hx, hy = x0 - 14, y0
                    self.create_text(hx, hy, text="⠿", anchor="ne",
                                     fill=col, font=(UI_FONT, max(8, px - 2)),
                                     tags="ann")

    # ── Koordinaten ───────────────────────────────────────────────────────────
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
        in_img = (self._ix <= e.x <= self._ix + self._iw and
                  self._iy <= e.y <= self._iy + self._ih)
        if not in_img: return
        rx, ry = self._norm(e.x, e.y)
        if self._tool in ("redact", "erase", "highlight"):
            self._ann_drag = (rx, ry)
        elif self._tool == "text":
            # Bestehenden Text treffen → verschieben; sonst neue Texteingabe
            hit = self._hit_test_text(rx, ry)
            if hit:
                self._cancel_text_entry()
                self._push_ann_history()
                self._text_drag_ann    = hit
                self._text_drag_offset = (rx - hit["coords"][0],
                                          ry - hit["coords"][1])
            else:
                self._open_text_entry(rx, ry)
        else:
            # Standard: Crop-Drag
            self._drag = (rx, ry)

    def _motion(self, e):
        if not self._disp: return
        rx1, ry1 = self._norm(e.x, e.y)
        if self._tool in ("redact", "erase", "highlight") and self._ann_drag:
            rx0, ry0 = self._ann_drag
            coords = (min(rx0, rx1), min(ry0, ry1),
                      max(rx0, rx1), max(ry0, ry1))
            self._ann_preview = {"type": self._tool, "coords": coords,
                                 "color": self._hl_color, "alpha": 0.35}
            self._render()
        elif self._tool == "text" and self._text_drag_ann is not None:
            ox, oy = self._text_drag_offset
            nx = max(0.0, min(1.0, rx1 - ox))
            ny = max(0.0, min(1.0, ry1 - oy))
            self._text_drag_ann["coords"] = (nx, ny, nx, ny)
            self._render()
        elif self._drag:
            rx0, ry0 = self._drag
            self._crop = (min(rx0,rx1), min(ry0,ry1),
                          max(rx0,rx1), max(ry0,ry1))
            self._render()

    def _release(self, e):
        if not self._disp: return
        rx1, ry1 = self._norm(e.x, e.y)
        if self._tool in ("redact", "erase", "highlight") and self._ann_drag:
            rx0, ry0 = self._ann_drag
            w = abs(rx1 - rx0); h = abs(ry1 - ry0)
            if w > 0.005 and h > 0.005:
                self._push_ann_history()
                coords = (min(rx0, rx1), min(ry0, ry1),
                          max(rx0, rx1), max(ry0, ry1))
                ann: dict = {"type": self._tool, "coords": coords}
                if self._tool == "highlight":
                    ann["color"] = self._hl_color
                    ann["alpha"] = 0.35
                self._anns.append(ann)
            self._ann_drag = None
            self._ann_preview = None
            self._render()
        elif self._tool == "text" and self._text_drag_ann is not None:
            self._text_drag_ann    = None
            self._text_drag_offset = None
        elif self._drag:
            rx0, ry0 = self._drag
            self._push_history()
            if abs(rx1-rx0) < 0.007 or abs(ry1-ry0) < 0.007:
                self._crop = None
            else:
                self._crop = (min(rx0,rx1), min(ry0,ry1),
                              max(rx0,rx1), max(ry0,ry1))
            self._render(); self._fire()
            self._drag = None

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
        mm = self.get_crop_mm()
        if mm:
            l, t, w, h = mm
            lbl = f"  {w:.0f} × {h:.0f} mm  "
            mid = (x0+x1)/2
            ly  = y0-16 if y0 > 24 else y1+16
            tw  = max(68, len(lbl)*5.8)
            self.create_rectangle(mid-tw, ly-10, mid+tw, ly+10,
                                  fill=PANEL, outline=BORDER, tags="ov")
            self.create_text(mid, ly, text=lbl, fill=CROP_C,
                             font=(UI_FONT, 9, "bold"), tags="ov")

    def _fire(self):
        if self._on_change: self._on_change(self.get_crop_mm())


# ─────────────────────────────────────────────────────────────────────────────
# ThumbnailStrip
# ─────────────────────────────────────────────────────────────────────────────
class ThumbnailStrip(tk.Canvas):
    TW, TH, PAD = 140, 190, 8

    def __init__(self, master, on_select=None, **kw):
        super().__init__(master, **kw)
        self._on_select = on_select
        self._thumbs = []; self._paths = []; self._sel = -1
        self.bind("<Configure>", lambda _: self._draw())
        self.bind("<Button-1>",  self._click)

    def set_pages(self, paths: list[str]) -> None:
        self._paths = list(paths)
        n = len(paths)
        self._sel   = n - 1 if paths else -1
        self._thumbs = [None] * n   # Platzhalter; werden im Hintergrund befüllt
        total_h = max(1, n) * (self.TH + self.PAD * 2) + self.PAD
        self.config(scrollregion=(0, 0, self.TW + self.PAD * 2, total_h))
        self._draw()
        # Thumbnails asynchron laden – kein GUI-Freeze bei vielen Seiten
        threading.Thread(
            target=self._load_thumbs_bg, args=(list(paths),), daemon=True).start()

    def _load_thumbs_bg(self, paths: list[str]) -> None:
        """Thread: PIL-Bilder laden + skalieren, dann per after() in Hauptthread übergeben."""
        for i, p in enumerate(paths):
            try:
                img = Image.open(p)
                img.thumbnail((self.TW, self.TH), Image.LANCZOS)
                img_copy = img.copy()   # von Datei-Handle lösen, bevor Thread endet
                # PhotoImage MUSS im Hauptthread erzeugt werden (Tk-Constraint)
                self.after(0, lambda i=i, im=img_copy: self._set_thumb_pil(i, im))
            except Exception:
                pass    # korrupte Datei → Platzhalter bleibt None

    def _set_thumb_pil(self, idx: int, img) -> None:
        """Hauptthread: PIL-Bild → PhotoImage, Listbox aktualisieren."""
        if idx < len(self._thumbs):
            self._thumbs[idx] = ImageTk.PhotoImage(img)
            self._draw()

    def refresh_thumb(self, idx):
        """Einzelnes Thumbnail nach physischem Zuschneiden aktualisieren."""
        if 0 <= idx < len(self._paths):
            try:
                img = Image.open(self._paths[idx])
                img.thumbnail((self.TW, self.TH), Image.LANCZOS)
                self._thumbs[idx] = ImageTk.PhotoImage(img)
                self._draw()
            except Exception: pass

    def _draw(self):
        self.delete("all")
        for i, tkimg in enumerate(self._thumbs):
            y  = self.PAD + i*(self.TH+self.PAD*2)
            x  = self.PAD
            bg = BLUE if i == self._sel else ACCENT
            self.create_rectangle(x-2, y-2, x+self.TW+2, y+self.TH+2, fill=bg, outline="")
            if tkimg:
                tw, th = tkimg.width(), tkimg.height()
                self.create_image(x+(self.TW-tw)//2, y+(self.TH-th)//2,
                                  anchor="nw", image=tkimg)
            self.create_text(x+self.TW//2, y+self.TH+2, text=str(i+1),
                             fill=TEXT if i == self._sel else SUB,
                             font=(UI_FONT, 8))

    def _click(self, e):
        idx = e.y // (self.TH+self.PAD*2)
        if 0 <= idx < len(self._paths):
            self._sel = idx; self._draw()
            if self._on_select: self._on_select(idx, self._paths[idx])


# ─────────────────────────────────────────────────────────────────────────────
# Haupt-App
# ─────────────────────────────────────────────────────────────────────────────
class App(tk.Tk):

    def __init__(self):
        super().__init__()
        try:
            dpi = self.winfo_fpixels("1i")
            if dpi >= 144: self.tk.call("tk", "scaling", round(dpi/96, 2))
        except Exception: pass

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
        self.cfg = load_config()
        self.geometry(self.cfg.get("window", "1420x920"))
        self.minsize(1100, 700)
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.device    = self.cfg.get("device", DEFAULTS["device"])
        self.pages     = []       # Liste der gescannten TIFF-Pfade
        self.busy      = False
        self.scan_date = date.today()
        self._active_idx = -1     # welche Seite gerade im Canvas angezeigt wird

        # ── Annotations ───────────────────────────────────────────────────────
        # Key = Seiten-Index in self.pages, Value = Liste von Annotation-Dicts
        self._annotations: dict[int, list[dict]] = {}
        self._current_tool: str | None = None
        self._tool_btns: dict[str, tk.Button] = {}   # für Highlight-Feedback
        self._hl_color_var: tk.StringVar | None = None

        self._ttk_style()
        self._build()
        self._apply_config()
        self._log(f"Bereit  ·  Gerät: {self.device}")
        self._log(f"Konfig: {CONFIG_FILE}")

    # ── TTK-Stil ──────────────────────────────────────────────────────────────
    def _ttk_style(self):
        s = ttk.Style(self)
        s.theme_use("default")

        # Progressbar – subtiler Apple-Stil
        s.configure("P.Horizontal.TProgressbar",
                    troughcolor=ACCENT, background=BLUE,
                    thickness=3, borderwidth=0)

        # Scrollbar – schmal und dezent
        s.configure("TScrollbar",
                    troughcolor=PANEL, background=ACCENT,
                    borderwidth=0, arrowsize=10,
                    relief="flat")
        s.map("TScrollbar", background=[("active", BORDER)])

        # Notebook – Apple Tab-Leiste
        s.configure("Dark.TNotebook",
                    background=PANEL, borderwidth=0,
                    tabmargins=[0, 4, 0, 0])
        s.configure("Dark.TNotebook.Tab",
                    background=PANEL, foreground=SUB,
                    font=(UI_FONT, 10),
                    padding=[18, 8], borderwidth=0)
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
                 font=(UI_FONT, 15, "bold"), bg=PANEL, fg=TEXT
                 ).pack(side="left", padx=20, pady=10)
        self._dot = tk.Label(hdr, text="●", bg=PANEL, fg=GREEN,
                             font=(UI_FONT, 9))
        self._dot.pack(side="right", padx=8)
        self._dev_hdr = tk.Label(hdr, text=self.device,
                                  font=(UI_FONT, 9), bg=PANEL, fg=SUB)
        self._dev_hdr.pack(side="right", padx=6)

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=10)

        # ── PanedWindow: drei resizable Spalten ───────────────────────────────
        self._paned = tk.PanedWindow(body, orient="horizontal",
                                     sashwidth=6, sashrelief="flat",
                                     bg=BORDER, handlepad=20)
        self._paned.pack(fill="both", expand=True)

        left  = tk.Frame(self._paned, bg=BG)
        mid   = tk.Frame(self._paned, bg=BG)
        right = tk.Frame(self._paned, bg=BG)

        self._paned.add(left,  minsize=240, width=self.cfg.get("sash_positions", [340, 1060])[0])
        self._paned.add(mid,   minsize=2000)
        self._paned.add(right, minsize=120, width=180)

        self._build_left(left)
        self._build_mid(mid)
        self._build_right(right)
        self._build_statusbar()

        # Sash-Positionen nach vollständigem Aufbau wiederherstellen
        saved = self.cfg.get("sash_positions", None)
        if saved and len(saved) >= 2:
            self.after(100, lambda: self._restore_sash(saved))

    # ── Hilfsmethoden ─────────────────────────────────────────────────────────
    def _card(self, p, title):
        # Abstand oben als separator statt LabelFrame-Rahmen
        tk.Frame(p, bg=BORDER, height=1).pack(fill="x", pady=(4, 0))
        f = tk.Frame(p, bg=CARD,
                     highlightbackground=BORDER, highlightthickness=0,
                     padx=10, pady=8)
        f.pack(fill="x", pady=(0, 6))
        tk.Label(f, text=title.title(),
                 bg=CARD, fg=SUB,
                 font=(UI_FONT, 9, "bold"),
                 anchor="w").pack(fill="x", pady=(0, 4))
        return f

    def _slbl(self, p, t):
        tk.Label(p, text=t, bg=CARD, fg=SUB,
                 font=(UI_FONT, 9)
                 ).pack(anchor="w", pady=(5, 1))

    def _radios(self, p, var, items):
        f = tk.Frame(p, bg=CARD); f.pack(fill="x")
        for lbl, val in items:
            tk.Radiobutton(f, text=lbl, variable=var, value=val,
                           bg=CARD, fg=TEXT, selectcolor=ACCENT,
                           activebackground=CARD, activeforeground=BLUE,
                           font=(UI_FONT, 10), cursor="hand2"
                           ).pack(side="left", padx=(0, 8))

    # ── Linke Spalte ──────────────────────────────────────────────────────────
    def _build_left(self, parent):
        nb = ttk.Notebook(parent, style="Dark.TNotebook")
        nb.pack(fill="both", expand=True)

        # ══════════════════════════════════════════════════════════════════════
        # Tab 1 – SCAN
        # ══════════════════════════════════════════════════════════════════════
        tab_scan = tk.Frame(nb, bg=BG)
        nb.add(tab_scan, text="  ⚙  SCAN  ")

        cv = tk.Canvas(tab_scan, bg=BG, bd=0, highlightthickness=0)
        sb_scan = ttk.Scrollbar(tab_scan, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb_scan.set)
        sb_scan.pack(side="right", fill="y")
        cv.pack(fill="both", expand=True)

        inner = tk.Frame(cv, bg=BG)
        cv.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: cv.config(scrollregion=cv.bbox("all")))
        for seq, delta in (("<Button-4>", -1), ("<Button-5>", 1)):
            cv.bind(seq, lambda e, d=delta: cv.yview_scroll(d, "units"))

        # ── Gerät / Geräteliste ───────────────────────────────────────────────
        cg = self._card(inner, "GERÄT  &  GERÄTELISTE")

        # Aktives Gerät – Anzeige
        af = tk.Frame(cg, bg=ACCENT,
                      highlightbackground=TEAL, highlightthickness=1)
        af.pack(fill="x", pady=(0, 8))
        tk.Label(af, text=" Aktiv:",
                 bg=ACCENT, fg=SUB,
                 font=(UI_FONT, 7, "bold")).pack(side="left", padx=(8, 0), pady=5)
        self._dev_lbl = tk.Label(af, text=self.device,
                                  bg=ACCENT, fg=TEAL,
                                  font=(UI_FONT, 8),
                                  wraplength=210, justify="left", anchor="w")
        self._dev_lbl.pack(side="left", padx=(4, 8), pady=5, fill="x", expand=True)

        # Geräteliste
        tk.Label(cg, text="Bekannte Scanner:", bg=CARD, fg=SUB,
                 font=(UI_FONT, 7, "bold")).pack(anchor="w", pady=(0, 2))
        lf2 = tk.Frame(cg, bg=ACCENT, highlightbackground=BORDER, highlightthickness=1)
        lf2.pack(fill="x")
        lf2_sb = ttk.Scrollbar(lf2, orient="vertical")
        lf2_sb.pack(side="right", fill="y")
        self._dev_list = tk.Listbox(
            lf2, bg=ACCENT, fg=TEXT,
            selectbackground=BLUE, selectforeground=BG,
            font=(UI_FONT, 8), relief="flat", bd=0,
            yscrollcommand=lf2_sb.set, activestyle="none",
            height=4, exportselection=False)
        lf2_sb.config(command=self._dev_list.yview)
        self._dev_list.pack(fill="x", expand=True, padx=3, pady=3)
        self._dev_list.bind("<Double-Button-1>",
                            lambda _e: self._activate_selected_device())

        # Aktions-Buttons unter der Liste
        dbf = tk.Frame(cg, bg=CARD); dbf.pack(fill="x", pady=(4, 0))
        bkd = dict(relief="flat", font=(UI_FONT, 8, "bold"),
                   cursor="hand2", pady=4)
        tk.Button(dbf, text="✓  Verwenden",
                  command=self._activate_selected_device,
                  bg=BLUE, fg=BG, **bkd
                  ).pack(side="left", fill="x", expand=True, padx=(0, 2))
        tk.Button(dbf, text="✕  Entfernen",
                  command=self._remove_selected_device,
                  bg=ACCENT, fg=RED, **bkd
                  ).pack(side="left", fill="x", expand=True, padx=(2, 0))

        tk.Button(cg, text="🔍  Scanner suchen  /  neues Gerät hinzufügen",
                  command=self._open_scanner_search,
                  bg=ACCENT, fg=BLUE, relief="flat",
                  font=(UI_FONT, 9, "bold"), cursor="hand2", pady=6
                  ).pack(fill="x", pady=(6, 0))

        # ── Scan-Einstellungen ────────────────────────────────────────────────
        c = self._card(inner, "SCAN-EINSTELLUNGEN")
        self._slbl(c, "Auflösung (DPI):")
        self.dpi_var = tk.StringVar()
        self._radios(c, self.dpi_var, [("150","150"),("200","200"),("300","300"),("600","600")])
        self._slbl(c, "Farbmodus:")
        self.color_var = tk.StringVar()
        self._radios(c, self.color_var, [("Farbe","Color"),("Grau","Gray"),("S/W","Lineart")])
        self._slbl(c, "Einzug:")
        self.source_var = tk.StringVar()
        self._radios(c, self.source_var, [("Flachbett","Flatbed"),("ADF","ADF"),("Duplex","ADF Duplex")])

        # Format: NUR A4 (fest)
        tk.Frame(c, bg=BORDER, height=1).pack(fill="x", pady=(8,4))
        fmtf = tk.Frame(c, bg=CARD); fmtf.pack(fill="x")
        tk.Label(fmtf, text="Format:", bg=CARD, fg=SUB, font=(UI_FONT, 8)).pack(side="left")
        tk.Label(fmtf, text="  DIN A4  (210 × 297 mm)  — fest",
                 bg=CARD, fg=GREEN, font=(UI_FONT, 8, "bold")).pack(side="left")

        self._slbl(c, "OCR-Sprache:")
        self.lang_var = tk.StringVar()
        self._radios(c, self.lang_var, [("Deu","deu"),("Eng","eng"),("Deu+Eng","deu+eng")])

        # ── Mehrseitenscan ────────────────────────────────────────────────────
        cm = self._card(inner, "MEHRSEITENSCAN")
        self._multi_var = tk.BooleanVar(value=False)
        tk.Checkbutton(cm, text="Mehrere Seiten sammeln → eine PDF",
                       variable=self._multi_var,
                       bg=CARD, fg=TEXT, selectcolor=ACCENT,
                       activebackground=CARD, activeforeground=BLUE,
                       font=(UI_FONT, 9), cursor="hand2",
                       command=self._toggle_multi).pack(anchor="w")
        self._multi_body = tk.Frame(cm, bg=CARD)
        self._slbl(self._multi_body, "Max. Seitenanzahl (0 = unbegrenzt):")
        mf2 = tk.Frame(self._multi_body, bg=CARD); mf2.pack(fill="x")
        self._multi_n = tk.IntVar(value=0)
        tk.Spinbox(mf2, from_=0, to=99, textvariable=self._multi_n, width=4,
                   bg=ACCENT, fg=TEXT, insertbackground=BLUE,
                   buttonbackground=ACCENT, font=(UI_FONT, 10), relief="flat"
                   ).pack(side="left")
        tk.Label(mf2, text=" Seiten", bg=CARD, fg=SUB, font=(UI_FONT, 8)).pack(side="left")
        self._multi_hint = tk.Label(cm, text="", bg=CARD, fg=YELLOW,
                                     font=(UI_FONT, 8), wraplength=270)
        self._multi_hint.pack(anchor="w")

        # ── Bild-Einstellungen ────────────────────────────────────────────────
        c2 = self._card(inner, "BILD-EINSTELLUNGEN")
        self._slbl(c2, "Helligkeit:")
        bf = tk.Frame(c2, bg=CARD); bf.pack(fill="x")
        self.br_var = tk.IntVar(value=100)
        tk.Scale(bf, variable=self.br_var, from_=50, to=200,
                 orient="horizontal", bg=CARD, fg=TEXT, troughcolor=ACCENT,
                 highlightthickness=0, bd=0, sliderlength=14,
                 showvalue=False).pack(side="left", fill="x", expand=True)
        self._br_l = tk.Label(bf, text="100%", bg=CARD, fg=LBLUE, font=(UI_FONT, 8), width=5)
        self._br_l.pack(side="left")
        self.br_var.trace_add("write", lambda *_: self._br_l.config(text=f"{self.br_var.get()}%"))

        self._slbl(c2, "Kontrast:")
        cf = tk.Frame(c2, bg=CARD); cf.pack(fill="x")
        self.co_var = tk.IntVar(value=100)
        tk.Scale(cf, variable=self.co_var, from_=50, to=200,
                 orient="horizontal", bg=CARD, fg=TEXT, troughcolor=ACCENT,
                 highlightthickness=0, bd=0, sliderlength=14,
                 showvalue=False).pack(side="left", fill="x", expand=True)
        self._co_l = tk.Label(cf, text="100%", bg=CARD, fg=LBLUE, font=(UI_FONT, 8), width=5)
        self._co_l.pack(side="left")
        self.co_var.trace_add("write", lambda *_: self._co_l.config(text=f"{self.co_var.get()}%"))

        self._slbl(c2, "Seite drehen:")
        rf = tk.Frame(c2, bg=CARD); rf.pack(fill="x", pady=(2,2))
        bk2 = dict(bg=ACCENT, fg=TEXT, relief="flat", font=(UI_FONT, 9), cursor="hand2", pady=3)
        tk.Button(rf, text="↺ 90°",  command=lambda: self._rotate(-90), **bk2).pack(side="left", padx=(0,3))
        tk.Button(rf, text="↻ 90°",  command=lambda: self._rotate(90),  **bk2).pack(side="left", padx=(0,3))
        tk.Button(rf, text="↕ 180°", command=lambda: self._rotate(180), **bk2).pack(side="left", padx=(0,8))
        tk.Button(rf, text="Auto-Crop", command=self._auto_crop,
                  bg=ACCENT, fg=TEAL, relief="flat",
                  font=(UI_FONT, 9), cursor="hand2", pady=3).pack(side="left")

        # ── Dateiname & Datum ─────────────────────────────────────────────────
        c3 = self._card(inner, "DATEINAME & DATUM")
        df = tk.Frame(c3, bg=CARD); df.pack(fill="x", pady=(2,6))
        self._date_lbl = tk.Label(df, text=self.scan_date.strftime("%d.%m.%Y"),
                                  bg=ACCENT, fg=YELLOW,
                                  font=(UI_FONT, 10, "bold"), width=11, relief="flat", pady=4)
        self._date_lbl.pack(side="left", padx=(0,5))
        tk.Button(df, text="📅", command=self._pick_date,
                  bg=ACCENT, fg=YELLOW, relief="flat",
                  font=(UI_FONT, 10), cursor="hand2", pady=3).pack(side="left")
        tk.Button(df, text="Heute", command=self._set_today,
                  bg=CARD, fg=SUB, relief="flat",
                  font=(UI_FONT, 8), cursor="hand2").pack(side="left", padx=(6,0))

        self._slbl(c3, "Datei-Präfix:")
        self.pfx_var = tk.StringVar()
        tk.Entry(c3, textvariable=self.pfx_var, bg=ACCENT, fg=TEXT,
                 insertbackground=BLUE, font=(UI_FONT, 10), relief="flat", bd=0
                 ).pack(fill="x", ipady=4)

        self._slbl(c3, "Speicherordner:")
        sf = tk.Frame(c3, bg=CARD); sf.pack(fill="x", pady=(2,0))
        self.dir_var = tk.StringVar(value=str(Path.home()))
        tk.Entry(sf, textvariable=self.dir_var, bg=ACCENT, fg=LBLUE,
                 font=(UI_FONT, 8), relief="flat", bd=0
                 ).pack(side="left", fill="x", expand=True, ipady=3)
        tk.Button(sf, text="…", command=self._pick_dir, bg=ACCENT, fg=TEXT,
                  relief="flat", font=(UI_FONT, 9), cursor="hand2", width=2
                  ).pack(side="left", padx=(4,0))

        self._fn_lbl = tk.Label(c3, text="", bg=CARD, fg=LBLUE,
                                font=(UI_FONT, 8), wraplength=280)
        self._fn_lbl.pack(anchor="w", pady=(3,0))
        self.pfx_var.trace_add("write", lambda *_: self._upd_fn())
        self.dir_var.trace_add("write", lambda *_: self._upd_fn())

        # ── Aktionen ──────────────────────────────────────────────────────────
        c4 = self._card(inner, "AKTIONEN")
        bk = dict(bg=ACCENT, relief="flat", bd=0,
                  font=(UI_FONT, 9, "bold"), cursor="hand2", pady=7)
        p  = dict(fill="x", pady=2)
        tk.Button(c4, text="⚡  SCHNELL-SCAN & SPEICHERN",
                  fg=ORANGE, command=self._quick_scan, **bk).pack(**p)
        tk.Frame(c4, bg=BORDER, height=1).pack(fill="x", pady=3)
        tk.Button(c4, text="🔍  VORSCHAU LADEN  (A4, 100 dpi)",
                  fg=LBLUE, command=self._do_preview, **bk).pack(**p)
        tk.Button(c4, text="✂  CROP ZURÜCKSETZEN",
                  fg=SUB, command=self._reset_crop, **bk).pack(**p)
        tk.Frame(c4, bg=BORDER, height=1).pack(fill="x", pady=3)
        tk.Button(c4, text="▶  SEITE SCANNEN",
                  fg=BLUE, command=self._scan_page, **bk).pack(**p)
        tk.Button(c4, text="▶▶  ADF – ALLE SEITEN",
                  fg=BLUE, command=self._scan_adf, **bk).pack(**p)
        tk.Frame(c4, bg=BORDER, height=1).pack(fill="x", pady=3)
        tk.Button(c4, text="✕  LETZTE SEITE LÖSCHEN",
                  fg=YELLOW, command=self._rm_last, **bk).pack(**p)
        tk.Button(c4, text="✕✕  ALLE SEITEN LÖSCHEN",
                  fg=RED, command=self._rm_all, **bk).pack(**p)
        tk.Frame(c4, bg=BORDER, height=1).pack(fill="x", pady=3)
        tk.Button(c4, text="💾  ALS PDF SPEICHERN",
                  fg=GREEN, command=self._save_pdf, **bk).pack(**p)
        self._prog = ttk.Progressbar(c4, mode="indeterminate",
                                      style="P.Horizontal.TProgressbar")
        self._prog.pack(fill="x", pady=(6,0))

        # ── Seiten-Übersicht ──────────────────────────────────────────────────
        c5 = self._card(inner, "SEITEN-ÜBERSICHT")
        self._pages_lbl = tk.Label(c5, text="—  keine Seiten  —", bg=CARD, fg=SUB,
                                   font=(UI_FONT, 8), justify="left", wraplength=280)
        self._pages_lbl.pack(anchor="w")

        # ══════════════════════════════════════════════════════════════════════
        # Tab 2 – METADATEN
        # ══════════════════════════════════════════════════════════════════════
        tab_meta = tk.Frame(nb, bg=BG)
        nb.add(tab_meta, text="  📄  METADATEN  ")
        self._build_meta_tab(tab_meta)

    # ── Metadaten-Tab ─────────────────────────────────────────────────────────
    def _build_meta_tab(self, parent):
        """Baut den PDF-Metadaten-Tab auf."""

        # Kopfzeile
        hf = tk.Frame(parent, bg=PANEL, height=36)
        hf.pack(fill="x"); hf.pack_propagate(False)
        tk.Label(hf, text="PDF-METADATEN",
                 bg=PANEL, fg=BLUE, font=(UI_FONT, 10, "bold")
                 ).pack(side="left", padx=14, pady=8)
        tk.Label(hf, text="werden in jede gespeicherte PDF eingebettet",
                 bg=PANEL, fg=SUB, font=(UI_FONT, 8)
                 ).pack(side="left")

        # Scrollbarer Inhaltsbereich
        cv = tk.Canvas(parent, bg=BG, bd=0, highlightthickness=0)
        sb = ttk.Scrollbar(parent, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        cv.pack(fill="both", expand=True)
        for seq, delta in (("<Button-4>", -1), ("<Button-5>", 1)):
            cv.bind(seq, lambda e, d=delta: cv.yview_scroll(d, "units"))

        inner = tk.Frame(cv, bg=BG)
        cv.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: cv.config(scrollregion=cv.bbox("all")))

        # ── Karte: Dokument-Info ──────────────────────────────────────────────
        cd = self._card(inner, "DOKUMENT-INFORMATION")

        # CreationDate – immer aus scan_date abgeleitet, nur zur Anzeige
        cdf = tk.Frame(cd, bg=CARD); cdf.pack(fill="x", pady=(0, 8))
        tk.Label(cdf, text="Erstellungsdatum  (CreationDate):",
                 bg=CARD, fg=SUB, font=(UI_FONT, 8)).pack(anchor="w")
        cdf2 = tk.Frame(cd, bg=ACCENT,
                        highlightbackground=BLUE, highlightthickness=1)
        cdf2.pack(fill="x", pady=(2, 0))
        self._meta_date_lbl = tk.Label(
            cdf2,
            text=self._creation_date_display(),
            bg=ACCENT, fg=YELLOW,
            font=(UI_FONT, 10, "bold"), anchor="w", pady=5, padx=8)
        self._meta_date_lbl.pack(fill="x")
        tk.Label(cdf2,
                 text="  ↳ wird automatisch aus dem Scan-Datum übernommen  (im SCAN-Tab änderbar)",
                 bg=ACCENT, fg=SUB, font=(UI_FONT, 7), anchor="w", pady=2, padx=8
                 ).pack(fill="x")
        tk.Frame(cd, bg=BORDER, height=1).pack(fill="x", pady=(8, 4))
        _text_fields = [
            ("Titel  (Title):",           "meta_title_var",    TEXT,  "Dokumenttitel"),
            ("Betreff  (Subject):",       "meta_subject_var",  TEXT,  "Thema / Betreff"),
            ("Verfasser  (Author):",      "meta_author_var",   LBLUE, "Name des Autors"),
            ("Stichwörter  (Keywords):",  "meta_keywords_var", TEAL,  "kommagetrennt"),
        ]
        for _lbl, _attr, _col, _ph in _text_fields:
            self._slbl(cd, _lbl)
            _var = tk.StringVar()
            setattr(self, _attr, _var)
            _e = tk.Entry(cd, textvariable=_var, bg=ACCENT, fg=_col,
                          insertbackground=BLUE, font=(UI_FONT, 10),
                          relief="flat", bd=0)
            _e.pack(fill="x", ipady=5, pady=(0, 4))
            # Platzhaltertext als Label daneben
            tk.Label(cd, text=f"  ↳ {_ph}", bg=CARD, fg=SUB,
                     font=(UI_FONT, 7)).pack(anchor="w", pady=(0, 2))

        # ── Karte: Technische Info ────────────────────────────────────────────
        ct = self._card(inner, "TECHNISCHE INFORMATION")
        _tech_fields = [
            ("Producer:",  "meta_producer_var", SUB,  "z. B. Ghostscript, Tesseract"),
            ("Creator:",   "meta_creator_var",  SUB,  "Erstellende Anwendung"),
        ]
        for _lbl, _attr, _col, _ph in _tech_fields:
            self._slbl(ct, _lbl)
            _var = tk.StringVar()
            setattr(self, _attr, _var)
            tk.Entry(ct, textvariable=_var, bg=ACCENT, fg=TEXT,
                     insertbackground=BLUE, font=(UI_FONT, 10),
                     relief="flat", bd=0).pack(fill="x", ipady=5, pady=(0, 2))
            tk.Label(ct, text=f"  ↳ {_ph}", bg=CARD, fg=SUB,
                     font=(UI_FONT, 7)).pack(anchor="w", pady=(0, 4))

        # ── Karte: Trapped ────────────────────────────────────────────────────
        ctr = self._card(inner, "TRAPPED  (Farbseparations-Hinweis)")
        tk.Label(ctr,
                 text="Gibt an, ob die PDF für den Druck bereits separiert\n"
                      "und Überfüllung (Trapping) angewendet wurde.",
                 bg=CARD, fg=SUB, font=(UI_FONT, 8), justify="left"
                 ).pack(anchor="w", pady=(0, 6))
        self.meta_trapped_var = tk.StringVar(value="Unknown")
        _tf = tk.Frame(ctr, bg=CARD); _tf.pack(fill="x")
        for _tl, _tv, _col in [("Unbekannt", "Unknown", SUB),
                                ("True  (separiert)", "True",  GREEN),
                                ("False  (nicht sep.)", "False", YELLOW)]:
            tk.Radiobutton(_tf, text=_tl, variable=self.meta_trapped_var, value=_tv,
                           bg=CARD, fg=_col, selectcolor=ACCENT,
                           activebackground=CARD, activeforeground=BLUE,
                           font=(UI_FONT, 9), cursor="hand2"
                           ).pack(anchor="w", pady=1)

        # ── Speichern ─────────────────────────────────────────────────────────
        cs = self._card(inner, "SPEICHERN")
        self._meta_saved_lbl = tk.Label(cs, text="", bg=CARD, fg=GREEN,
                                        font=(UI_FONT, 8))
        self._meta_saved_lbl.pack(anchor="w", pady=(0, 4))
        tk.Button(cs,
                  text="💾  METADATEN JETZT SPEICHERN",
                  command=self._save_meta_now,
                  bg=ACCENT, fg=GREEN, relief="flat",
                  font=(UI_FONT, 9, "bold"), cursor="hand2", pady=8
                  ).pack(fill="x")
        tk.Label(cs,
                 text="Metadaten werden außerdem automatisch beim\n"
                      "Programmende und nach jedem PDF-Export gespeichert.",
                 bg=CARD, fg=SUB, font=(UI_FONT, 8), justify="left"
                 ).pack(anchor="w", pady=(6, 0))

        # Auto-Save: bei jeder Änderung eines Metadaten-Felds wird die Konfig
        # geschrieben – ohne Blockierung des UI (after(0, ...))
        for _attr in ("meta_title_var", "meta_subject_var", "meta_author_var",
                      "meta_keywords_var", "meta_producer_var", "meta_creator_var",
                      "meta_trapped_var"):
            getattr(self, _attr).trace_add(
                "write", lambda *_, a=_attr: self.after(200, self._autosave_meta))

    def _creation_date_display(self):
        """Lesbare Darstellung des Erstellungsdatums für den Metadaten-Tab."""
        return (f"{self.scan_date.strftime('%d.%m.%Y')}   "
                f"→  PDF: D:{self.scan_date.strftime('%Y%m%d')}000000")

    def _upd_creation_date_lbl(self):
        """Aktualisiert das Anzeige-Label, wenn scan_date geändert wird."""
        try:
            self._meta_date_lbl.config(text=self._creation_date_display())
        except AttributeError:
            pass   # Label noch nicht gebaut (früher Aufruf beim Init)

    def _save_meta_now(self):
        """Expliziter Speichern-Button im Metadaten-Tab."""
        save_config(self._collect())
        self._meta_saved_lbl.config(
            text=f"✓  Gespeichert  {datetime.now().strftime('%H:%M:%S')}")
        self._log("PDF-Metadaten gespeichert", "ok")

    def _autosave_meta(self) -> None:
        """Stilles Auto-Speichern bei Änderungen (via trace)."""
        try:
            save_config(self._collect())
            self._meta_saved_lbl.config(
                text=f"✓  Auto-gespeichert  {datetime.now().strftime('%H:%M:%S')}")
        except OSError as e:
            print(f"Auto-save fehlgeschlagen: {e}")

    # ── Mittelspalte ──────────────────────────────────────────────────────────
    def _build_mid(self, parent):
        # Toolbar Zeile 1 – Zoom / Rotation / Crop
        tb = tk.Frame(parent, bg=CARD, height=36)
        tb.pack(fill="x", pady=(0,2)); tb.pack_propagate(False)
        bk = dict(bg=CARD, fg=TEXT, relief="flat", bd=0,
                  font=(UI_FONT, 9), cursor="hand2", padx=7, pady=5)
        tk.Button(tb, text="🔍+", command=self._zoom_in,  **bk).pack(side="left")
        tk.Button(tb, text="🔍−", command=self._zoom_out, **bk).pack(side="left")
        tk.Button(tb, text="⊡",  command=self._zoom_fit, **bk).pack(side="left")
        tk.Frame(tb, bg=BORDER, width=1).pack(side="left", fill="y", padx=4)
        tk.Button(tb, text="↺", command=lambda: self._rotate(-90), **bk).pack(side="left")
        tk.Button(tb, text="↻", command=lambda: self._rotate(90),  **bk).pack(side="left")
        tk.Frame(tb, bg=BORDER, width=1).pack(side="left", fill="y", padx=4)
        tk.Button(tb, text="✂ Reset", command=self._reset_crop,
                  bg=CARD, fg=YELLOW, relief="flat",
                  font=(UI_FONT, 9), cursor="hand2", padx=7, pady=5).pack(side="left")
        tk.Button(tb, text="↩ Undo", command=self._undo_action,
                  bg=CARD, fg=ORANGE, relief="flat",
                  font=(UI_FONT, 9), cursor="hand2", padx=7, pady=5).pack(side="left")
        self._crop_info = tk.Label(tb, text="Kein Ausschnitt gewählt",
                                    bg=CARD, fg=SUB, font=(UI_FONT, 8))
        self._crop_info.pack(side="right", padx=10)

        # ── Toolbar Zeile 2 – Annotations ─────────────────────────────────────
        tb2 = tk.Frame(parent, bg=PANEL, height=34)
        tb2.pack(fill="x", pady=(0,3)); tb2.pack_propagate(False)
        bka = dict(relief="flat", bd=0, font=(UI_FONT, 9), cursor="hand2",
                   padx=8, pady=4)

        # Schwärzen
        btn_r = tk.Button(tb2, text="⬛ Schwärzen",
                          bg=PANEL, fg=RED,
                          command=lambda: self._set_tool("redact"), **bka)
        btn_r.pack(side="left")
        self._tool_btns["redact"] = btn_r

        tk.Frame(tb2, bg=BORDER, width=1).pack(side="left", fill="y", padx=2)

        # Radieren
        btn_e = tk.Button(tb2, text="◻ Radieren",
                          bg=PANEL, fg=TEXT,
                          command=lambda: self._set_tool("erase"), **bka)
        btn_e.pack(side="left")
        self._tool_btns["erase"] = btn_e

        tk.Frame(tb2, bg=BORDER, width=1).pack(side="left", fill="y", padx=2)

        # Text  –  Button + Schriftgröße-Spinbox + Farbpunkte direkt in Toolbar
        btn_t = tk.Button(tb2, text="T+ Text",
                          bg=PANEL, fg=BLUE,
                          command=lambda: self._set_tool("text"), **bka)
        btn_t.pack(side="left")
        self._tool_btns["text"] = btn_t

        # Schriftgröße (Spinbox, sichtbar immer — aktiv nur im Text-Modus)
        self._txt_size_var = tk.IntVar(value=16)
        tk.Spinbox(tb2, values=(8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 48),
                   textvariable=self._txt_size_var, width=3,
                   bg=ACCENT, fg=BLUE, buttonbackground=ACCENT,
                   font=(UI_FONT, 9), relief="flat", bd=0,
                   command=self._update_text_props
                   ).pack(side="left", padx=(2, 1))
        self._txt_size_var.trace_add("write", lambda *_: self._update_text_props())

        # Textfarbe (5 kleine Farbpunkte) – Standard: Schwarz
        self._txt_color_var = tk.StringVar(value="#000000")
        for hex_c, sym in [("#000000","●"),("#FF453A","●"),
                            ("#0A84FF","●"),("#30D158","●"),("#FFFFFF","●")]:
            tk.Radiobutton(tb2, text=sym,
                           variable=self._txt_color_var, value=hex_c,
                           fg=hex_c, bg=PANEL,
                           activebackground=PANEL, activeforeground=hex_c,
                           selectcolor=ACCENT, indicatoron=False,
                           relief="flat", font=(UI_FONT, 11),
                           cursor="hand2", bd=0,
                           command=self._update_text_props
                           ).pack(side="left", padx=1)

        tk.Frame(tb2, bg=BORDER, width=1).pack(side="left", fill="y", padx=2)

        # Textmarker
        btn_h = tk.Button(tb2, text="🖊 Markieren",
                          bg=PANEL, fg=YELLOW,
                          command=lambda: self._set_tool("highlight"), **bka)
        btn_h.pack(side="left")
        self._tool_btns["highlight"] = btn_h

        # Farbpunkte für Textmarker
        self._hl_color_var = tk.StringVar(value="#FFD60A")
        hl_colors = [
            ("#FFD60A", "●"),   # Gelb
            ("#30D158", "●"),   # Grün
            ("#0A84FF", "●"),   # Blau
            ("#FF2D55", "●"),   # Pink
        ]
        for hex_col, sym in hl_colors:
            tk.Radiobutton(tb2, text=sym,
                           variable=self._hl_color_var, value=hex_col,
                           fg=hex_col, bg=PANEL,
                           activebackground=PANEL, activeforeground=hex_col,
                           selectcolor=ACCENT,
                           indicatoron=False, relief="flat",
                           font=(UI_FONT, 13), cursor="hand2", bd=0,
                           command=lambda c=hex_col: self._set_hl_color(c)
                           ).pack(side="left", padx=1)

        tk.Frame(tb2, bg=BORDER, width=1).pack(side="left", fill="y", padx=4)

        # Tool zurücksetzen
        tk.Button(tb2, text="✕ Kein Tool",
                  bg=PANEL, fg=SUB,
                  command=lambda: self._set_tool(None), **bka).pack(side="left")

        # ── BESCHNEIDEN-Button (erscheint nur nach Bereichsauswahl) ───────────
        self._cut_frame = tk.Frame(parent, bg="#151500",
                                    highlightbackground=CROP_C, highlightthickness=2)
        # Wird durch _crop_changed() gepackt / entfernt
        self._cut_btn = tk.Button(
            self._cut_frame,
            text="✂   SEITE BESCHNEIDEN  —  ausgewählten Bereich dauerhaft zuschneiden",
            command=self._apply_crop,
            bg="#151500", fg=CROP_C, relief="flat",
            font=(UI_FONT, 10, "bold"), cursor="hand2", pady=10, padx=12)
        self._cut_btn.pack(fill="x")

        # Vorschau-Canvas
        pf = tk.LabelFrame(parent,
                           text="  VORSCHAU  (DIN A4)  —  Bereich mit der Maus ziehen  ",
                           bg=CARD, fg=BLUE, font=(UI_FONT, 9, "bold"),
                           bd=0, relief="flat",
                           highlightbackground=BORDER, highlightthickness=1)
        pf.pack(fill="both", expand=True, pady=(0,6))
        self._cc = CropCanvas(pf, on_change=self._crop_changed,
                              bg="#080814", bd=0, highlightthickness=0, cursor="crosshair")
        self._cc.pack(fill="both", expand=True, padx=3, pady=3)

        # Protokoll
        lf = tk.LabelFrame(parent, text="  PROTOKOLL  ", bg=CARD, fg=BLUE,
                           font=(UI_FONT, 9, "bold"), bd=0, relief="flat",
                           highlightbackground=BORDER, highlightthickness=1, height=120)
        lf.pack(fill="x"); lf.pack_propagate(False)
        self._log_t = tk.Text(lf, bg=CARD, fg=TEXT, font=(UI_FONT, 8),
                              relief="flat", wrap="word", state="disabled")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self._log_t.yview)
        self._log_t.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._log_t.pack(fill="both", expand=True, padx=4, pady=4)
        self._log_t.tag_config("ok",   foreground=GREEN)
        self._log_t.tag_config("err",  foreground=RED)
        self._log_t.tag_config("warn", foreground=YELLOW)

    # ── Rechts: Thumbnails ────────────────────────────────────────────────────
    def _build_right(self, parent):
        tk.Label(parent, text="SEITEN", bg=BG, fg=SUB,
                 font=(UI_FONT, 7, "bold")).pack(pady=(4,2))
        inner = tk.Frame(parent, bg=BG); inner.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(inner, orient="vertical")
        sb.pack(side="right", fill="y")
        self._strip = ThumbnailStrip(inner, on_select=self._thumb_select,
                                      bg=PANEL, bd=0, highlightthickness=0,
                                      yscrollcommand=sb.set)
        sb.config(command=self._strip.yview)
        self._strip.pack(side="left", fill="both", expand=True)

    def _build_statusbar(self):
        sb = tk.Frame(self, bg=PANEL, height=22)
        sb.pack(fill="x", side="bottom"); sb.pack_propagate(False)
        self._st_lbl = tk.Label(sb, text="Bereit", bg=PANEL, fg=SUB,
                                font=(UI_FONT, 8), anchor="w")
        self._st_lbl.pack(side="left", padx=10, fill="y")
        self._pg_lbl = tk.Label(sb, text="0 Seiten", bg=PANEL, fg=SUB,
                                font=(UI_FONT, 8), anchor="e")
        self._pg_lbl.pack(side="right", padx=10, fill="y")

    # ── Konfig ────────────────────────────────────────────────────────────────
    def _apply_config(self):
        c = self.cfg
        self.dpi_var.set(c.get("dpi","300"))
        self.color_var.set(c.get("color","Gray"))
        self.source_var.set(c.get("source","Flatbed"))
        self.lang_var.set(c.get("lang","deu+eng"))
        self.br_var.set(int(c.get("brightness",100)))
        self.co_var.set(int(c.get("contrast",100)))
        self.pfx_var.set(c.get("prefix",date.today().strftime("%Y-%m-%d")))
        self.dir_var.set(c.get("save_dir",str(Path.home())))
        self.device        = c.get("device", DEFAULTS["device"])
        self.known_devices = list(c.get("known_devices",
                                        list(DEFAULTS["known_devices"])))
        # Aktives Gerät immer in der Liste sicherstellen
        if not any(d["device"] == self.device for d in self.known_devices):
            self.known_devices.insert(0, {"device": self.device, "desc": ""})
        self._dev_lbl.config(text=self.device)
        self._dev_hdr.config(text=self.device)
        self._rebuild_device_list()
        self.meta_title_var.set(c.get("meta_title", ""))
        self.meta_subject_var.set(c.get("meta_subject", ""))
        self.meta_author_var.set(c.get("meta_author", ""))
        self.meta_keywords_var.set(c.get("meta_keywords", ""))
        self.meta_producer_var.set(c.get("meta_producer", ""))
        self.meta_creator_var.set(c.get("meta_creator", ""))
        self.meta_trapped_var.set(c.get("meta_trapped", "Unknown"))
        self._upd_fn()

    def _collect(self):
        return {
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
            "window":        self.geometry(),
            "meta_title":    self.meta_title_var.get(),
            "meta_subject":  self.meta_subject_var.get(),
            "meta_author":   self.meta_author_var.get(),
            "meta_keywords": self.meta_keywords_var.get(),
            "meta_producer": self.meta_producer_var.get(),
            "meta_creator":  self.meta_creator_var.get(),
            "meta_trapped":  self.meta_trapped_var.get(),
            "sash_positions": self._get_sash_positions(),
        }

    def _close(self) -> None:
        if self.busy:
            if not messagebox.askyesno(
                "Vorgang aktiv",
                "Ein Scan oder eine OCR-Verarbeitung läuft noch.\n"
                "Trotzdem beenden? (Ergebnis kann unvollständig sein.)"):
                return
        # Annotations der aktuell angezeigten Seite zurückschreiben
        if self._active_idx >= 0:
            self._annotations[self._active_idx] = list(self._cc._anns)
        save_config(self._collect())
        self.destroy()

    def _get_sash_positions(self) -> list[int]:
        """Aktuelle Sash-Positionen des PanedWindow auslesen."""
        try:
            return [self._paned.sash_coord(i)[0] for i in range(2)]
        except Exception:
            return [340, 900]

    def _restore_sash(self, positions: list[int]) -> None:
        """Gespeicherte Sash-Positionen wiederherstellen."""
        try:
            for i, pos in enumerate(positions[:2]):
                self._paned.sash_place(i, pos, 1)
        except Exception:
            pass

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _log(self, msg, tag=""):
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_t.config(state="normal")
        self._log_t.insert("end", f"[{ts}]  {msg}\n", tag)
        self._log_t.config(state="disabled")
        self._log_t.see("end")
        color = GREEN if tag=="ok" else (RED if tag=="err" else
                (YELLOW if tag=="warn" else SUB))
        self._st_lbl.config(text=msg, fg=color)

    def _log_safe(self, msg: str, tag: str = "") -> None:
        """Thread-sicherer Wrapper: leitet _log() immer in den Hauptthread.

        tkinter ist NICHT thread-safe. Alle GUI-Updates müssen im Hauptthread
        laufen. Aufruf aus Background-Threads via after(0, ...) ist korrekt.
        """
        if threading.current_thread() is threading.main_thread():
            self._log(msg, tag)
        else:
            self.after(0, lambda m=msg, t=tag: self._log(m, t))

    def _busy(self, on):
        self.busy = on
        self._dot.config(fg=YELLOW if on else GREEN)
        if on: self._prog.start(10)
        else:  self._prog.stop(); self._prog["value"] = 0

    def _upd_fn(self):
        pfx = self.pfx_var.get().strip() or self.scan_date.strftime("%Y-%m-%d")
        self._fn_lbl.config(text=f"→  {self.dir_var.get()}/{pfx}.pdf")

    def _upd_pages(self):
        n = len(self.pages)
        self._pg_lbl.config(text=f"{n} Seite(n)")
        if n == 0:
            self._pages_lbl.config(text="—  keine Seiten  —", fg=SUB)
        else:
            lines = [f"  {i+1}. {Path(p).name}" for i, p in enumerate(self.pages[-5:])]
            extra = f"\n  … (+{n-5} weitere)" if n > 5 else ""
            self._pages_lbl.config(
                text=f"{n} Seite(n) bereit\n" + "\n".join(lines) + extra, fg=GREEN)
        self._strip.set_pages(self.pages)
        # Mehrseitenscan-Status
        if self._multi_var.get():
            target = self._multi_n.get()
            if target > 0:
                rem = target - n
                self._multi_hint.config(
                    text=f"Noch {rem} Seite(n) ausstehend" if rem > 0
                         else "✓ Alle Seiten gesammelt — bereit zum Speichern",
                    fg=YELLOW if rem > 0 else GREEN)
            else:
                self._multi_hint.config(text=f"{n} Seite(n) gesammelt (unbegrenzt)", fg=TEAL)

    def _pick_date(self):
        dlg = DatePicker(self, self.scan_date)
        if dlg.result:
            self.scan_date = dlg.result
            self._date_lbl.config(text=self.scan_date.strftime("%d.%m.%Y"))
            self.pfx_var.set(self.scan_date.strftime("%Y-%m-%d"))
            self._upd_creation_date_lbl()

    def _set_today(self):
        self.scan_date = date.today()
        self._date_lbl.config(text=self.scan_date.strftime("%d.%m.%Y"))
        self.pfx_var.set(self.scan_date.strftime("%Y-%m-%d"))
        self._upd_creation_date_lbl()

    def _pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get())
        if d: self.dir_var.set(d)

    def _toggle_multi(self):
        if self._multi_var.get():
            self._multi_body.pack(fill="x")
        else:
            self._multi_body.pack_forget()
            self._multi_hint.config(text="")

    # ── Geräteliste verwalten ─────────────────────────────────────────────────
    def _rebuild_device_list(self):
        """Listbox im GERÄT-Card neu befüllen."""
        self._dev_list.delete(0, "end")
        for i, d in enumerate(self.known_devices):
            dev  = d["device"]
            desc = d.get("desc", "")
            active = (dev == self.device)
            sym  = "●" if active else "○"
            col  = TEAL  if active else TEXT
            hint = f"  {desc[:38]}" if desc else ""
            self._dev_list.insert("end", f"  {sym}  {dev}{hint}")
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
        self._dev_hdr.config(text=dev)
        # Gerät auch in die bekannte Liste aufnehmen, falls neu
        if not any(d["device"] == dev for d in self.known_devices):
            self.known_devices.append({"device": dev, "desc": desc})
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
        """Callback aus ScannerSearchDialog – Gerät aktivieren."""
        self._set_active_device(dev, desc)

    # ── Crop-Callbacks ────────────────────────────────────────────────────────
    def _crop_changed(self, value):
        """Callback von CropCanvas – zeigt/versteckt den Beschneiden-Button."""
        mm = value
        if mm:
            l, t, w, h = mm
            self._crop_info.config(
                text=f"Ausschnitt: {w:.0f} × {h:.0f} mm  (L{l:.0f} T{t:.0f})",
                fg=YELLOW)
            self._cut_frame.pack(fill="x", pady=(0,4))   # Button einblenden
        else:
            self._crop_info.config(text="Kein Ausschnitt gewählt", fg=SUB)
            self._cut_frame.pack_forget()                  # Button ausblenden

    def _reset_crop(self):
        self._cc.reset_crop()
        self._cut_frame.pack_forget()

    def _undo_crop(self):
        """Letzten Crop-Schritt rückgängig machen (auch über Toolbar-Button)."""
        self._cc._undo_crop()

    def _undo_action(self):
        """Undo für Annotations und Crop (Toolbar + Ctrl+Z)."""
        self._cc._undo_all()

    # ── Annotation-Tools ──────────────────────────────────────────────────────
    def _set_tool(self, tool: str | None) -> None:
        """Aktiviert ein Tool und hebt den Button hervor."""
        self._current_tool = tool
        self._cc.set_tool(tool)
        # Visuelles Feedback: aktiver Button bekommt ACCENT-Hintergrund
        for name, btn in self._tool_btns.items():
            btn.config(bg=ACCENT if name == tool else PANEL)
        if tool == "text":
            # Aktuelle Einstellungen sofort übergeben
            self._update_text_props()

        if tool is None:
            self._log("Kein Tool aktiv – Crop-Modus")
        else:
            labels = {"redact": "Schwärzen", "erase": "Radieren",
                      "text":   "Text — auf Bild klicken, Enter bestätigt, Esc bricht ab",
                      "highlight": "Textmarker"}
            self._log(f"Tool: {labels.get(tool, tool)}")

    def _set_hl_color(self, color: str) -> None:
        self._cc.set_highlight_color(color)

    def _update_text_props(self, *_) -> None:
        """Schriftgröße und -farbe an CropCanvas weitergeben."""
        try:
            size  = int(self._txt_size_var.get())
            color = self._txt_color_var.get()
            self._cc.set_text_props(size, color)
        except (ValueError, AttributeError):
            pass

    def _bake_annotations(self, page_idx: int) -> str:
        """
        Rendert alle Annotations für Seite page_idx via PIL auf eine neue
        Temp-TIFF-Datei. Das Original-TIFF bleibt unverändert.
        Gibt den Pfad zur gebakten Datei zurück (oder Original wenn keine Anns).
        """
        from PIL import ImageDraw, ImageFont as _IFont
        anns = self._annotations.get(page_idx, [])
        src  = self.pages[page_idx]
        if not anns:
            return src
        try:
            img = Image.open(src).convert("RGB")
            ow, oh = img.size
            draw = ImageDraw.Draw(img, "RGBA")

            for ann in anns:
                rx0, ry0, rx1, ry1 = ann["coords"]
                x0 = int(rx0 * ow); y0 = int(ry0 * oh)
                x1 = int(rx1 * ow); y1 = int(ry1 * oh)
                t  = ann["type"]

                if t == "redact":
                    draw.rectangle([x0, y0, x1, y1], fill=(0, 0, 0))

                elif t == "erase":
                    draw.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))

                elif t == "highlight":
                    hex_c = ann.get("color", "#FFD60A")
                    alpha = int(ann.get("alpha", 0.35) * 255)
                    r = int(hex_c[1:3], 16)
                    g = int(hex_c[3:5], 16)
                    b = int(hex_c[5:7], 16)
                    # Separates RGBA-Overlay für korrekte Transparenz
                    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
                    od = ImageDraw.Draw(overlay)
                    od.rectangle([x0, y0, x1, y1], fill=(r, g, b, alpha))
                    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
                    draw = ImageDraw.Draw(img, "RGBA")   # Draw auf neuem img

                elif t == "text":
                    txt  = ann.get("text", "")
                    hex_c = ann.get("color", "#FF453A")
                    size = ann.get("size", 14)
                    r = int(hex_c[1:3], 16)
                    g = int(hex_c[3:5], 16)
                    b = int(hex_c[5:7], 16)
                    # size in pt; A4 = 595pt breit → px = pt * (image_width / 595)
                    px = max(8, round(size * ow / 595))
                    try:
                        font = _IFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", px)
                    except Exception:
                        try:
                            font = _IFont.truetype("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", px)
                        except Exception:
                            font = _IFont.load_default()
                    draw.text((x0, y0), txt, fill=(r, g, b), font=font)

            _fd, out = tempfile.mkstemp(suffix=".tiff", prefix="baked_")
            os.close(_fd)
            img.save(out, format="TIFF")
            return out
        except Exception as e:
            self._log_safe(f"⚠  Baking fehlgeschlagen (Seite {page_idx+1}): {e}", "warn")
            return src

    def _zoom_in(self):  self._cc.zoom_in()
    def _zoom_out(self): self._cc.zoom_out()
    def _zoom_fit(self): self._cc.zoom_fit()

    def _rotate(self, deg):
        self._cc.rotate(deg)
        self._log(f"Seite um {deg}° gedreht")

    # ── Auto-Crop ─────────────────────────────────────────────────────────────
    def _auto_crop(self):
        """Startet Auto-Crop in einem Thread – kein UI-Freeze bei HQ-Scans."""
        if not self._cc.has_image(): return
        threading.Thread(target=self._t_auto_crop, daemon=True).start()

    def _t_auto_crop(self):
        """
        Thread: Erkennt weißen Rand via PIL getbbox() (nativ-C, ~100× schneller
        als Python-Pixel-Loop). Setzt Crop-Koordinaten zurück im Hauptthread.
        """
        try:
            # Graustufen-Konvertierung, dann Schwellwert: Pixel < 235 = Inhalt
            img  = self._cc._disp.convert("L")
            thr  = 235
            # Pixel < thr → 255 (Inhalt sichtbar), sonst 0 (Rand = schwarz)
            mask = img.point(lambda p: 255 if p < thr else 0, "L")
            bbox = mask.getbbox()   # (left, top, right, bottom) des Inhalts
            if not bbox:
                self.after(0, lambda: self._log("Auto-Crop: kein Inhalt erkannt", "warn"))
                return
            ow, oh = img.size
            m = 0.006   # kleiner Rand-Puffer
            crop = (max(0.0, bbox[0] / ow - m), max(0.0, bbox[1] / oh - m),
                    min(1.0, bbox[2] / ow + m), min(1.0, bbox[3] / oh + m))

            def _apply():
                self._cc._crop = crop
                self._cc._render(); self._cc._fire()
                mm = self._cc.get_crop_mm()
                if mm:
                    self._log(f"Auto-Crop: {mm[2]:.0f} × {mm[3]:.0f} mm", "ok")
            self.after(0, _apply)
        except Exception as e:
            self.after(0, lambda: self._log(f"Auto-Crop-Fehler: {e}", "err"))

    # ── Physisches Beschneiden ────────────────────────────────────────────────
    def _apply_crop(self):
        """
        Schneidet die aktive Seite physisch auf den Crop-Bereich zu.
        Überschreibt das TIFF und aktualisiert Canvas + Thumbnail.
        """
        if not self._cc.has_crop():
            messagebox.showwarning("Kein Bereich",
                "Bitte zuerst einen Bereich mit der Maus auswählen.")
            return
        if not (0 <= self._active_idx < len(self.pages)):
            messagebox.showinfo("Kein Scan",
                "Beschneiden funktioniert auf gescannten Seiten.\n"
                "Bitte zuerst eine Seite scannen und im rechten\n"
                "Streifen auswählen.")
            return
        path = self.pages[self._active_idx]
        ok   = self._cc.crop_and_save(path)
        if ok:
            self._strip.refresh_thumb(self._active_idx)
            iw = self._cc._disp.width  if self._cc._disp else 0
            ih = self._cc._disp.height if self._cc._disp else 0
            self._log(f"✓ Seite {self._active_idx+1} beschnitten → {iw}×{ih} px", "ok")
            self._cut_frame.pack_forget()
        else:
            self._log("✗ Beschneiden fehlgeschlagen", "err")

    def _thumb_select(self, idx, path):
        # Aktuelle Annotations der alten Seite zurückschreiben
        if self._active_idx >= 0:
            self._annotations[self._active_idx] = list(self._cc._anns)
        self._active_idx = idx
        self._cc.load(path)
        # Annotations der neuen Seite wiederherstellen
        anns = self._annotations.setdefault(idx, [])
        self._cc.set_annotations(anns)
        self._cut_frame.pack_forget()   # Crop-Button beim Seitenwechsel verstecken

    # ── Scan-Befehl ───────────────────────────────────────────────────────────
    def _corrections(self, path: str) -> str:
        """Helligkeit/Kontrast anwenden; gibt Pfad zur angepassten Datei zurück.
        Bei Fehler wird der Originalpfad zurückgegeben und eine Warnung geloggt.
        """
        br, co = self.br_var.get(), self.co_var.get()
        if br == 100 and co == 100:
            return path
        try:
            img = Image.open(path)
            if br != 100:
                img = ImageEnhance.Brightness(img).enhance(br / 100)
            if co != 100:
                img = ImageEnhance.Contrast(img).enhance(co / 100)
            _fd, out = tempfile.mkstemp(suffix=".tiff", prefix="adj_")
            os.close(_fd)
            img.save(out)
            return out
        except (OSError, SyntaxError) as e:
            self._log_safe(f"⚠  Bildkorrektur fehlgeschlagen: {e}", "warn")
            return path   # Original verwenden

    def _scan_cmd(self, outfile: str, src_override: str | None = None) -> list[str]:
        src = src_override or self.source_var.get()
        cmd = ["scanimage", f"--device={self.device}",
               f"--resolution={self.dpi_var.get()}",
               f"--mode={self.color_var.get()}",
               "--format=tiff", f"--output-file={outfile}"]
        if src != "Flatbed":
            cmd.append(f"--source={src}")
        mm = self._cc.get_crop_mm()
        if mm:
            l, t, w, h = mm
            cmd += ["-l", str(l), "-t", str(t), "-x", str(w), "-y", str(h)]
        else:
            cmd += [f"--width={A4_W_MM}", f"--height={A4_H_MM}"]
        return cmd

    # ── Vorschau-Scan ─────────────────────────────────────────────────────────
    def _do_preview(self):
        if self.busy: return
        self._busy(True)
        threading.Thread(target=self._t_preview, daemon=True).start()

    def _t_preview(self):
        _fd, tmp = tempfile.mkstemp(suffix=".tiff", prefix="prev_")
        os.close(_fd)
        try:
            self._log_safe(f"Lade Vorschau ({PREVIEW_DPI} dpi, A4) …")
            cmd = ["scanimage", f"--device={self.device}",
                   f"--resolution={PREVIEW_DPI}",
                   f"--mode={self.color_var.get()}",
                   "--format=tiff", f"--output-file={tmp}",
                   f"--width={A4_W_MM}", f"--height={A4_H_MM}"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or "scanimage-Fehler")
            if not os.path.exists(tmp) or os.path.getsize(tmp) < 500:
                raise RuntimeError("Vorschau-Datei leer")
            self._active_idx = -1   # Vorschau ist keine gespeicherte Seite
            self.after(0, lambda: self._cc.load(tmp))
            self._log_safe("✓ Vorschau geladen — Bereich ziehen, dann ggf. beschneiden", "ok")
        except Exception as e:
            self._log_safe(f"✗ Vorschau-Fehler: {e}", "err")
        finally:
            self.after(0, lambda: self._busy(False))

    # ── Einzelseite scannen ───────────────────────────────────────────────────
    def _scan_page(self):
        if self.busy: return
        if self._multi_var.get():
            target = self._multi_n.get()
            if target > 0 and len(self.pages) >= target:
                messagebox.showinfo("Mehrseitenscan",
                    f"Bereits {target} Seite(n) gescannt.\n"
                    "Jetzt «Als PDF speichern» wählen.")
                return
        self._busy(True)
        threading.Thread(target=self._t_scan, daemon=True).start()

    def _t_scan(self):
        _fd, tmp = tempfile.mkstemp(suffix=".tiff", prefix="scan_")
        os.close(_fd)
        try:
            n = len(self.pages)+1
            self._log_safe(f"Scanne Seite {n} (A4, {self.dpi_var.get()} dpi) …")
            r = subprocess.run(self._scan_cmd(tmp),
                               capture_output=True, text=True, timeout=90)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or "scanimage-Fehler")
            if not os.path.exists(tmp) or os.path.getsize(tmp) < 1000:
                raise RuntimeError("Scan-Datei leer")
            adj = self._corrections(tmp)
            if adj != tmp: os.remove(tmp); tmp = adj
            self.pages.append(tmp)
            self._active_idx = len(self.pages)-1
            page_idx = self._active_idx
            def _show(p=tmp, idx=page_idx):
                self._cc.load(p)
                self._cc.set_annotations(self._annotations.setdefault(idx, []))
            self.after(0, _show)
            self.after(0, self._upd_pages)
            self._log_safe(f"✓ Seite {len(self.pages)} gescannt", "ok")
            if self._multi_var.get():
                target = self._multi_n.get()
                if target > 0 and len(self.pages) >= target:
                    self._log_safe(f"Mehrseitenscan: {target} Seiten erreicht", "ok")
        except Exception as e:
            self._log_safe(f"✗ Scan-Fehler: {e}", "err")
            if os.path.exists(tmp): os.remove(tmp)
        finally:
            self.after(0, lambda: self._busy(False))

    # ── ADF ───────────────────────────────────────────────────────────────────
    def _scan_adf(self):
        if self.busy: return
        self._busy(True)
        threading.Thread(target=self._t_adf, daemon=True).start()

    def _t_adf(self):
        tmpdir  = tempfile.mkdtemp(prefix="adf_")
        pattern = os.path.join(tmpdir, "page_%03d.tiff")
        mm      = self._cc.get_crop_mm()
        cmd     = ["scanimage", f"--device={self.device}",
                   f"--resolution={self.dpi_var.get()}",
                   f"--mode={self.color_var.get()}",
                   "--source=ADF", "--format=tiff",
                   f"--batch={pattern}", "--batch-count=99"]
        if mm:
            l, t, w, h = mm
            cmd += ["-l", str(l), "-t", str(t), "-x", str(w), "-y", str(h)]
        else:
            cmd += [f"--width={A4_W_MM}", f"--height={A4_H_MM}"]
        self._log_safe("ADF-Einzug (A4) …")
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            # SANE: returncode 7 = keine weiteren Seiten im ADF (kein Fehler)
            found = sorted(Path(tmpdir).glob("page_*.tiff"))
            if r.returncode not in (0, 7) and not found:
                raise RuntimeError(
                    f"ADF-Fehler (code {r.returncode}): {r.stderr.strip() or '?'}")
            elif r.returncode not in (0, 7):
                self._log_safe(f"ADF-Warnung (code {r.returncode}): "
                          f"{r.stderr.strip()[:80]}", "warn")
            if not found: raise RuntimeError("Keine ADF-Seiten eingezogen")
            for p in found:
                adj = self._corrections(str(p))
                if adj != str(p): os.remove(str(p))
                self.pages.append(adj)
            self._active_idx = len(self.pages)-1
            page_idx = self._active_idx
            def _show_adf(idx=page_idx):
                self._cc.load(self.pages[idx])
                self._cc.set_annotations(self._annotations.setdefault(idx, []))
            self.after(0, _show_adf)
            self.after(0, self._upd_pages)
            self._log_safe(f"✓ {len(found)} Seiten via ADF gescannt", "ok")
        except Exception as e:
            self._log_safe(f"✗ ADF-Fehler: {e}", "err")
        finally:
            self.after(0, lambda: self._busy(False))

    # ── Schnell-Scan ──────────────────────────────────────────────────────────
    def _quick_scan(self):
        if self.busy: return
        self._busy(True)
        threading.Thread(target=self._t_quick, daemon=True).start()

    def _t_quick(self):
        _fd, tmp = tempfile.mkstemp(suffix=".tiff", prefix="qs_")
        os.close(_fd)
        try:
            self._log_safe("⚡ Schnell-Scan (A4) …")
            r = subprocess.run(self._scan_cmd(tmp),
                               capture_output=True, text=True, timeout=90)
            if r.returncode != 0: raise RuntimeError(r.stderr.strip() or "Fehler")
            if not os.path.exists(tmp) or os.path.getsize(tmp) < 1000:
                raise RuntimeError("Scan leer")
            adj = self._corrections(tmp)
            if adj != tmp: os.remove(tmp); tmp = adj
            self.pages.append(tmp)
            self._active_idx = len(self.pages)-1
            page_idx = self._active_idx
            def _show_qs(p=tmp, idx=page_idx):
                self._cc.load(p)
                self._cc.set_annotations(self._annotations.setdefault(idx, []))
            self.after(0, _show_qs)
            self.after(0, self._upd_pages)
            out = self._auto_path()
            self._t_ocr(out)
        except Exception as e:
            self._log_safe(f"✗ Schnell-Scan-Fehler: {e}", "err")
            self.after(0, lambda: self._busy(False))

    def _auto_path(self):
        pfx  = self.pfx_var.get().strip() or self.scan_date.strftime("%Y-%m-%d")
        d    = self.dir_var.get()
        base = os.path.join(d, f"{pfx}.pdf")
        if not os.path.exists(base): return base
        for i in range(1, 999):
            c = os.path.join(d, f"{pfx}_{i:03d}.pdf")
            if not os.path.exists(c): return c
        return base

    # ── Seiten verwalten ──────────────────────────────────────────────────────
    def _rm_last(self):
        if not self.pages: return
        removed_idx = len(self.pages) - 1
        self._annotations.pop(removed_idx, None)
        p = self.pages.pop()
        try: os.remove(p)
        except Exception: pass
        self._active_idx = len(self.pages)-1
        if self.pages:
            idx = self._active_idx
            self._cc.load(self.pages[-1])
            self._cc.set_annotations(self._annotations.setdefault(idx, []))
        else:
            self._cc.clear()
            self._cut_frame.pack_forget()
        self._upd_pages()
        self._log("Letzte Seite entfernt")

    def _rm_all(self):
        for p in self.pages:
            try: os.remove(p)
            except Exception: pass
        self.pages.clear()
        self._annotations.clear()
        self._active_idx = -1
        self._cc.clear()
        self._cut_frame.pack_forget()
        self._upd_pages()
        self._log("Alle Seiten gelöscht")

    # ── PDF speichern ─────────────────────────────────────────────────────────
    def _save_pdf(self):
        if not self.pages:
            messagebox.showwarning("Keine Seiten", "Zuerst Seiten scannen!")
            return
        pfx  = self.pfx_var.get().strip() or self.scan_date.strftime("%Y-%m-%d")
        init = os.path.join(self.dir_var.get(), f"{pfx}.pdf")
        path = filedialog.asksaveasfilename(
            defaultextension=".pdf",
            filetypes=[("PDF", "*.pdf"), ("Alle", "*.*")],
            initialfile=os.path.basename(init),
            initialdir=os.path.dirname(init),
            title="PDF speichern als …")
        if not path: return
        self.dir_var.set(str(Path(path).parent))
        # Annotations der aktuell angezeigten Seite sichern bevor der Thread startet
        if self._active_idx >= 0:
            self._annotations[self._active_idx] = list(self._cc._anns)
        self._busy(True)
        threading.Thread(target=self._t_ocr, args=(path,), daemon=True).start()

    def _t_ocr(self, out_path):
        lang   = self.lang_var.get()
        tmpdir = tempfile.mkdtemp(prefix="ocr_")
        parts  = []
        baked_temps = []   # Temp-Dateien vom Baking → nachher aufräumen
        try:
            self._log_safe(f"OCR … ({lang}, {len(self.pages)} Seite(n))")
            for i, img_path in enumerate(self.pages):
                self._log_safe(f"  Seite {i+1}/{len(self.pages)} …")
                # Annotations einbacken (gibt Original zurück wenn keine vorhanden)
                src = self._bake_annotations(i)
                if src != img_path:
                    baked_temps.append(src)
                stem = os.path.join(tmpdir, f"p{i:04d}")
                r = subprocess.run(
                    ["tesseract", src, stem, "-l", lang, "pdf",
                     "-c", "pdf_font_name=Times New Roman"],
                    capture_output=True, text=True, timeout=180)
                pdf = stem + ".pdf"
                if r.returncode != 0 or not os.path.exists(pdf):
                    raise RuntimeError(f"Tesseract S.{i+1}: " + (r.stderr.strip() or "?"))
                parts.append(pdf)
            if len(parts) == 1:
                shutil.copy2(parts[0], out_path)
            else:
                self._merge(parts, out_path)
            self._set_pdf_metadata(out_path)
            # Dateisystem-Zeitstempel (atime + mtime) auf scan_date setzen,
            # damit Nemo und andere Dateimanager das korrekte Datum anzeigen.
            try:
                from datetime import datetime as _dt
                ts = _dt(self.scan_date.year,
                         self.scan_date.month,
                         self.scan_date.day).timestamp()
                os.utime(out_path, (ts, ts))
            except OSError as _e:
                self._log_safe(f"⚠  Dateidatum konnte nicht gesetzt werden: {_e}", "warn")
            kb = os.path.getsize(out_path) / 1024
            self._log_safe(f"✓ PDF: {Path(out_path).name}  "
                      f"({len(self.pages)} Seiten · {kb:.0f} KB)", "ok")
            save_config(self._collect())
            self.after(0, lambda: messagebox.showinfo(
                "Fertig", f"PDF gespeichert:\n{out_path}\n\n"
                f"{len(self.pages)} Seite(n)  ·  {kb:.0f} KB"))
        except Exception as e:
            self._log_safe(f"✗ OCR/PDF-Fehler: {e}", "err")
            self.after(0, lambda: messagebox.showerror("Fehler", str(e)))
        finally:
            for f in parts:
                try: os.remove(f)
                except OSError: pass
            for f in baked_temps:
                try: os.remove(f)
                except OSError: pass
            try: shutil.rmtree(tmpdir, ignore_errors=True)
            except OSError: pass
            self.after(0, lambda: self._busy(False))

    def _set_pdf_metadata(self, path):
        """Schreibt die PDF-Metadaten in die fertige Datei (pikepdf oder pypdf).

        CreationDate wird immer aus self.scan_date abgeleitet und gesetzt,
        unabhängig davon, ob weitere Felder befüllt sind.
        """
        title    = self.meta_title_var.get().strip()
        subject  = self.meta_subject_var.get().strip()
        author   = self.meta_author_var.get().strip()
        keywords = self.meta_keywords_var.get().strip()
        producer = self.meta_producer_var.get().strip()
        creator  = self.meta_creator_var.get().strip()
        trapped  = self.meta_trapped_var.get()   # "Unknown" | "True" | "False"

        # PDF-Datumsformat: D:YYYYMMDDHHmmSS  (Uhrzeit Mitternacht, da nur Datum bekannt)
        creation_date_pdf = self.scan_date.strftime("D:%Y%m%d000000")
        # ISO 8601 für XMP:  YYYY-MM-DD
        creation_date_xmp = self.scan_date.strftime("%Y-%m-%d")

        # ── Versuch 1: pikepdf ────────────────────────────────────────────────
        try:
            import pikepdf
            pdf = pikepdf.open(path, allow_overwriting_input=True)
            info = pdf.docinfo
            info["/CreationDate"] = creation_date_pdf   # immer setzen
            if title:    info["/Title"]    = title
            if subject:  info["/Subject"]  = subject
            if author:   info["/Author"]   = author
            if keywords: info["/Keywords"] = keywords
            if producer: info["/Producer"] = producer
            if creator:  info["/Creator"]  = creator
            if trapped != "Unknown":
                info["/Trapped"] = f"/{trapped}"
            try:
                with pdf.open_metadata() as xmp:
                    xmp["xmp:CreateDate"] = creation_date_xmp  # immer setzen
                    if title:    xmp["dc:title"]        = title
                    if subject:  xmp["dc:description"]  = subject
                    if author:   xmp["dc:creator"]      = [author]
                    if keywords: xmp["pdf:Keywords"]    = keywords
                    if producer: xmp["pdf:Producer"]    = producer
                    if creator:  xmp["xmp:CreatorTool"] = creator
            except Exception:
                pass   # XMP optional – /Info-Dict reicht
            # Atomisches Schreiben: erst Temp-Datei, dann verschieben
            tmp_path = path + ".meta_tmp.pdf"
            pdf.save(tmp_path)
            shutil.move(tmp_path, path)
            return
        except ImportError:
            pass

        # ── Versuch 2: pypdf ──────────────────────────────────────────────────
        try:
            from pypdf import PdfWriter, PdfReader
            reader = PdfReader(path)
            writer = PdfWriter()
            for page in reader.pages:
                writer.add_page(page)
            meta_dict = {"/CreationDate": creation_date_pdf}  # immer setzen
            if title:    meta_dict["/Title"]    = title
            if subject:  meta_dict["/Subject"]  = subject
            if author:   meta_dict["/Author"]   = author
            if keywords: meta_dict["/Keywords"] = keywords
            if producer: meta_dict["/Producer"] = producer
            if creator:  meta_dict["/Creator"]  = creator
            if trapped != "Unknown":
                meta_dict["/Trapped"] = f"/{trapped}"
            writer.add_metadata(meta_dict)
            import tempfile, shutil as _sh
            tmp = path + ".meta_tmp.pdf"
            with open(tmp, "wb") as fh:
                writer.write(fh)
            _sh.move(tmp, path)
            return
        except ImportError:
            pass

        self._log("⚠  PDF-Metadaten: weder pikepdf noch pypdf verfügbar", "warn")

    @staticmethod
    def _merge(parts, out):
        r = subprocess.run(
            ["gs", "-dNOPAUSE", "-dBATCH", "-sDEVICE=pdfwrite",
             f"-sOutputFile={out}"] + parts,
            capture_output=True, timeout=180)
        if r.returncode == 0: return
        try:
            import pikepdf
            pdf = pikepdf.Pdf.new()
            for p in parts: pdf.pages.extend(pikepdf.Pdf.open(p).pages)
            pdf.save(out); return
        except ImportError: pass
        try:
            from pypdf import PdfWriter
            w = PdfWriter()
            for p in parts: w.append(p)
            with open(out, "wb") as f: w.write(f)
            return
        except ImportError: pass
        raise RuntimeError("PDF-Merge fehlgeschlagen.\nsudo apt install ghostscript")


# ── Start ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    missing = [t for t in ("scanimage", "tesseract")
               if subprocess.run(["which", t], capture_output=True).returncode != 0]
    if missing:
        print(f"FEHLER: {', '.join(missing)} fehlt.")
        print("  sudo apt install sane-utils tesseract-ocr tesseract-ocr-deu ghostscript")
        sys.exit(1)
    App().mainloop()
