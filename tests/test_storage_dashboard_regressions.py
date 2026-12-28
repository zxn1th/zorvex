"""Regression coverage for memory, credential and dashboard storage failures."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from memory import config_manager, memory_manager
from dashboard import server as dashboard


class StorageRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.memory_path = self.root / "memory" / "long_term.json"
        self.memory_patch = patch.object(memory_manager, "MEMORY_PATH", self.memory_path)
        self.memory_patch.start()

    def tearDown(self):
        self.memory_patch.stop()
        self.temp.cleanup()

    def test_corrupt_memory_is_preserved_by_every_writer(self):
        self.memory_path.parent.mkdir()
        for raw in (b'{"notes":', b'[]', b'{"identity": "invalid"}', b'\xff'):
            with self.subTest(raw=raw):
                self.memory_path.write_bytes(raw)
                self.assertEqual(memory_manager.load_memory(), memory_manager._empty_memory())
                for writer in (
                    lambda: memory_manager.save_memory(memory_manager._empty_memory()),
                    lambda: memory_manager.remember("new", "fact"),
                    lambda: memory_manager.forget("old"),
                    lambda: memory_manager.save_session_summary("summary"),
                ):
                    with self.assertRaises(memory_manager.MemoryStorageError):
                        writer()
                    self.assertEqual(self.memory_path.read_bytes(), raw)

    def test_session_writer_rejects_symlink_storage(self):
        outside = self.root / "outside.json"
        outside.write_text('{}')
        self.memory_path.parent.mkdir()
        self.memory_path.symlink_to(outside)
        with self.assertRaises(memory_manager.MemoryStorageError):
            memory_manager.save_session_summary("summary")
        self.assertEqual(outside.read_text(), '{}')
        self.assertTrue(self.memory_path.is_symlink())

    def test_session_and_fact_updates_share_one_transaction_lock(self):
        def update(index):
            if index % 2:
                memory_manager.save_session_summary(f"session {index}")
            else:
                memory_manager.remember(str(index), f"fact {index}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(update, range(40)))
        memory = memory_manager.load_memory()
        self.assertEqual(len(memory["notes"]), 20)
        self.assertEqual(len(memory["sessions"]), memory_manager._SESSION_MAX)
        self.assertEqual(self.memory_path.stat().st_mode & 0o777, 0o600)

    def test_legacy_voice_preset_moves_to_settings_when_available(self):
        config_dir = self.root / "config"
        config_dir.mkdir()
        config_file = config_dir / "api_keys.json"
        account = "/voice_preset_key"
        config_file.write_text(json.dumps({"_zorvex_keychain_refs": [account]}))
        with patch.object(config_manager, "CONFIG_DIR", config_dir), \
             patch.object(config_manager, "CONFIG_FILE", config_file), \
             patch.object(config_manager.credential_store, "get_secret", side_effect=[None, "horizon"]), \
             patch.object(config_manager.credential_store, "delete_secret") as deleted:
            config_manager.save_wake_word_enabled(False)
            self.assertEqual(json.loads(config_file.read_text())["_zorvex_keychain_refs"], [account])
            deleted.assert_not_called()
            config_manager.save_wake_word_enabled(True)
            stored = json.loads(config_file.read_text())
            self.assertEqual(stored["voice_preset_key"], "horizon")
            self.assertNotIn("_zorvex_keychain_refs", stored)
            deleted.assert_called_once_with(account)

    def test_unavailable_keychain_references_survive_settings_save(self):
        config_dir = self.root / "config"
        config_dir.mkdir()
        config_file = config_dir / "api_keys.json"
        account = "/gemini_api_key"
        config_file.write_text(json.dumps({"_zorvex_keychain_refs": [account]}))
        for unavailable in (None, config_manager.credential_store.CredentialStoreError("locked")):
            with self.subTest(unavailable=unavailable), \
                 patch.object(config_manager, "CONFIG_DIR", config_dir), \
                 patch.object(config_manager, "CONFIG_FILE", config_file), \
                 patch.object(config_manager.credential_store, "get_secret",
                              side_effect=unavailable if isinstance(unavailable, Exception) else None,
                              return_value=None), \
                 patch.object(config_manager.credential_store, "delete_secret") as deleted:
                config_manager.save_voice("Puck")
                self.assertEqual(json.loads(config_file.read_text())["_zorvex_keychain_refs"], [account])
                deleted.assert_not_called()
        with patch.object(config_manager, "CONFIG_DIR", config_dir), \
             patch.object(config_manager, "CONFIG_FILE", config_file), \
             patch.object(config_manager.credential_store, "get_secret", return_value=None), \
             patch.object(config_manager.credential_store, "delete_secret") as deleted:
            config_manager.save_api_keys("")
            self.assertNotIn("_zorvex_keychain_refs", json.loads(config_file.read_text()))
            deleted.assert_called_once_with(account)


class DashboardRegressionTests(unittest.TestCase):
    def test_expired_certificate_is_replaced_and_explicit_bind_ip_is_covered(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(dashboard, "BASE_DIR", Path(temporary)), \
             patch.object(dashboard, "_local_ip", return_value="127.0.0.1"), \
             patch.object(dashboard.socket, "getaddrinfo", return_value=[]), \
             patch.dict(os.environ, {"ZORVEX_DEPLOYMENT": "production", "ZORVEX_BIND_HOST": "192.0.2.5"}):
            self.assertTrue(dashboard._ensure_certs())
            certificate_path = Path(temporary) / "config/certs/zorvex.crt"
            key_path = certificate_path.with_suffix(".key")
            certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
            import ipaddress
            self.assertIn(ipaddress.ip_address("192.0.2.5"), certificate.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress))
            private_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            now = datetime.datetime.now(datetime.timezone.utc)
            expired = (x509.CertificateBuilder().subject_name(certificate.subject).issuer_name(certificate.issuer)
                       .public_key(private_key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - datetime.timedelta(days=3))
                       .not_valid_after(now - datetime.timedelta(days=1))
                       .add_extension(certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value,
                                      critical=False).sign(private_key, hashes.SHA256()))
            certificate_path.write_bytes(expired.public_bytes(serialization.Encoding.PEM))
            self.assertTrue(dashboard._ensure_certs())
            renewed = x509.load_pem_x509_certificate(certificate_path.read_bytes())
            self.assertNotEqual(renewed.serial_number, expired.serial_number)
            self.assertGreater(renewed.not_valid_after_utc, now)

    def test_ipv6_loopback_uses_ipv6_probe(self):
        dashboard._load_web_dependencies()
        server = dashboard.DashboardServer.__new__(dashboard.DashboardServer)
        server.app, server._ip, server._bind_error = object(), "127.0.0.1", ""
        probe = Mock()
        runner = Mock()
        async def serve():
            pass
        runner.serve = serve
        address = (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", dashboard.PORT, 0, 0))
        loop = asyncio.new_event_loop()
        try:
            with patch.dict(os.environ, {"ZORVEX_DEPLOYMENT": "development", "ZORVEX_BIND_HOST": "::1"}), \
                 patch.object(dashboard.socket, "getaddrinfo", return_value=[address]), \
                 patch.object(dashboard.socket, "socket", return_value=probe) as factory, \
                 patch.object(dashboard.uvicorn, "Config"), \
                 patch.object(dashboard.uvicorn, "Server", return_value=runner):
                loop.run_until_complete(server.serve())
                factory.assert_called_once_with(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP)
                probe.bind.assert_called_once_with(("::1", dashboard.PORT, 0, 0))
                self.assertEqual(server.get_url(), f"http://[::1]:{dashboard.PORT}")
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()
