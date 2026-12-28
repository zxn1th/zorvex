"""Owner-configured personal channels. Each connection is a single Keychain item."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from email.message import EmailMessage
import json
import re
import smtplib
import ssl
from urllib.parse import urlencode

from memory import credential_store

NAMES = {"whatsapp": "WhatsApp", "telegram": "Telegram", "gmail": "Gmail"}
_GRAPH = "https://graph.facebook.com/v24.0"
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}")
_BOT_TOKEN = re.compile(r"[1-9][0-9]{3,19}:[A-Za-z0-9_-]{20,128}")


@dataclass(frozen=True)
class Account:
    recipient: str = ""
    sender: str = ""
    secret: str = field(default="", repr=False)
    read_replies: bool = False


def normalize(channel: str, account: Account) -> Account:
    from actions.app_automation import _international_digits, _TELEGRAM_SERVICE_PATHS

    if channel not in NAMES:
        raise ValueError("Choose WhatsApp, Telegram, or Gmail.")
    for value in (account.recipient, account.sender, account.secret):
        if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 for c in value):
            raise ValueError("Enter a single line in each account field.")
    recipient, sender, secret = (v.strip() for v in (account.recipient, account.sender, account.secret))
    if not recipient:
        raise ValueError("Enter the destination where Zorvex should reach you.")
    if channel == "whatsapp":
        recipient = "+" + _international_digits(recipient)
        if bool(sender) != bool(secret) or (sender and not re.fullmatch(r"[1-9][0-9]{4,24}", sender)):
            raise ValueError("For direct sending, enter both the Meta phone number ID and access token.")
        if secret and not re.fullmatch(r"[A-Za-z0-9._|-]{12,4096}", secret):
            raise ValueError("Enter a valid Meta access token.")
    elif channel == "telegram":
        if secret:
            if not _BOT_TOKEN.fullmatch(secret):
                raise ValueError("Enter the bot token issued by BotFather.")
            if not re.fullmatch(r"[1-9][0-9]{0,15}", recipient) or int(recipient) >= 2**52:
                raise ValueError("For bot messages, pair your private chat or enter its numeric chat ID.")
        elif recipient.startswith("+"):
            recipient = "+" + _international_digits(recipient)
        elif (not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{2,31}", recipient)
              or recipient[1:].lower() in _TELEGRAM_SERVICE_PATHS):
            raise ValueError("For drafts, enter your Telegram @username or full international phone number.")
        sender = ""
    else:
        if not valid_email(recipient) or (sender and not valid_email(sender)):
            raise ValueError("Enter one email address per field.")
        secret = secret.replace(" ", "")
        if secret and not re.fullmatch(r"[a-zA-Z0-9]{16}", secret):
            raise ValueError("Use the 16-character Google app password for the sending account.")
        if secret and not sender:
            sender = recipient
    if type(account.read_replies) is not bool or (account.read_replies and (not secret or channel == "whatsapp")):
        raise ValueError("Reply reading requires a connected Telegram or Gmail account.")
    return Account(recipient, sender, secret, account.read_replies)


def valid_email(value: str) -> bool:
    return len(value) <= 254 and bool(_EMAIL.fullmatch(value)) and ".." not in value


def _account_id(channel: str) -> str:
    if channel not in NAMES:
        raise ValueError("Unknown personal channel.")
    return f"personal-channels/{channel}"


def load(channel: str) -> Account | None:
    raw = credential_store.get_secret(_account_id(channel))
    if raw is None:
        return None
    try:
        return normalize(channel, Account(**json.loads(raw)))
    except (ValueError, TypeError):
        raise ValueError("Saved channel settings are unreadable. Replace or disconnect this channel.") from None


def save(channel: str, account: Account) -> Account:
    normalized = normalize(channel, account)
    credential_store.set_secret(_account_id(channel), json.dumps(asdict(normalized)))
    return normalized


def disconnect(channel: str) -> None:
    credential_store.delete_secret(_account_id(channel))


class Rejected(RuntimeError):
    """The provider explicitly rejected the operation."""


class Unknown(RuntimeError):
    """No conclusive response came back. Repeating a send may duplicate it."""


def _request(method, url, **kwargs):
    import requests
    try:
        r = requests.request(method, url, timeout=(5, 12), allow_redirects=False, **kwargs)
        if 400 <= r.status_code < 500:
            hint = "Check the sender credentials and destination."
            if r.status_code == 429:
                hint = "The provider rate limit was reached."
            elif r.status_code == 409 and url.endswith("/getUpdates"):
                hint = "Telegram bot updates are in use. Check whether this bot has a webhook or another poller."
            elif "graph.facebook.com" in url and url.endswith("/messages"):
                hint = "Check the access token, recipient and WhatsApp messaging window."
            raise Rejected(f"The provider declined the request (HTTP {r.status_code}). {hint}")
        if not 200 <= r.status_code < 300:
            raise Unknown("The provider returned an inconclusive response.")
        result = r.json()
    except (requests.RequestException, ValueError):
        # Telegram authenticates in the URL. Never surface raw request exceptions.
        raise Unknown("The provider response could not be confirmed.") from None
    if not isinstance(result, dict):
        raise Unknown("The provider returned an unexpected response.")
    return result


def _telegram(token, method, data):
    result = _request("POST", f"https://api.telegram.org/bot{token}/{method}", json=data)
    if result.get("ok") is False:
        raise Rejected("Telegram declined the request. Check the bot token and private chat.")
    if result.get("ok") is not True:
        raise Unknown("Telegram returned an unexpected response.")
    return result.get("result")


def find_private_chat(token: str, code: str) -> str:
    """Find only the private conversation that supplied this dialog's one-time code."""
    if not _BOT_TOKEN.fullmatch(token):
        raise ValueError("Enter your BotFather token first.")
    updates = _telegram(token, "getUpdates", {"timeout": 0, "limit": 100})
    if not isinstance(updates, list):
        raise Unknown("Telegram did not return updates.")
    matches = set()
    for update in updates:
        message = update.get("message") if isinstance(update, dict) else None
        if not isinstance(message, dict) or message.get("text") != "/start " + code:
            continue
        chat = message.get("chat", {})
        if (isinstance(chat, dict) and chat.get("type") == "private"
                and type(chat.get("id")) is int and chat["id"] > 0):
            matches.add(str(chat["id"]))
    if len(matches) != 1:
        raise ValueError("Send the displayed command to your bot in a private chat, then try again. You can also enter your private chat ID.")
    return matches.pop()


def _gmail(account: Account, message=None, before_send=None):
    try:
        smtp = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12, context=ssl.create_default_context())
    except (OSError, smtplib.SMTPException):
        raise Rejected("Could not connect to Gmail.") from None
    try:
        try:
            smtp.login(account.sender, account.secret)
        except (OSError, smtplib.SMTPException):
            raise Rejected("Gmail sign-in failed. Check the sending address, app password and Google Account settings.") from None
        if message is not None:
            if before_send:
                before_send()
            try:
                refused = smtp.send_message(message)
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
                raise Rejected("Gmail declined this message. Check the sender and recipient.") from None
            except (OSError, smtplib.SMTPException):
                raise Unknown("Gmail did not return a submission receipt.") from None
            if refused:
                raise Rejected("Gmail declined the recipient.")
    finally:
        try:
            smtp.close()
        except OSError:
            pass  # Closing the socket cannot invalidate a response already received.


def check_access(channel: str, account: Account) -> str:
    account = normalize(channel, account)
    if not account.secret:
        return "Destination format checked. Drafts open in the app for you to send."
    if channel == "telegram":
        chat = _telegram(account.secret, "getChat", {"chat_id": account.recipient})
        if not isinstance(chat, dict) or chat.get("type") != "private" or str(chat.get("id")) != account.recipient:
            raise Rejected("Telegram could not verify the specified private chat.")
        if account.read_replies:
            webhook = _telegram(account.secret, "getWebhookInfo", {})
            if not isinstance(webhook, dict) or not isinstance(webhook.get("url"), str):
                raise Unknown("Telegram could not confirm how this bot receives updates.")
            if webhook["url"]:
                raise Rejected("Telegram verified this chat. Use a bot without an active webhook to read replies here.")
            return "Telegram verified the private chat and on-demand update access."
        return "Telegram verified access to this private chat."
    if channel == "gmail":
        _gmail(account)
        if account.read_replies:
            from core.channel_replies import gmail_inbox
            with gmail_inbox(account, lambda: None):
                return "Gmail accepted the sending account and opened its inbox in read-only mode."
        return "Gmail accepted the sending account and app password."
    phone = _request("GET", f"{_GRAPH}/{account.sender}", params={"fields": "id,display_phone_number"},
                     headers={"Authorization": "Bearer " + account.secret})
    if str(phone.get("id")) != account.sender or not phone.get("display_phone_number"):
        raise Rejected("Meta could not verify the specified sending number.")
    return "Meta verified the WhatsApp sending number. Recipient delivery requires an eligible chat."


def submit(channel: str, account: Account, message: str, subject: str, before_send) -> str:
    """Submit once. Only provider acceptance can be established here."""
    before_send()
    if channel == "gmail":
        email = EmailMessage()
        email["From"], email["To"], email["Subject"] = account.sender, account.recipient, subject
        email.set_content(message)
        _gmail(account, email, before_send)
    elif channel == "telegram":
        reply = _telegram(account.secret, "sendMessage", {"chat_id": account.recipient, "text": message})
        if (not isinstance(reply, dict) or type(reply.get("message_id")) is not int
                or reply["message_id"] <= 0 or not isinstance(reply.get("chat"), dict)
                or reply["chat"].get("type") != "private" or str(reply["chat"].get("id")) != account.recipient):
            raise Unknown("Telegram did not return a matching private-chat message receipt.")
    elif channel == "whatsapp":
        reply = _request("POST", f"{_GRAPH}/{account.sender}/messages",
                         headers={"Authorization": "Bearer " + account.secret},
                         json={"messaging_product": "whatsapp", "to": account.recipient[1:],
                               "type": "text", "text": {"body": message}})
        messages = reply.get("messages")
        if (not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict)
                or not isinstance(messages[0].get("id"), str) or not messages[0]["id"].startswith("wamid.")):
            raise Unknown("WhatsApp did not return a message receipt.")
    else:
        raise ValueError("Unknown channel.")
    return f"{NAMES[channel]} accepted the message for submission. Delivery to the recipient is unconfirmed."


def gmail_draft(recipient: str, message: str, subject: str):
    import webbrowser
    from core import outcome
    query = urlencode({"view": "cm", "fs": 1, "to": recipient, "su": subject, "body": message})
    if not webbrowser.open("https://mail.google.com/mail/?" + query):
        return outcome.failed("send_message", "The browser could not open Gmail.")
    return outcome.unverified("send_message", "Gmail compose requested. Review the account and draft, then press Send.",
                              send_action="not performed")
