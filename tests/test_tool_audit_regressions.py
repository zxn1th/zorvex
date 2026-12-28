"""Offline regression checks for the independent assistant audit."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch


class IntegrationAuditTests(unittest.TestCase):
    def test_rea_node_probe_reads_normalized_command_results(self):
        from actions import repo_integrations as integrations
        with patch.object(integrations.shutil, "which", return_value="/usr/local/bin/node"):
            for result, expected in (
                ({"status": "succeeded", "stdout": "v24.22.1\n"}, (24, 22, 1)),
                ({"status": "succeeded", "stdout": "26.12.1"}, (26, 12, 1)),
                ({"status": "failed", "reason": "sandbox unavailable"}, None),
                ({"status": "succeeded", "stdout": "garbled"}, None),
            ):
                with self.subTest(result=result), patch.object(integrations, "_run", return_value=result):
                    self.assertEqual(integrations._node_version(), expected)

    def test_shortcut_model_flag_never_executes_without_owner_review(self):
        from actions import app_automation as automation
        for action in ("shortcut_run", "schedule_shortcut"):
            authority = Mock()
            params = {"action": action, "shortcut": "My routine", "confirm": True,
                      "cadence": "daily", "time": "09:00"}
            with self.subTest(action=action), \
                 patch.object(automation, "_run", return_value={"status": "succeeded"}) as runner, \
                 patch.object(automation, "_schedule", return_value="scheduled") as scheduler, \
                 patch("core.confirm.request", return_value="pending") as review:
                self.assertEqual(automation.app_automation(params, authority=authority), "pending")
                runner.assert_not_called()
                scheduler.assert_not_called()
                params["shortcut"] = "different routine"
                params["time"] = "13:00"
                review.call_args.kwargs["run"]()
                if action == "shortcut_run":
                    self.assertEqual(runner.call_args.args[0], [automation._SHORTCUTS, "run", "My routine"])
                else:
                    self.assertEqual(scheduler.call_args.args[0]["shortcut"], "My routine")
                    self.assertEqual(scheduler.call_args.args[0]["time"], "09:00")

    def test_shortcut_review_rechecks_revocation_and_cancellation(self):
        from actions import app_automation as automation
        from core.sandbox import CancellationToken, ExecutionCancelled
        for reason in ("revocation", "cancellation"):
            authority = Mock()
            cancellation = CancellationToken()
            with self.subTest(reason=reason), patch.object(automation, "_run") as runner, \
                 patch("core.confirm.request", return_value="pending") as review:
                automation.app_automation({"action": "shortcut_run", "shortcut": "Routine", "confirm": True},
                                          authority=authority, cancellation=cancellation)
                if reason == "revocation":
                    authority.check.side_effect = PermissionError("revoked")
                    error = PermissionError
                else:
                    cancellation.cancel("owner cancelled")
                    error = ExecutionCancelled
                with self.assertRaises(error):
                    review.call_args.kwargs["run"]()
                runner.assert_not_called()


class DashboardInputAuditTests(unittest.TestCase):
    def test_invalid_command_inputs_do_not_crash_or_enqueue(self):
        from core.owner_auth import OwnerAuth
        from dashboard.server import DashboardServer
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as temporary:
            auth = OwnerAuth(Path(temporary) / "owner.db")
            auth.enroll("dashboard audit test password")
            token = auth.login("dashboard audit test password")
            server = DashboardServer(auth)
            headers = {"Authorization": "Bearer " + token}
            with TestClient(server.app, base_url="https://testserver") as client:
                for payload in ([], None, {"text": []}, {"text": 42}, {"text": ""},
                                {"text": "x" * 16001}, {"text": "hello\x00"}, {"enc": []}):
                    with self.subTest(payload=type(payload).__name__):
                        response = client.post("/api/command", headers=headers, content=json.dumps(payload))
                        self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(client.post("/api/command", headers=headers, content="{").status_code, 422)
                self.assertEqual(client.post("/api/command", headers=headers,
                                             content=json.dumps({"text": "x" * 64000})).status_code, 413)
                self.assertTrue(server._command_queue.empty())
                for path in ("/api/auth/ticket", "/api/owner-login", "/api/execution/tasks",
                             "/api/intelligence/plan", "/api/profiles"):
                    with self.subTest(path=path):
                        self.assertEqual(client.post(path, headers=headers, json=[]).status_code, 422)
                profile = server.profiles.create(token, "Audit profile")
                delegated = server.profiles.delegate(token, profile, True)
                delegated_headers = {"Authorization": "Bearer " + delegated}
                resource_path = "/api/profile/resources/conversation"
                self.assertEqual(client.post(resource_path, headers=delegated_headers,
                                             json={"payload": None}).status_code, 400)
                for path in ("/api/profile/jobs", "/api/profile/integrations/gemini",
                             "/api/profile/integrations/gemini/generate", "/api/profile/intelligence/plan",
                             "/api/profile/intelligence/outcomes", "/api/profile/intelligence/verify-artifact",
                             "/api/profile/resources/memory"):
                    with self.subTest(path=path):
                        self.assertEqual(client.post(path, headers=delegated_headers, json=[]).status_code, 422)
                resource = client.post("/api/profile/resources/conversation", headers=delegated_headers,
                                       json={"payload": {"text": "x" * 70000}})
                self.assertEqual(resource.status_code, 200, resource.text)
                identifier = resource.json()["id"]
                self.assertEqual(client.put(resource_path + "/" + identifier, headers=delegated_headers,
                                            json={"revision": 1}).status_code, 400)
                deleted = client.request("DELETE", "/api/profile/resources/conversation/" + identifier,
                                         headers=delegated_headers, json={"revision": 1})
                self.assertEqual(deleted.status_code, 200, deleted.text)
                wake = Mock()
                server.set_wake_callback(wake)
                for _ in range(server._command_queue.maxsize):
                    server._command_queue.put_nowait({"text": "pending", "token": token})
                self.assertEqual(client.post("/api/command", headers=headers,
                                             json={"text": "one more"}).status_code, 429)
                wake.assert_not_called()
                server._command_queue.get_nowait()
                self.assertEqual(client.post("/api/command", headers=headers,
                                             json={"text": "  status  "}).status_code, 200)
                wake.assert_called_once()

    def test_websocket_survives_bad_command_then_accepts_valid_input(self):
        from core.owner_auth import OwnerAuth
        from dashboard.server import DashboardServer
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as temporary:
            auth = OwnerAuth(Path(temporary) / "owner.db")
            auth.enroll("websocket audit test password")
            token = auth.login("websocket audit test password")
            server = DashboardServer(auth)
            headers = {"Authorization": "Bearer " + token}
            with TestClient(server.app, base_url="https://testserver") as client:
                ticket = client.post("/api/auth/ticket", headers=headers,
                                     json={"purpose": "ws", "resource_id": "/ws"}).json()["ticket"]
                with client.websocket_connect("wss://testserver/ws?ticket=" + ticket) as socket:
                    socket.send_bytes(b"{}")
                    self.assertEqual(socket.receive_json()["type"], "error")
                    socket.send_text("{")
                    self.assertEqual(socket.receive_json()["type"], "error")
                    for value in ([], {"type": "command", "text": []}, {"type": "command", "enc": []}):
                        socket.send_json(value)
                        self.assertEqual(socket.receive_json()["type"], "error")
                    socket.send_json({"type": "command", "text": "hello"})
                    self.assertEqual(socket.receive_json()["type"], "command_queued")
                self.assertEqual(server._command_queue.get_nowait(), {"text": "hello", "token": token})


class TopicMonitorAuditTests(unittest.TestCase):
    def test_concurrent_subscriptions_preserve_facts_and_unicode_topics(self):
        from actions import background_monitor as monitor
        from memory import memory_manager as memory
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(memory, "MEMORY_PATH", Path(temporary) / "memory.json"):
            def add(index):
                if index % 2:
                    memory.remember(str(index), "verified fact")
                else:
                    monitor.add_monitor("topic " + str(index))
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(add, range(30)))
            monitor.add_monitor("मौसम")
            monitor.add_monitor("खेल")
            state = memory.load_memory()
            self.assertEqual(len(state["notes"]), 15)
            self.assertEqual(len(state["monitors"]), 17)
            self.assertIn("specify", monitor.remove_monitor(""))
            self.assertIn("Several", monitor.remove_monitor("topic"))
            self.assertEqual(len(monitor.list_monitors()), 17)
            self.assertEqual(memory.MEMORY_PATH.stat().st_mode & 0o777, 0o600)

    def test_corrupt_memory_is_not_overwritten_by_subscription_changes(self):
        from actions import background_monitor as monitor
        from memory import memory_manager as memory
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(memory, "MEMORY_PATH", Path(temporary) / "memory.json"):
            damaged = b'{"notes":'
            memory.MEMORY_PATH.write_bytes(damaged)
            with self.assertRaises(memory.MemoryStorageError):
                monitor.add_monitor("weather")
            self.assertEqual(memory.MEMORY_PATH.read_bytes(), damaged)

    def test_in_flight_checks_do_not_restore_removed_topics_or_consume_failed_day(self):
        from actions import background_monitor as monitor
        from memory import memory_manager as memory
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(memory, "MEMORY_PATH", Path(temporary) / "memory.json"):
            monitor.add_monitor("weather")
            with patch("actions.web_search._ddg_news", return_value=[]):
                self.assertEqual(monitor.check_all(), [])
            self.assertEqual(next(iter(monitor._load().values()))["last_check"], "")
            def removed_during_lookup(*args, **kwargs):
                monitor.remove_monitor("weather")
                memory.remember("new", "Do not lose this fact")
                return [{"title": "An observed headline"}]
            with patch("actions.web_search._ddg_news", side_effect=removed_during_lookup):
                self.assertEqual(monitor.check_all(), [])
            self.assertEqual(monitor.list_monitors(), [])
            self.assertIn("new", memory.load_memory()["notes"])


if __name__ == "__main__":
    unittest.main()
