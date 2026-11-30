import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent


class DeploymentPackagingTests(unittest.TestCase):
    def test_systemd_installation_copies_both_runtime_modules(self):
        service = (ROOT / "claude-usage-proxy.service").read_text()
        self.assertIn("sudo cp claude_usage_proxy.py /opt/claude-usage-proxy/", service)
        self.assertIn("sudo cp status_model.py /opt/claude-usage-proxy/", service)
        self.assertIn("sudo cp usage_sync.py /opt/claude-usage-proxy/", service)
        self.assertIn("Environment=STATE_FILE=/opt/claude-usage-proxy/usage-snapshot.json", service)

if __name__ == "__main__":
    unittest.main()
