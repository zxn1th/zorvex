import os
from unittest.mock import Mock

import pytest

from actions import send_message as messaging
from core import personal_channels as channels

TOKEN = "1234567:" + "T" * 35


@pytest.fixture
def store(monkeypatch):
    data = {}
    monkeypatch.setattr(channels.credential_store, "get_secret", data.get)
    monkeypatch.setattr(channels.credential_store, "set_secret", data.__setitem__)
    monkeypatch.setattr(channels.credential_store, "delete_secret", lambda k: data.pop(k, None))
    return data


def test_independent_keychain_entries_and_draft_changes(store):
    whatsapp = channels.save("whatsapp", channels.Account("+1 (202) 555-0123"))
    assert whatsapp.recipient == "+12025550123"
    channels.save("telegram", channels.Account("@first_account"))
    channels.save("gmail", channels.Account("new@example.org", "", "abcd efgh ijkl mnop"))
    assert len(store) == 3
    channels.save("telegram", channels.Account("@second_account"))
    assert channels.load("telegram").recipient == "@second_account"
    gmail = channels.load("gmail")
    assert gmail.sender == gmail.recipient and gmail.secret == "abcdefghijklmnop"
    assert gmail.secret not in repr(gmail)
    channels.disconnect("telegram")
    assert channels.load("telegram") is None
    assert channels.load("whatsapp") == whatsapp


@pytest.mark.parametrize("channel,account", [
    ("whatsapp", channels.Account("12025550123")),
    ("whatsapp", channels.Account("+12025550123", "123456")),
    ("whatsapp", channels.Account("+12025550123", "", "wrong")),
    ("telegram", channels.Account("@login")),
    ("telegram", channels.Account("-42555", "", TOKEN)),
    ("telegram", channels.Account("@private_chat", "", TOKEN)),
    ("gmail", channels.Account("a@example.org\nb@example.org")),
    ("gmail", channels.Account("a@example.org,b@example.org")),
    ("gmail", channels.Account("x@example.org", "", "bad")),
])
def test_invalid_edit_preserves_previous_account(store, channel, account):
    with pytest.raises(ValueError):
        channels.save(channel, account)
    assert not store


def test_pairing_requires_one_private_chat_matching_this_dialog(monkeypatch):
    def update(chat, text, kind="private"):
        return {"message": {"text": text, "chat": {"type": kind, "id": chat}}}
    mock = Mock(return_value=[update(111, "/start other"), update(222, "/start test-code", "group"),
                              update(333, "/start test-code")])
    monkeypatch.setattr(channels, "_telegram", mock)
    assert channels.find_private_chat(TOKEN, "test-code") == "333"
    mock.assert_called_once_with(TOKEN, "getUpdates", {"timeout": 0, "limit": 100})
    mock.return_value += [update(444, "/start test-code")]
    with pytest.raises(ValueError):
        channels.find_private_chat(TOKEN, "test-code")


def test_telegram_receipt_requires_matching_private_chat(monkeypatch):
    api = Mock(return_value={"chat": {"id": 123, "type": "private"}, "message_id": 44})
    monkeypatch.setattr(channels, "_telegram", api)
    account = channels.Account("123", "", TOKEN)
    assert "accepted" in channels.submit("telegram", account, "Hi", "", lambda: None)
    api.assert_called_once_with(TOKEN, "sendMessage", {"chat_id": "123", "text": "Hi"})
    api.return_value["chat"]["id"] = 456
    with pytest.raises(channels.Unknown):
        channels.submit("telegram", account, "Hi", "", lambda: None)
    assert api.call_count == 2


def test_whatsapp_transport_and_failed_receipt(monkeypatch):
    post = Mock(return_value={"messages": [{"id": "wamid.example"}]})
    monkeypatch.setattr(channels, "_request", post)
    account = channels.Account("+12025550123", "98765432", "a" * 24)
    result = channels.submit("whatsapp", account, "Hello", "", lambda: None)
    assert "accepted" in result and "unconfirmed" in result
    method, url = post.call_args.args
    assert method == "POST" and url.endswith("/98765432/messages")
    assert post.call_args.kwargs["json"] == {"messaging_product": "whatsapp", "to": "12025550123",
                                            "type": "text", "text": {"body": "Hello"}}
    post.return_value = {"messages": []}
    with pytest.raises(channels.Unknown):
        channels.submit("whatsapp", account, "Hi", "", lambda: None)
    assert post.call_count == 2


def test_gmail_tls_login_check_and_send(monkeypatch):
    client = Mock()
    client.send_message.return_value = {}
    connect = Mock(return_value=client)
    monkeypatch.setattr(channels.smtplib, "SMTP_SSL", connect)
    gmail = channels.Account("to@example.org", "from@gmail.com", "abcdefghijklmnop")
    assert "accepted" in channels.check_access("gmail", gmail)
    client.send_message.assert_not_called()
    result = channels.submit("gmail", gmail, "Hello", "Plans", lambda: None)
    assert connect.call_args.args == ("smtp.gmail.com", 465)
    assert connect.call_args.kwargs["context"].check_hostname
    assert "accepted" in result
    msg = client.send_message.call_args.args[0]
    assert str(msg["To"]) == gmail.recipient and str(msg["From"]) == gmail.sender
    assert msg["Subject"] == "Plans" and msg.get_content() == "Hello\n"
    client.send_message.side_effect = channels.smtplib.SMTPServerDisconnected("connection dropped")
    with pytest.raises(channels.Unknown):
        channels.submit("gmail", gmail, "Hello", "Plans", lambda: None)
    assert client.send_message.call_count == 2


def test_voice_entry_opens_setup_then_uses_saved_recipient_after_review(store, monkeypatch):
    from core import confirm
    params = {"platform": "telegram", "receiver": "me", "message_text": "Exact message"}
    owner, player = Mock(), Mock()
    result = messaging.send_message(params, player=player, authority=owner)
    assert result.startswith("status=ask")
    player.open_personal_channels.assert_called_once_with("telegram")
    gate = Mock(return_value="awaiting approval")
    monkeypatch.setattr(confirm, "request", gate)
    api = Mock(return_value={"chat": {"id": 123, "type": "private"}, "message_id": 1})
    monkeypatch.setattr(channels, "_telegram", api)
    account = channels.Account("123", "", TOKEN)
    channels.save("telegram", account)
    messaging.send_message(params, player=player, authority=owner)
    review = gate.call_args.kwargs
    assert "To: 123" in review["detail"] and "Exact message" in review["detail"] and TOKEN not in str(review)
    api.assert_not_called()
    channels.save("telegram", channels.Account("456", "", TOKEN))
    assert "settings changed" in review["run"]()
    api.assert_not_called()
    channels.save("telegram", account)
    messaging.send_message(params, player=player, authority=owner)
    gate.call_args.kwargs["run"]()
    api.assert_called_once()
    messaging.send_message(params, player=player, authority=owner)
    owner.check.side_effect = PermissionError("revoked")
    with pytest.raises(PermissionError):
        gate.call_args.kwargs["run"]()
    api.assert_called_once()


def test_draft_route_preserves_content_and_never_attempts_direct_send(store, monkeypatch):
    from urllib.parse import urlsplit, parse_qs
    params = {"platform": "gmail", "receiver": "me", "message_text": "  Hello & नमस्ते",
              "subject": "Today's plan", "route": "web"}
    channels.save("gmail", channels.Account("one@example.org", "from@gmail.com", "abcdefghijklmnop"))
    launch = Mock(return_value=True)
    monkeypatch.setattr("webbrowser.open", launch)
    monkeypatch.setattr(channels, "_gmail", lambda *_: pytest.fail("SMTP should not be called"))
    result = messaging.send_message(params, authority=Mock())
    assert "not performed" in result
    url = urlsplit(launch.call_args.args[0])
    query = parse_qs(url.query)
    assert url.netloc == "mail.google.com" and query["to"] == ["one@example.org"]
    assert query["su"] == [params["subject"]] and query["body"] == [params["message_text"]]


def test_http_timeout_hides_token_and_never_retries(monkeypatch):
    import requests
    error = requests.exceptions.Timeout("https://api.telegram.org/bot" + TOKEN + "/sendMessage")
    request = Mock(side_effect=error)
    monkeypatch.setattr(requests, "request", request)
    with pytest.raises(channels.Unknown) as exc:
        channels.submit("telegram", channels.Account("123", "", TOKEN), "Hello", "", lambda: None)
    assert TOKEN not in str(exc.value) and request.call_count == 1
    assert request.call_args.kwargs["allow_redirects"] is False


def test_native_editor_saves_separately_and_honors_expiration(store, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QLineEdit
    from core.channel_dialog import ChannelDialog
    app = QApplication.instance() or QApplication([])
    owner = Mock(return_value=True)
    dialog = ChannelDialog(owner)
    assert dialog.tabs.count() == 3
    dialog.fields["whatsapp"][0].setText("+1 (202) 555-0123")
    dialog._save("whatsapp")
    from core import channel_dialog
    launch = Mock(return_value=True)
    monkeypatch.setattr(channel_dialog.QDesktopServices, "openUrl", launch)
    dialog._open_whatsapp()
    assert launch.call_args.args[0].toString() == "https://wa.me/12025550123"
    dialog.fields["whatsapp"][0].setText("+12025550124")
    dialog._open_whatsapp()
    launch.assert_called_once()
    dialog.fields["whatsapp"][0].setText("+12025550123")
    dialog.select("gmail")
    assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Gmail"
    assert dialog.fields["gmail"][2].echoMode() == QLineEdit.EchoMode.Password
    dialog.fields["gmail"][0].setText("one@example.org")
    dialog._save("gmail")
    owner.return_value = False
    dialog._disconnect("whatsapp")
    assert len(store) == 2 and "expired" in dialog.status["whatsapp"].text()
    owner.return_value = True
    dialog.fields["telegram"][0].setText("@setup")
    dialog.fields["gmail"][0].setText("bad address")
    dialog.accept()
    assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Gmail"
    assert channels.load("gmail").recipient == "one@example.org"
    dialog.fields["gmail"][0].setText("changed@example.org")
    dialog.accept()
    assert channels.load("telegram").recipient == "@setup"
    assert channels.load("gmail").recipient == "changed@example.org"
    dialog.close()
    app.processEvents()


def test_voice_registry_reports_confirmation_as_pending(store, monkeypatch):
    from pathlib import Path
    from core import confirm
    from core.action_loader import discover_actions
    actions = discover_actions(Path(__file__).resolve().parents[1] / "actions", logger=lambda _: None)
    channels.save("whatsapp", channels.Account("+12025550123", "123456", "a" * 24))
    monkeypatch.setattr(confirm, "request", Mock(return_value="[CONFIRMATION_PENDING] Review the exact message."))
    api = Mock()
    monkeypatch.setattr(channels, "_request", api)
    result = actions.run("send_message", {"receiver": "me", "platform": "WhatsApp", "message_text": "Meeting at five."},
                         {"authority": Mock()})
    assert result.startswith("status=ask") and "CONFIRMATION_PENDING" in result
    api.assert_not_called()


def test_whatsapp_typing_uses_saved_recipient_and_bypasses_direct_transport(store, monkeypatch):
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit
    from actions import app_automation
    from core import confirm
    from core.action_loader import discover_actions

    actions = discover_actions(Path(__file__).resolve().parents[1] / "actions", logger=lambda _: None)
    channels.save("whatsapp", channels.Account("+12025550123", "123456", "a" * 24))
    launch = Mock(return_value=True)
    review = Mock()
    api = Mock()
    monkeypatch.setattr(app_automation, "_native_service_bundle", lambda _: "net.whatsapp.WhatsApp")
    monkeypatch.setattr(app_automation, "_open_uri", launch)
    monkeypatch.setattr(confirm, "request", review)
    monkeypatch.setattr(channels, "_request", api)

    text = "  कल मिलते हैं! 👋\nBring A + B.  "
    result = actions.run("send_message",
        {"receiver": "me", "platform": "WhatsApp", "message_text": text, "draft_only": True},
        {"authority": Mock()},
    )

    assert result.startswith("status=unverified") and "Nothing was sent" in result
    assert parse_qs(urlsplit(launch.call_args.args[0]).query) == {"phone": ["12025550123"], "text": [text]}
    assert launch.call_args.kwargs == {"bundle_id": "net.whatsapp.WhatsApp"}
    review.assert_not_called()
    api.assert_not_called()
