import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ThinkingMetricsWiringTests(unittest.TestCase):
    def test_status_model_contains_metrics_fields(self):
        source = (ROOT / "src/models/dashboard_status.h").read_text()
        for field in ("contextTokens", "contextWindow", "metricsAgeSec",
                      "contextPct", "metricsAvailable", "model[33]"):
            self.assertIn(field, source)

    def test_thinking_order_and_no_progress_bar(self):
        source = (ROOT / "src/display/display.cpp").read_text()
        thinking = source.split("static void drawThinking", 1)[1].split(
            "static void drawWorking", 1)[0]
        self.assertLess(thinking.index('text("Elapsed"'), thinking.index('text("Tokens"'))
        self.assertLess(thinking.index('text("Tokens"'), thinking.index('text("Model"'))
        self.assertNotIn("drawUsageBar", thinking)
        self.assertIn("formatTokenCount", thinking)
        self.assertIn('g_status.metricsAgeSec > 300 ? "~" : ""', thinking)


if __name__ == "__main__":
    unittest.main()
