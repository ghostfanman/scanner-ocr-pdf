"""Tk-Regressionstest mit vollständig isolierten Einstellungen."""
import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import scanner_ocr_improved as scanner
from ui_scaling import automatic_scale


class AutomaticScalingTests(unittest.TestCase):
    def test_4k_is_readable_even_when_dpi_detection_reports_96(self):
        self.assertEqual(automatic_scale(3840, 2160, 96), 2.0)
        self.assertEqual(automatic_scale(3840, 2160, 162), 2.0)

    def test_small_screen_limits_scaling(self):
        self.assertEqual(automatic_scale(1920, 1080, 96), 1.0)
        self.assertLessEqual(automatic_scale(1920, 1080, 192), 1.5)


@unittest.skipUnless(os.environ.get("DISPLAY"), "Grafische Sitzung erforderlich")
class LayoutTests(unittest.TestCase):
    def test_startup_does_not_save_and_actions_fit_small_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = copy.deepcopy(scanner.DEFAULTS)
            config["window"] = "1100x700"
            config["ui_scale"] = "100 %"
            with patch.object(scanner, "CONFIG_DIR", Path(tmp)), \
                 patch.object(scanner, "CONFIG_FILE", Path(tmp) / "settings.json"), \
                 patch.object(scanner, "load_config", return_value=config), \
                 patch.object(scanner, "save_config") as save:
                app = scanner.App()
                try:
                    app.after(350, app.quit)
                    app.mainloop()
                    save.assert_not_called()
                    self.assertEqual(app.winfo_width(), 1100)
                    for button in app._action_buttons:
                        self.assertTrue(button.winfo_viewable())
                        self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                             app.winfo_rooty() + app.winfo_height())
                    app.meta_title_var.set("Testtitel")
                    app.after(300, app.quit)
                    app.mainloop()
                    save.assert_called_once()
                    self.assertEqual(save.call_args.args[0]["meta_title"], "Testtitel")
                finally:
                    app.destroy()

    def test_4k_and_live_scaling_preserve_content_and_original_dimensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = copy.deepcopy(scanner.DEFAULTS)
            config.update(window="3840x2014", ui_scale="Automatisch",
                          layout_version=2, sash_positions=[341, 3614])
            with patch.object(scanner, "CONFIG_DIR", Path(tmp)), \
                 patch.object(scanner, "CONFIG_FILE", Path(tmp) / "settings.json"), \
                 patch.object(scanner, "load_config", return_value=config), \
                 patch.object(scanner, "save_config") as save, \
                 patch.object(scanner, "automatic_scale", return_value=2.0):
                app = scanner.App()
                try:
                    if app.winfo_screenwidth() < 3200 or app.winfo_screenheight() < 1800:
                        self.skipTest("4K-Bildschirm erforderlich")
                    app.after(200, app.quit)
                    app.mainloop()
                    self.assertEqual(app.ui_scale, 2.0)
                    self.assertGreaterEqual(app._paned.sash_coord(0)[0], 680)
                    button = app._action_buttons[1]     # normaler Knopf, der erste ist größer
                    font = app.tk.splitlist(button.cget("font"))
                    self.assertEqual(int(font[1]), -28)
                    original_padding = button.cget("pady")
                    app.pages = ["test-page.tiff"]
                    app._annotations[0] = [{"kind": "text", "text": "Beispiel"}]
                    for choice in ("100 %", "200 %", "100 %", "200 %"):
                        app._scale_choice.set(choice)
                        app._set_ui_scale()
                    self.assertEqual(button.cget("pady"), original_padding)
                    self.assertEqual(app.tk.splitlist(button.cget("font")), font)
                    self.assertEqual(app.pages, ["test-page.tiff"])
                    self.assertEqual(app._annotations[0][0]["text"], "Beispiel")
                    self.assertEqual((app._strip.TW, app._strip.TH), (280, 380))
                    for button in app._action_buttons:
                        self.assertTrue(button.winfo_viewable())
                        self.assertGreaterEqual(button.winfo_height(), 60)
                        self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                             app.winfo_rooty() + app.winfo_height())
                    self.assertEqual(app._collect()["ui_scale"], "200 %")
                    save.assert_not_called()
                finally:
                    app.destroy()
