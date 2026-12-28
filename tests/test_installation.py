"""Installation regressions: directory independence and private diagnostics."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import setup
from scripts import doctor


class InstallationTests(unittest.TestCase):
    def test_doctor_runs_without_installed_dependencies_or_config_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            script = root / "scripts" / "doctor.py"
            shutil.copyfile(doctor.__file__, script)
            (root / "requirements.txt").write_text("zorvex-missing-test-package>=1\n", encoding="utf-8")
            (root / "config").mkdir()
            config = root / "config" / "api_keys.json"
            payload = b'{"gemini_api_key": "do-not-show", "assistant_name": "Zorvex"}'
            config.write_bytes(payload)
            result = subprocess.run(
                [sys.executable, "-I", "-S", str(script), "--json"],
                cwd=root.parent, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(result.stdout)
            self.assertFalse(report["ready"])
            self.assertTrue(any(check["name"] == "dependencies" and check["status"] == "error"
                                for check in report["checks"]))
            self.assertNotIn("do-not-show", result.stdout + result.stderr)
            self.assertEqual(config.read_bytes(), payload)
            self.assertEqual(sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                                    if path.is_file()),
                             ["config/api_keys.json", "requirements.txt", "scripts/doctor.py"])

    def test_setup_commands_use_the_repository_directory(self):
        with patch.object(setup.subprocess, "run") as run:
            setup._run("Check", ["python", "--version"])
        run.assert_called_once_with(["python", "--version"], check=True, cwd=setup.HERE)

    def test_diagnostics_never_display_corrupt_credentials_or_write_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("", encoding="utf-8")
            (root / "config").mkdir()
            config = root / "config" / "api_keys.json"
            for payload in (b'{"private-api-key": "do-not-show",', b'\xffdo-not-show', b'[]'):
                config.write_bytes(payload)
                before = config.read_bytes()
                result = doctor.check_installation(root)
                self.assertEqual(config.read_bytes(), before)
                self.assertNotIn("do-not-show", json.dumps(result))
                self.assertTrue(any(c["name"] == "configuration" and c["status"] == "error" for c in result))
                self.assertEqual(sorted(p.name for p in config.parent.iterdir()), ["api_keys.json"])

    def test_pipeline_missing_model_and_secret_values_are_not_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("", encoding="utf-8")
            (root / "config").mkdir()
            config = root / "config" / "api_keys.json"
            data = {"gemini_api_key": "do-not-show", "providers": {"mode": " Pipeline "}}
            config.write_text(json.dumps(data), encoding="utf-8")
            result = doctor.check_installation(root)
            self.assertNotIn("do-not-show", json.dumps(result))
            self.assertTrue(any(c["name"] == "configuration" and c["status"] == "error" for c in result))
            data["providers"]["pipeline"] = {"llm": "openai_compat"}
            config.write_text(json.dumps(data), encoding="utf-8")
            result = doctor.check_installation(root)
            self.assertTrue(any(c["name"] == "configuration" and c["status"] == "ok" for c in result))

    def test_symlink_config_is_not_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "requirements.txt").write_text("", encoding="utf-8")
            (root / "config").mkdir()
            secret = root / "private.json"
            secret.write_text('{"secret": "do-not-show"}', encoding="utf-8")
            (root / "config" / "api_keys.json").symlink_to(secret)
            result = doctor.check_installation(root)
            self.assertNotIn("do-not-show", json.dumps(result))
            self.assertTrue(any(c["name"] == "configuration" and c["status"] == "error" for c in result))

