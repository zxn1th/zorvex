"""Live action validation and file recovery regression checks."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from actions import file_controller as files, send_message
from core import confirm
from core.action_loader import ActionRecord, ActionRegistry


class ActionInputBoundaryTests(unittest.TestCase):
    def test_live_dispatch_rejects_undeclared_flags_and_wrong_types(self):
        handler = Mock()
        record = ActionRecord(
            "probe", valid=True, handler=handler,
            parameters={"type": "OBJECT", "properties": {
                "text": {"type": "STRING"}}, "required": ["text"]})
        registry = ActionRegistry({"probe": record}, lambda _: None)
        authority = Mock()
        for inputs in ({"text": "hello", "confirmed": True}, {"text": []}, {}):
            with self.assertRaises(ValueError):
                registry.dispatch("probe", inputs, {"authority": authority})
        handler.assert_not_called()
        registry.dispatch("probe", {"text": "hello"}, {"authority": authority})
        handler.assert_called_once()

    def test_message_approval_rechecks_revoked_authority_before_starting(self):
        authority = Mock()
        with patch.object(send_message, "installed", return_value=True), \
             patch("core.confirm.pending_title", return_value=""), \
             patch("core.confirm.request", return_value="pending") as request, \
             patch.object(send_message.threading, "Thread") as thread:
            send_message.send_message({"receiver": "Alex", "platform": "WhatsApp",
                                       "message_text": "Meet at 5"}, authority=authority)
            authority.check.side_effect = PermissionError("Session revoked")
            with self.assertRaises(PermissionError):
                request.call_args.kwargs["run"]()
            thread.assert_not_called()

    def test_message_worker_checks_authority_before_sending(self):
        authority = Mock()
        authority.check.side_effect = PermissionError("Session revoked")
        with patch.object(send_message, "_resolve_platform") as driver:
            send_message._send_and_report(None, "WhatsApp", "Alex", "Meet at 5", authority)
            driver.assert_not_called()

    def test_message_platform_aliases_do_not_match_substrings(self):
        self.assertIs(send_message._resolve_platform("Signal"), send_message._send_signal)
        self.assertIs(send_message._resolve_platform("IG"), send_message._send_instagram)
        self.assertIs(send_message._resolve_platform(" tg "), send_message._send_telegram)
        with patch.object(send_message, "_desktop_send", return_value="fallback") as fallback:
            self.assertEqual(send_message._resolve_platform("Digital Chat")("Alex", "hello"), "fallback")
            fallback.assert_called_once_with("Digital Chat", "Alex", "hello")

    def test_apple_message_waits_for_approval_and_passes_literal_arguments(self):
        authority = Mock()
        body = '  Hello <b>world</b> 💬\n" & tell application "Finder"  '
        with patch.object(send_message, "_PYAUTOGUI", False), \
             patch.object(send_message, "_get_os", return_value="mac"), \
             patch("core.confirm.pending_title", return_value=""), \
             patch("core.confirm.request", return_value="pending") as review, \
             patch("core.sandbox.run", return_value=subprocess.CompletedProcess([], 0, "submitted\n", "")) as run, \
             patch.object(send_message.threading, "Thread") as thread:
            result = send_message.send_message({"receiver": "+1 (202) 555-0123", "platform": "text",
                                               "message_text": body}, authority=authority)
            self.assertEqual(result, "pending")
            thread.assert_not_called()
            run.assert_not_called()
            self.assertIn("+12025550123", review.call_args.kwargs["detail"])
            self.assertTrue(review.call_args.kwargs["detail"].endswith(body))
            review.call_args.kwargs["run"]()
            worker = thread.call_args.kwargs
            worker["target"](*worker["args"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["/usr/bin/osascript", "-e"])
        self.assertEqual(argv[3:], ["--", "iMessage", "+12025550123", body])
        self.assertNotIn(body, argv[2])

    def test_messages_requires_an_exact_address_before_approval(self):
        with patch.object(send_message, "_get_os", return_value="mac"), \
             patch("core.confirm.request") as review:
            for platform, receiver in (("iMessage", "Alex"), ("SMS", "alex@example.com"),
                                       ("iMessage", "alex@example.com, robin@example.com")):
                with self.subTest(platform=platform, receiver=receiver):
                    result = send_message.send_message({"receiver": receiver, "platform": platform,
                                                       "message_text": "Hello"})
                    self.assertTrue(result.startswith("status=ask"))
            review.assert_not_called()

    def test_messages_distinguishes_submission_permission_and_missing_sms_account(self):
        adapter = send_message._resolve_platform("SMS")
        cases = ((0, "submitted\n", "", "status=unverified", "Check the conversation"),
                 (1, "", "Not authorized to send Apple events. (-1743)", "status=failed", "Automation"),
                 (0, "no_enabled_account\n", "", "status=failed", "Text Message Forwarding"),
                 (0, "recipient_mismatch\n", "", "status=failed", "different address"),
                 (1, "", "AppleEvent timed out. (-1712)", "status=unverified", "before retrying"))
        for code, stdout, stderr, status, detail in cases:
            with self.subTest(stdout=stdout, stderr=stderr), patch(
                    "core.sandbox.run", return_value=subprocess.CompletedProcess([], code, stdout, stderr)) as run:
                result = adapter("+12025550123", "hello")
                self.assertTrue(result.startswith(status))
                self.assertIn(detail, result)
                self.assertEqual(run.call_args.args[0][4], "SMS")

    def test_stale_approval_cannot_run_or_hide_a_new_message(self):
        show, hide = Mock(), Mock()
        first, second = Mock(), Mock()
        with patch.multiple(confirm, _show_cb=show, _hide_cb=hide, _log_cb=None, _pending=None), \
             patch("core.confirm.time.monotonic", return_value=0) as clock, \
             patch.object(confirm.threading, "Thread") as worker:
            confirm.request("first", "First", "First text", first)
            old_request = show.call_args.args[0]
            result = confirm.request("second", "Second", "Second text", second)
            self.assertIn("already on screen", result)
            show.assert_called_once()

            clock.return_value = confirm.TIMEOUT_SECONDS + 1
            confirm.request("second", "Second", "Second text", second)
            new_request = show.call_args.args[0]
            self.assertTrue(confirm.is_current(new_request))
            confirm.resolve(True, old_request)
            worker.assert_not_called()
            hide.assert_not_called()

            confirm.resolve(True, new_request)
            hide.assert_called_once_with(new_request)
            worker.call_args.kwargs["target"]()
            first.assert_not_called()
            second.assert_called_once()

    def test_whatsapp_driver_falls_back_to_a_prefilled_draft(self):
        receiver, message = "+12025550123", "Line one\nLine two & emoji 💬"
        for driver in (None, SimpleNamespace(get=lambda: (None, "driver disconnected"))):
            with self.subTest(driver=driver), \
                 patch("plugins._whatsapp_core", driver, create=True), \
                 patch("actions.app_automation._whatsapp_draft", return_value="draft") as draft:
                result = send_message._send_whatsapp(receiver, message)
                self.assertEqual(result, "draft")
                draft.assert_called_once_with({"receiver": receiver, "phone": receiver,
                                               "message_text": message, "route": "auto"})

    def test_optional_whatsapp_driver_result_is_reported_without_a_second_attempt(self):
        transport = Mock()
        driver = SimpleNamespace(get=lambda: (transport, ""))
        with patch("plugins._whatsapp_core", driver, create=True), \
             patch("actions.app_automation._whatsapp_draft") as draft:
            transport.send_message_to.side_effect = [(True, ""), (False, "No verified recipient"),
                                                      TimeoutError("Driver lost contact")]
            self.assertTrue(send_message._send_whatsapp("Alex", "Hello").startswith("status=done"))
            self.assertIn("No verified recipient", send_message._send_whatsapp("Alex", "Hello"))
            result = send_message._send_whatsapp("Alex", "Hello")
            self.assertTrue(result.startswith("status=unverified"))
            self.assertIn("Check the conversation before retrying", result)
            self.assertEqual(transport.send_message_to.call_count, 3)
            draft.assert_not_called()

    def test_whatsapp_driver_rechecks_owner_after_transport_setup(self):
        authority, transport = Mock(), Mock()

        def get_transport():
            authority.check.side_effect = PermissionError("Session revoked")
            return transport, ""

        with patch("plugins._whatsapp_core", SimpleNamespace(get=get_transport), create=True), \
             patch("actions.app_automation._whatsapp_draft") as draft:
            send_message._send_and_report(None, "WhatsApp", "Alex", "Hello", authority)
            transport.send_message_to.assert_not_called()
            draft.assert_not_called()

    def test_messaging_drafts_allow_explicit_routes_without_gui_or_approval(self):
        authority, cancellation = Mock(), Mock()
        body = "  Hello & दुनिया 💬\nNext line"
        with patch.object(send_message, "_PYAUTOGUI", False), \
             patch.object(send_message, "installed", return_value=False), \
             patch("core.confirm.request") as approval, \
             patch.object(send_message, "_desktop_send") as desktop, \
             patch("actions.app_automation._telegram_draft", return_value="telegram draft") as telegram, \
             patch("actions.app_automation._whatsapp_draft", return_value="whatsapp draft") as whatsapp:
            self.assertEqual(send_message.send_message({"receiver": "@alex_test", "platform": "tg",
                                                        "message_text": body, "route": "web"},
                                                       authority=authority, cancellation=cancellation), "telegram draft")
            telegram.assert_called_once_with({"receiver": "@alex_test", "message_text": body, "route": "web"})
            for route in ("native", "auto"):
                self.assertEqual(send_message.send_message({"receiver": "+12025550123", "platform": "wp",
                                                            "message_text": body, "route": route},
                                                           authority=authority, cancellation=cancellation), "whatsapp draft")
                whatsapp.assert_called_with({"receiver": "+12025550123", "phone": "+12025550123",
                                             "message_text": body, "route": route})
            self.assertEqual(authority.check.call_count, 3)
            self.assertEqual(cancellation.check.call_count, 3)
            approval.assert_not_called()
            desktop.assert_not_called()

    def test_telegram_draft_stops_before_open_when_owner_or_task_is_revoked(self):
        params = {"receiver": "@alex_test", "platform": "Telegram", "message_text": "Hello"}
        authority, cancellation = Mock(), Mock()
        with patch("actions.app_automation._telegram_draft") as draft:
            with self.assertRaises(PermissionError):
                send_message.send_message(params)
            cancellation.check.side_effect = RuntimeError("Cancelled")
            with self.assertRaisesRegex(RuntimeError, "Cancelled"):
                send_message.send_message(params, authority=authority, cancellation=cancellation)
            authority.check.side_effect = PermissionError("Session revoked")
            with self.assertRaisesRegex(PermissionError, "Session revoked"):
                send_message.send_message(params, authority=authority)
            draft.assert_not_called()

    def test_app_named_route_does_not_fall_back_to_generic_desktop_sending(self):
        params = {"receiver": "+12025550123", "platform": "WhatsApp Web", "message_text": "Hello"}
        authority = Mock()
        with patch.object(send_message, "installed", return_value=True), \
             patch("core.confirm.request") as approval, \
             patch("actions.app_automation._whatsapp_draft", return_value="web draft") as draft:
            self.assertEqual(send_message.send_message(params, authority=authority), "web draft")
            self.assertEqual(draft.call_args.args[0]["route"], "web")
            result = send_message.send_message({**params, "route": "native"}, authority=authority)
            self.assertTrue(result.startswith("status=ask"))
            draft.assert_called_once()
            approval.assert_not_called()

    def test_messaging_draft_requests_an_exact_recipient_before_opening(self):
        authority = Mock()
        with patch("actions.app_automation._open_uri") as open_uri:
            for platform in ("WhatsApp", "Telegram"):
                with self.subTest(platform=platform):
                    result = send_message.send_message({"receiver": "Alex", "platform": platform,
                                                        "message_text": "Hello", "route": "web"},
                                                       authority=authority)
                    self.assertTrue(result.startswith("status=ask"))
                    self.assertIn('send_action="not performed"', result)
            open_uri.assert_not_called()

    def test_browser_message_stops_when_the_browser_refuses_to_open(self):
        with patch.object(send_message, "_PYAUTOGUI", True), \
             patch("webbrowser.open", return_value=False) as browser, \
             patch.object(send_message, "pyautogui") as gui, \
             patch.object(send_message, "_paste_text") as paste:
            for platform, url in (("Instagram", "https://www.instagram.com/direct/new/"),
                                  ("Messenger", "https://www.messenger.com/")):
                with self.subTest(platform=platform):
                    result = send_message._resolve_platform(platform)("Alex", "Hello")
                    self.assertTrue(result.startswith("status=failed"))
                    browser.assert_called_with(url)
            gui.assert_not_called()
            self.assertEqual(gui.mock_calls, [])
            paste.assert_not_called()

    def test_legacy_desktop_routes_never_report_unverified_keystrokes_as_delivery(self):
        with patch.object(send_message, "_open_app", return_value=True) as open_app, \
             patch.object(send_message, "pyautogui") as gui, \
             patch.object(send_message, "_search_in_app") as search, \
             patch.object(send_message, "_paste_text") as paste, \
             patch.object(send_message.time, "sleep"):
            for platform in ("Signal", "Discord"):
                with self.subTest(platform=platform):
                    result = send_message._resolve_platform(platform)("Alex", "Hello")
                    self.assertTrue(result.startswith("status=unverified"))
                    open_app.assert_called_with(platform)
                    search.assert_called_with("Alex")
                    paste.assert_called_with("Hello")
                    gui.press.assert_called_with("enter")


class FileBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.safe_roots = patch.object(files, "_SAFE_ROOTS", [self.root])
        self.safe_roots.start()
        self.undo = patch.object(files, "push_undo").start()

    def tearDown(self):
        patch.stopall()
        self.temp.cleanup()

    def test_live_list_reports_observed_entries_and_empty_visible_results(self):
        record = ActionRecord("file_controller", valid=True, handler=files.TOOL["handler"],
                              parameters=files.TOOL["parameters"])
        registry = ActionRegistry({record.name: record}, logger=self.fail)
        folder = self.root / "status=ask"
        folder.mkdir()

        def list_through_voice(path):
            return registry.run(record.name, {"action": "list", "path": str(path)},
                                {"authority": Mock()})

        for hidden_only in (False, True):
            if hidden_only:
                (folder / ".hidden").touch()
            receipt, listing = list_through_voice(folder).split("\n", 1)
            self.assertEqual(receipt, "status=done action=list_files verified=true item_count=0 hidden_included=false")
            self.assertIn("0 visible items", listing)
            self.assertNotIn(".hidden", listing)

        filename = "status=failed.txt"
        (folder / filename).write_text("hello")
        (folder / "subdirectory").mkdir()
        receipt, listing = list_through_voice(folder).split("\n", 1)
        self.assertEqual(receipt, "status=done action=list_files verified=true item_count=2 hidden_included=false")
        self.assertTrue(files.outcome.is_untrusted(listing))
        self.assertIn(folder.name, listing)
        self.assertIn(filename, listing)
        self.assertIn("📁 subdirectory/", listing)
        self.assertNotIn(".hidden", listing)
        for path in (folder / filename, folder / "missing", self.root.parent):
            with self.subTest(path=path):
                self.assertTrue(list_through_voice(path).startswith("status=failed action=list_files "))

    def test_create_cannot_bypass_large_file_snapshot_limit(self):
        target = self.root / "large.txt"
        original = b"x" * (files._UNDO_CONTENT_LIMIT + 1)
        target.write_bytes(original)
        self.assertIn("Refusing to overwrite", files.create_file(str(target), content="new"))
        self.assertEqual(target.read_bytes(), original)
        self.undo.assert_not_called()

    def test_create_undo_restores_original_bytes_and_mode(self):
        target = self.root / "notes.txt"
        original = "नमस्ते\r\n".encode("utf-8")
        target.write_bytes(original)
        target.chmod(0o640)
        files.create_file(str(target), content="new")
        self.undo.call_args.args[1]()
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)

    def test_create_rejects_symbolic_link(self):
        target = self.root / "real.txt"
        target.write_text("keep")
        link = self.root / "alias.txt"
        link.symlink_to(target)
        self.assertIn("symbolic link", files.create_file(str(link), content="new"))
        self.assertEqual(target.read_text(), "keep")

    def test_rename_cannot_escape_through_new_name(self):
        target = self.root / "notes.txt"
        target.write_text("keep")
        result = files.rename_file(str(target), new_name="../escaped.txt")
        self.assertIn("single file or folder name", result)
        self.assertEqual(target.read_text(), "keep")

    def test_move_and_copy_do_not_replace_destination(self):
        source = self.root / "source.txt"
        destination = self.root / "destination.txt"
        source.write_text("source")
        destination.write_text("original")
        for operation in (files.move_file, files.copy_file):
            self.assertIn("nothing overwritten", operation(str(source), destination=str(destination)))
            self.assertEqual(source.read_text(), "source")
            self.assertEqual(destination.read_text(), "original")

    def test_copy_does_not_follow_nested_links(self):
        source = self.root / "source"
        source.mkdir()
        (source / "alias").symlink_to(Path(self.temp.name).parent, target_is_directory=True)
        destination = self.root / "copy"
        self.assertIn("symbolic links", files.copy_file(str(source), destination=str(destination)))
        self.assertFalse(destination.exists())

    def test_write_undo_preserves_newer_user_edits(self):
        target = self.root / "notes.txt"
        files.write_file(str(target), content="assistant content")
        target.write_text("newer user edit")
        self.assertIn("newer contents", self.undo.call_args.args[1]())
        self.assertEqual(target.read_text(), "newer user edit")

    def test_copy_undo_preserves_files_added_later(self):
        source = self.root / "source"
        source.mkdir()
        (source / "original.txt").write_text("original")
        destination = self.root / "copy"
        files.copy_file(str(source), destination=str(destination))
        (destination / "new.txt").write_text("user content")
        self.assertIn("newer files", self.undo.call_args.args[1]())
        self.assertEqual((destination / "new.txt").read_text(), "user content")

    def test_move_undo_never_clobbers_recreated_original(self):
        source = self.root / "source.txt"
        destination = self.root / "destination.txt"
        source.write_text("move me")
        files.move_file(str(source), destination=str(destination))
        source.write_text("new user file")
        self.assertIn("nothing overwritten", self.undo.call_args.args[1]())
        self.assertEqual(source.read_text(), "new user file")
        self.assertEqual(destination.read_text(), "move me")

    def test_exact_case_resolves_when_folded_names_collide(self):
        one = self.root / "Notes.txt"
        two = self.root / "notes.txt"
        one.write_text("one")
        if two.exists():
            self.skipTest("case-insensitive filesystem")
        two.write_text("two")
        self.assertEqual(files._resolve_path(str(one)), one)
        with self.assertRaisesRegex(ValueError, "matches more than one"):
            files._resolve_path(str(self.root / "NOTES.TXT"))


if __name__ == "__main__":
    unittest.main()
