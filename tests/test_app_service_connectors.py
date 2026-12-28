import json
from urllib.parse import parse_qs, urlsplit
from unittest import TestCase
from unittest.mock import patch

from actions import app_automation, open_app
from core import outcome


class AppServiceConnectorsTests(TestCase):
    def call(self, action, **params):
        return app_automation.app_automation({"action": action, **params})

    def test_service_status_only_checks_local_client_registration(self):
        with patch.object(app_automation, "_native_service_bundle", return_value="org.telegram.desktop") as probe, \
             patch.object(app_automation, "_open_app_target") as launch:
            result = self.call("service_status", service="telegram")

        probe.assert_called_once_with("telegram")
        launch.assert_not_called()
        self.assertEqual(json.loads(outcome.unwrap(result))["services"], [{
            "service": "Telegram", "native_app": "installed", "bundle_id": "org.telegram.desktop",
            "web": "https://web.telegram.org/k/", "signed_in": None, "draft_supported": True,
        }])

    def test_auto_opens_exact_native_bundle_and_checks_foreground(self):
        with patch.object(app_automation, "_native_service_bundle", return_value="net.whatsapp.WhatsApp"), \
             patch.object(app_automation, "_open_app_target", return_value=True) as launch, \
             patch("core.native_desktop.apps", return_value=[{"bundle_id": "net.whatsapp.WhatsApp", "active": True}]):
            result = self.call("open_service", service="whatsapp")

        launch.assert_called_once_with("-b", "net.whatsapp.WhatsApp")
        self.assertTrue(result.startswith("status=done"))

    def test_explicit_web_uses_default_browser_and_skips_native_probe(self):
        with patch.object(app_automation, "_native_service_bundle") as probe, \
             patch.object(app_automation, "_default_browser_bundle", return_value="com.apple.Safari"), \
             patch.object(app_automation, "_open_app_target", return_value=True) as launch:
            result = self.call("open_service", service="slack", route="web")

        probe.assert_not_called()
        launch.assert_called_once_with("-b", "com.apple.Safari", "-u", "https://app.slack.com/")
        self.assertTrue(result.startswith("status=unverified"))

    def test_missing_native_requires_explicit_fallback_when_native_requested(self):
        with patch.object(app_automation, "_native_service_bundle", return_value=None), \
             patch.object(app_automation, "_default_browser_bundle", return_value=None), \
             patch.object(app_automation, "_open_app_target", return_value=True) as launch:
            native = self.call("open_service", service="discord", route="native")
            launch.assert_not_called()
            auto = self.call("open_service", service="discord")

        self.assertTrue(native.startswith("status=failed"))
        self.assertTrue(auto.startswith("status=unverified"))
        launch.assert_called_once_with("-u", "https://discord.com/app")

    def test_open_app_uses_shared_connector_for_known_mac_services(self):
        with patch.object(open_app, "_SYSTEM", "Darwin"), \
             patch.object(app_automation, "app_automation", return_value="service receipt") as service, \
             patch.object(open_app.appidentity, "running") as generic:
            self.assertEqual(open_app.open_app({"app_name": "WhatsApp Web"}), "service receipt")
            service.assert_called_once_with({"action": "open_service", "service": "whatsapp", "route": "web"})
            service.reset_mock()
            self.assertEqual(open_app.open_app({"app_name": "Telegram", "route": "native"}), "service receipt")
            service.assert_called_once_with({"action": "open_service", "service": "telegram", "route": "native"})
            service.reset_mock()
            conflict = open_app.open_app({"app_name": "Telegram Desktop", "route": "web"})

        self.assertTrue(conflict.startswith("status=failed"))
        service.assert_not_called()
        generic.assert_not_called()

    def test_open_app_keeps_regular_mac_apps_on_generic_path(self):
        with patch.object(open_app, "_SYSTEM", "Darwin"), \
             patch.object(app_automation, "app_automation") as service, \
             patch.object(open_app.appidentity, "running", return_value=[]), \
             patch.object(open_app.appidentity, "snapshot", return_value=set()), \
             patch.object(open_app.threading, "Thread") as worker:
            result = open_app.open_app({"app_name": "Preview"})

        self.assertTrue(result.startswith("status=started"))
        service.assert_not_called()
        worker.return_value.start.assert_called_once_with()

    def test_telegram_native_draft_encodes_message_and_exact_handle(self):
        with patch.object(app_automation, "_native_service_bundle", return_value="org.telegram.desktop"), \
             patch.object(app_automation, "_open_uri", return_value=True) as launch:
            result = self.call("telegram_draft", receiver="@test_user", message_text="@hello\n&text=wrong")

        uri = urlsplit(launch.call_args.args[0])
        self.assertEqual((uri.scheme, uri.netloc), ("tg", "resolve"))
        self.assertEqual(launch.call_args.kwargs, {"bundle_id": "org.telegram.desktop"})
        self.assertEqual(parse_qs(uri.query), {"domain": ["test_user"], "text": [" @hello\n&text=wrong"]})
        self.assertTrue(result.startswith("status=unverified"))
        self.assertIn("Nothing was sent", result)

    def test_telegram_web_draft_encodes_phone_and_uses_https(self):
        with patch.object(app_automation, "_default_browser_bundle", return_value="com.apple.Safari"), \
             patch.object(app_automation, "_open_uri", return_value=True) as launch:
            self.call("telegram_draft", receiver="+1 (202) 555-0123", message_text="Hello 👋", route="web")

        uri = urlsplit(launch.call_args.args[0])
        self.assertEqual((uri.scheme, uri.netloc, uri.path), ("https", "t.me", "/+12025550123"))
        self.assertEqual(parse_qs(uri.query), {"text": ["Hello 👋"]})
        self.assertEqual(launch.call_args.kwargs, {"bundle_id": "com.apple.Safari"})

    def test_whatsapp_picker_stays_in_browser_and_exact_recipient_prefers_desktop(self):
        text = "नमस्ते 👋\nA & B + C?"
        with patch.object(app_automation, "_native_service_bundle", return_value="net.whatsapp.WhatsApp"), \
             patch.object(app_automation, "_default_browser_bundle", return_value="com.apple.Safari"), \
             patch.object(app_automation, "_open_uri", return_value=True) as launch:
            self.call("whatsapp_draft", message_text="a & b")
            launch.assert_called_once_with("https://wa.me/?text=a%20%26%20b", bundle_id="com.apple.Safari")
            launch.reset_mock()
            native = self.call("whatsapp_draft", receiver="+1 202-555-0123", message_text=text)

        uri = urlsplit(launch.call_args.args[0])
        self.assertEqual((uri.scheme, uri.netloc), ("whatsapp", "send"))
        self.assertEqual(parse_qs(uri.query), {"phone": ["12025550123"], "text": [text]})
        self.assertEqual(launch.call_args.kwargs, {"bundle_id": "net.whatsapp.WhatsApp"})
        self.assertIn("route=native", native)
        self.assertIn("Nothing was sent", native)

    def test_whatsapp_never_opens_picker_for_unresolved_named_recipient(self):
        with patch.object(app_automation, "_open_uri") as launch:
            result = self.call("whatsapp_draft", receiver="Alex", message_text="Draft")
        self.assertTrue(result.startswith("status=ask"))
        launch.assert_not_called()

    def test_whatsapp_respects_route_and_falls_back_only_on_definite_native_failure(self):
        for route, native_result, expected in (
                ("auto", False, ["whatsapp", "https"]),
                ("auto", None, ["whatsapp"]),
                ("native", False, ["whatsapp"]),
                ("web", True, ["https"])):
            with self.subTest(route=route, native_result=native_result), \
                 patch.object(app_automation, "_native_service_bundle", return_value="net.whatsapp.WhatsApp") as probe, \
                 patch.object(app_automation, "_default_browser_bundle", return_value="com.apple.Safari"), \
                 patch.object(app_automation, "_open_uri") as launch:
                launch.side_effect = lambda uri, **_: native_result if uri.startswith("whatsapp:") else True
                result = self.call("whatsapp_draft", phone="+12025550123", message_text="A + B", route=route)
                self.assertEqual([urlsplit(call.args[0]).scheme for call in launch.call_args_list], expected)
                if expected[-1] == "https":
                    uri = urlsplit(launch.call_args.args[0])
                    self.assertEqual((uri.netloc, uri.path), ("wa.me", "/12025550123"))
                    self.assertEqual(parse_qs(uri.query), {"text": ["A + B"]})
                    self.assertIn("route=web", result)
                if route == "web":
                    probe.assert_not_called()

    def test_draft_rejects_ambiguous_and_reserved_addresses_before_launch(self):
        with patch.object(app_automation, "_open_uri") as launch:
            for action, address in [("telegram_draft", "Alex"), ("telegram_draft", "@login"),
                                    ("telegram_draft", "@user/name"), ("telegram_draft", "@username\n"),
                                    ("whatsapp_draft", "+1 evil 2025550123"),
                                    ("whatsapp_draft", "12025550123")]:
                with self.subTest(action=action, address=address):
                    fields = {"phone": address} if action == "whatsapp_draft" else {"receiver": address}
                    result = self.call(action, message_text="Test", **fields)
                    self.assertTrue(result.startswith("status=failed"))

        launch.assert_not_called()

    def test_draft_timeout_leaves_launch_unverified_and_does_not_echo_content(self):
        with patch.object(app_automation, "_open_uri", return_value=None):
            result = self.call("whatsapp_draft", message_text="Private message")

        self.assertTrue(result.startswith("status=unverified"))
        self.assertIn("timed out", result)
        self.assertNotIn("Private message", result)
