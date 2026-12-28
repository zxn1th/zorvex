"""Regression checks for the privacy and data-loss fixes."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from actions import file_controller, modeling, send_message


class FileWriteSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.safe_roots = patch.object(file_controller, "_SAFE_ROOTS", [self.root])
        self.safe_roots.start()

    def tearDown(self):
        self.safe_roots.stop()
        self.temp.cleanup()

    def test_large_file_is_not_truncated(self):
        target = self.root / "large.txt"
        original = b"x" * (file_controller._UNDO_CONTENT_LIMIT + 1)
        target.write_bytes(original)

        result = file_controller.write_file(str(self.root), target.name, "replacement")

        self.assertIn("Refusing to overwrite", result)
        self.assertEqual(target.read_bytes(), original)

    def test_binary_file_is_not_overwritten(self):
        target = self.root / "data.bin"
        original = b"\xff\x00\x80user data"
        target.write_bytes(original)

        result = file_controller.write_file(str(self.root), target.name, "replacement")

        self.assertIn("cannot be safely preserved", result)
        self.assertEqual(target.read_bytes(), original)

    def test_atomic_replace_failure_keeps_original(self):
        target = self.root / "notes.txt"
        target.write_text("original", encoding="utf-8")
        with patch.object(file_controller.os, "replace", side_effect=OSError("disk error")), \
             patch.object(file_controller, "push_undo"):
            result = file_controller.write_file(str(self.root), target.name, "new")

        self.assertIn("Could not write", result)
        self.assertEqual(target.read_text(encoding="utf-8"), "original")

    def test_symlink_write_is_refused(self):
        target = self.root / "link.txt"
        real = self.root / "real.txt"
        real.write_text("keep", encoding="utf-8")
        try:
            target.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are unavailable")

        result = file_controller.write_file(str(self.root), target.name, "replace")

        self.assertIn("symbolic link", result)
        self.assertEqual(real.read_text(encoding="utf-8"), "keep")


class ProviderPrivacyTests(unittest.TestCase):
    def test_bad_provider_mode_does_not_default_to_gemini(self):
        from memory import config_manager

        with patch.object(config_manager, "load_api_keys",
                          return_value={"providers": {"mode": "pipline"}}):
            with self.assertRaises(config_manager.ConfigCorruptError):
                config_manager.get_provider_mode()

    def test_pipeline_start_failure_is_marked_unavailable(self):
        from main import ZorvexLive

        app = ZorvexLive.__new__(ZorvexLive)
        app.ui = Mock()
        app._engine_mode = lambda: "pipeline"
        with patch("memory.config_manager.get_pipeline", return_value={"llm": "local_llm"}), \
             patch("memory.config_manager.get_provider_config", return_value={}), \
             patch("providers.registry.missing_fields", return_value=[]), \
             patch("providers.registry.build", side_effect=RuntimeError("not installed")):
            caps = app._resolve_engine_caps()

        self.assertTrue(caps["_pipeline_unavailable"])
        app.ui.write_log.assert_called_once()
        self.assertIn("No data was sent to Gemini", app.ui.write_log.call_args.args[0])


class OutboundMessageApprovalTests(unittest.TestCase):
    def test_send_waits_for_interface_confirmation(self):
        with patch.object(send_message, "installed", return_value=True), \
             patch("core.confirm.pending_title", return_value=""), \
             patch("core.confirm.request", return_value="pending") as request, \
             patch.object(send_message.threading, "Thread") as thread:
            result = send_message.send_message({
                "receiver": "Alex", "platform": "WhatsApp",
                "message_text": "I will arrive at 5.",
            }, authority=Mock())

        self.assertEqual(result, "pending")
        request.assert_called_once()
        self.assertIn("Alex", request.call_args.kwargs["detail"])
        self.assertIn("I will arrive at 5.", request.call_args.kwargs["detail"])
        thread.assert_not_called()


class ModelingInputTests(unittest.TestCase):
    def test_model_json_is_converted_to_safe_scad(self):
        spec = modeling._model_spec(
            '{"units":"mm","objects":[{"type":"cube",'
            '"dimensions":[10,20,30],"location":[1,2,3]}]}')

        source = modeling._scad_source(spec)

        self.assertIn("cube([10, 20, 30], center=true)", source)
        self.assertNotIn("import ", source)

    def test_executable_python_is_rejected(self):
        with self.assertRaises(ValueError):
            modeling._model_spec('import os; os.remove("important")')


if __name__ == "__main__":
    unittest.main()
