import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import configure as c


@patch.dict(os.environ, {}, clear=True)
class ConfigTests(unittest.TestCase):
    def test_defaults_match_baseline(self):
        for name, text in c.render(c.settings((c.ROOT / ".env.alerts.example").read_text())).items():
            self.assertEqual(text, (c.ROOT / name).read_text())

    def test_profiles(self):
        for profile, limit in (("development", "2"), ("production", "20"), ("admission", "60")):
            self.assertIn(" > " + limit + "\n", c.render(c.settings("PROFILE=" + profile))[c.FILES[0]])

    def test_override(self):
        cfg = c.settings("PROFILE=admission\nSPAM_THRESHOLD=7\nERROR_RATE_THRESHOLD=0.025")
        rules = c.render(cfg)[c.FILES[0]]
        self.assertIn(">= 7", rules)
        self.assertIn("above 2.5 percent", rules)

    def test_performance_config(self):
        rules = c.render(c.settings("LLM_P95_SECONDS=25\nHTTP_INFLIGHT_THRESHOLD=75"))[c.FILES[0]]
        self.assertIn(" > 25", rules)
        self.assertIn(" > 75", rules)
        for bad in ("LLM_P95_SECONDS=600", "LLM_ERROR_RATE_THRESHOLD=1.5",
                    "LLM_DOWN_MIN_REQUESTS=30", "PERF_WINDOW=10s"):
            with self.assertRaises(ValueError):
                c.settings(bad)

    def test_validation(self):
        for bad in ("PROFILE=unknown", "PROFILE=x\nPROFILE=production", "OTHER=1",
                    "ERROR_RATE_THRESHOLD=1.1", "SPAM_WINDOW=30s", "TRAFFIC_DURATION=-1m",
                    "ALERT_REPEAT_INTERVAL=65s", "AUTO_INVESTIGATE=maybe",
                    "SPAM_THRESHOLD=1 or vector(1)", "AI_INVESTIGATION_COOLDOWN=0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                c.settings(bad)

    def test_ai_override(self):
        os.environ["AUTO_INVESTIGATE"] = "0"
        self.assertEqual(c.settings("AUTO_INVESTIGATE=true")["AUTO_INVESTIGATE"], "0")

    def test_rollback(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(c, "OUT", Path(folder)), patch.object(c, "deploy") as deploy:
            def apply(text):
                cfg = c.settings(text)
                path = c.OUT / "stage"
                path.mkdir()
                for name, data in c.render(cfg).items():
                    (path / name).write_text(data)
                c.apply(path, cfg, False)
            apply("")
            old = (c.OUT / "active.json").read_text()
            deploy.side_effect = [OSError(), None]
            with self.assertRaises(OSError):
                apply("PROFILE=development")
            self.assertEqual(old, (c.OUT / "active.json").read_text())
            self.assertEqual(deploy.call_args.args[0], deploy.call_args_list[0].args[0])

    def test_rollback_does_not_restore_obsolete_rules(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(c, "OUT", Path(folder)), patch.object(c, "deploy") as deploy:
            for name in ("Old", "New"):
                path = c.OUT / "stage"
                path.mkdir()
                for file in c.FILES:
                    (path / file).write_text("- alert: " + name)
                if name == "Old":
                    c.apply(path, c.settings(""), True)
                else:
                    deploy.side_effect = [OSError(), None]
                    with self.assertRaises(OSError):
                        c.apply(path, c.settings(""), True)
                    self.assertEqual(deploy.call_args.args[0], deploy.call_args_list[1].args[0])
