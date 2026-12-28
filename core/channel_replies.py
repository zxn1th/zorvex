"""Read a single owner-requested reply from the saved channel, without consuming it."""
from __future__ import annotations

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import imaplib
import ssl

from core import personal_channels as channels


def telegram_reply(account, check):
    check()
    updates = channels._telegram(account.secret, "getUpdates", {"timeout": 0, "limit": 100})
    if not isinstance(updates, list):
        raise channels.Unknown("Telegram returned an unexpected response.")
    latest = None
    for update in updates:
        if not isinstance(update, dict) or type(update.get("update_id")) is not int:
            continue
        message = update.get("message")
        if not isinstance(message, dict):
            continue
        chat, author = message.get("chat"), message.get("from")
        if (not isinstance(chat, dict) or chat.get("type") != "private"
                or str(chat.get("id")) != account.recipient or not isinstance(author, dict)
                or author.get("is_bot") is not False or str(author.get("id")) != account.recipient):
            continue
        content = message.get("text") or message.get("caption")
        if isinstance(content, str) and (content == "/start" or content.startswith("/start ")):
            continue
        if not isinstance(content, str):
            content = "[Message has no text or caption.]"
        if latest is None or update["update_id"] > latest[0]:
            latest = (update["update_id"], content[:2400])
    full = len(updates) == 100
    if latest is None:
        return ("No private-chat reply found in the first 100 pending bot updates." if full
                else "No reply from the saved private chat in Telegram’s pending bot updates.")
    scope = "Newest matching message among the first 100 pending bot updates" if full else "Latest available private-chat message"
    return f"{scope}\n{latest[1]}"


def _literal(rows):
    return next((row[1] for row in rows if isinstance(row, tuple) and len(row) == 2 and isinstance(row[1], bytes)), None)


def _preview(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    part = message.get_body(preferencelist=("plain", "html"))
    text = ""
    if part is not None and part.get_content_disposition() != "attachment":
        payload = part.get_payload(decode=True) or b""
        try:
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
        except LookupError:
            text = payload.decode("utf-8", "replace")
        if part.get_content_type() == "text/html":
            from bs4 import BeautifulSoup
            html = BeautifulSoup(text, "html.parser")
            for element in html(["style", "script", "template", "head"]):
                element.decompose()
            text = html.get_text(" ", strip=True)
    return text.strip()[:2400] or "[No readable message body in this preview.]"


def _gmail_reply(mailbox, account, check):
    check()
    # A Gmail IMAP substring search can select similar addresses. Check the actual
    # From and To headers before fetching a body. Requiring a reply reference
    # also excludes a self-addressed original when sender and recipient coincide.
    ok, rows = mailbox.uid("SEARCH", None, "FROM", f'"{account.recipient}"', "TO", f'"{account.sender}"',
                           "OR", "HEADER", "In-Reply-To", '""', "HEADER", "References", '""')
    if ok != "OK" or not rows or not isinstance(rows[0], bytes):
        raise channels.Unknown("Gmail could not check for replies.")
    ids = [uid for uid in rows[0].split() if uid.isdigit()]
    for uid in reversed(ids[-12:]):
        check()
        ok, headers = mailbox.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT IN-REPLY-TO REFERENCES)]<0.16384>)")
        if ok != "OK":
            raise channels.Unknown("Gmail could not read the reply headers.")
        raw = _literal(headers)
        if not raw:
            continue
        head = BytesParser(policy=policy.default).parsebytes(raw)
        senders = [address.casefold() for _, address in getaddresses(head.get_all("From", []))]
        recipients = [address.casefold() for _, address in getaddresses(head.get_all("To", []))]
        if (senders != [account.recipient.casefold()] or account.sender.casefold() not in recipients
                or not (head.get("In-Reply-To") or head.get("References"))):
            continue
        check()
        ok, rows = mailbox.uid("FETCH", uid, "(BODY.PEEK[]<0.65536>)")
        body = _literal(rows) if ok == "OK" else None
        if body is None:
            raise channels.Unknown("Gmail could not read the reply body.")
        return f"Latest matching inbox reply\nSubject: {str(head.get('Subject', ''))[:300]}\n{_preview(body)}"
    return ("No exact reply found among the 12 newest inbox matches." if len(ids) > 12
            else "No inbox reply found from the saved delivery address to the sending account.")


@contextmanager
def gmail_inbox(account, check):
    check()
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl.create_default_context(), timeout=12) as mailbox:
            check()
            mailbox.login(account.sender, account.secret)
            check()
            ok, _ = mailbox.select("INBOX", readonly=True)
            if ok != "OK":
                raise channels.Rejected("Gmail could not open the inbox in read-only mode.")
            yield mailbox
    except PermissionError:
        raise
    except (OSError, imaplib.IMAP4.error):
        raise channels.Rejected("Could not read Gmail. Check the sending account, app password, network and IMAP access.") from None


def gmail_reply(account, check):
    with gmail_inbox(account, check) as mailbox:
        return _gmail_reply(mailbox, account, check)
