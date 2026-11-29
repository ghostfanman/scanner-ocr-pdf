"""Gemeinsame Skalierung für Tk-Schriften, Abstände und Bedienfelder."""
import tkinter as tk
from weakref import WeakKeyDictionary


def automatic_scale(width, height, dpi):
    """4K erhält 200 Prozent, kleine Bildschirme bleiben bedienbar."""
    requested = max(1.0, dpi / 96)
    if width >= 3200 and height >= 1800:
        requested = max(requested, 2.0)
    available = min(width / 1100, (height - 100) / 700)
    return max(1.0, min(2.5, round(min(requested, available) * 4) / 4))


class UIScaler:
    """Speichert Originalmaße, damit wiederholtes Umschalten nicht rundet."""
    def __init__(self, root):
        self.root = root
        self.base = WeakKeyDictionary()

    def _numbers(self, widget, value):
        values = widget.tk.splitlist(value) if isinstance(value, str) else value
        if not isinstance(values, (tuple, list)):
            values = (values,)
        return tuple(widget.winfo_pixels(v) for v in values)

    def apply(self, widget, scale):
        if widget not in self.base:
            options = {}
            keys = widget.keys()
            for key in ("padx", "pady", "borderwidth", "highlightthickness",
                        "wraplength", "insertwidth", "selectborderwidth"):
                if key in keys:
                    options[key] = widget.winfo_pixels(widget.cget(key))
            if isinstance(widget, (tk.Frame, tk.LabelFrame, tk.Canvas)):
                for key in ("width", "height"):
                    options[key] = widget.winfo_pixels(widget.cget(key))
            if isinstance(widget, tk.Scale):
                for key in ("length", "sliderlength", "width"):
                    options[key] = widget.winfo_pixels(widget.cget(key))
            if isinstance(widget, tk.PanedWindow):
                for key in ("sashwidth", "sashpad", "handlesize", "handlepad"):
                    options[key] = widget.winfo_pixels(widget.cget(key))
            font = None
            if "font" in keys:
                spec = widget.tk.splitlist(widget.cget("font"))
                # Positive Größen gehören unter anderem zu Dokumentannotationen.
                if len(spec) > 1 and str(spec[1]).lstrip("-").isdigit() and int(spec[1]) < 0:
                    font = spec
            self.base[widget] = (options, font, {})
        options, font, geometry = self.base[widget]
        changes = {key: round(value * scale) for key, value in options.items()}
        if font:
            changes["font"] = (font[0], -max(1, round(abs(int(font[1])) * scale)), *font[2:])
        if changes:
            widget.configure(**changes)
        manager = widget.winfo_manager()
        if manager in ("pack", "grid"):
            info = getattr(widget, manager + "_info")()
            if manager not in geometry:
                geometry[manager] = {key: self._numbers(widget, info[key])
                                     for key in ("padx", "pady", "ipadx", "ipady") if key in info}
            getattr(widget, manager + "_configure")(**{
                key: tuple(round(v * scale) for v in values) if len(values) > 1 else round(values[0] * scale)
                for key, values in geometry[manager].items()})
        for child in widget.winfo_children():
            self.apply(child, scale)


def scale_dialog(dialog, size=None, minimum=None):
    root = dialog._root()
    if not hasattr(root, "_ui_scaler"):
        return
    factor = root.ui_scale
    root._ui_scaler.apply(dialog, factor)
    if size:
        dialog.geometry(f"{round(size[0] * factor)}x{round(size[1] * factor)}")
    if minimum:
        dialog.minsize(*(round(value * factor) for value in minimum))
