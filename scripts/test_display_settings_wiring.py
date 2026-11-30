import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class DisplaySettingsWiringTests(unittest.TestCase):
    def test_web_preview_reads_every_display_checkbox(self):
        source = (ROOT / "src/web/web_server.cpp").read_text()
        preview = source.split("function drawPreview()", 1)[1].split(
            "document.querySelectorAll('input[type=checkbox]')", 1
        )[0]

        for key in (
            "showUsagePct",
            "showProgressBar",
            "show7dPct",
            "showResetTime",
        ):
            self.assertIn(
                f"{key}: document.getElementById('{key}').checked", preview
            )

        self.assertIn("if(options.show7dPct)", preview)
        self.assertNotIn("show7dOpus", source)
        self.assertIn("if(options.showProgressBar&&b.available)", preview)
        self.assertIn("if(options.showResetTime&&b.resetsAt)", preview)

    def test_firmware_renderer_uses_every_display_setting(self):
        source = (ROOT / "src/display/display.cpp").read_text()

        for condition in (
            "if (g_settings.showUsagePct)",
            "if (g_settings.showProgressBar && u.available)",
            "if (g_settings.showProgressBar && block.available)",
            "if (g_settings.show7dPct)",
            "if (g_settings.showResetTime && u.resetsAt[0])",
            "if (g_settings.showResetTime && block.resetsAt[0])",
        ):
            self.assertIn(condition, source)
        self.assertNotIn("show7dOpus", source)
        self.assertNotIn("\"OPUS\"", source)

    def test_saved_settings_trigger_immediate_display_update(self):
        main = (ROOT / "src/main.cpp").read_text()
        web = (ROOT / "src/web/web_server.cpp").read_text()

        self.assertIn("webServerConsumeSettingsChanged()", main)
        self.assertIn("|| settingsChanged", main)
        self.assertGreaterEqual(web.count("markSettingsChanged();"), 2)


if __name__ == "__main__":
    unittest.main()
