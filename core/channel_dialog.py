"""Native editor for the authenticated owner's communication channels."""
from __future__ import annotations

import secrets
import threading

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget,
    QVBoxLayout, QWidget,
)

from core import personal_channels as channels
from memory.credential_store import CredentialStoreError

_FORMS = {
    "whatsapp": (
        "Save your international number to open a WhatsApp draft. For outgoing messages, add your WhatsApp Business Cloud API sender and token. Message the business number to open the 24-hour chat window. Review replies in WhatsApp.",
        "Your number", "+91 …", "Meta phone number ID", "WhatsApp access token",
        "https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/", "WhatsApp Cloud API setup",
    ),
    "telegram": (
        "Save a username or phone for drafts. For direct messages, create a bot with BotFather and pair your private chat below.",
        "Your private chat", "@username, +phone, or bot chat ID", "", "BotFather token",
        "https://t.me/BotFather", "Open BotFather",
    ),
    "gmail": (
        "Save your email to open a Gmail draft. To send directly, add a Google app password for a Gmail or Workspace account with two-step verification.",
        "Deliver to", "you@example.com", "Sending account", "Google app password",
        "https://myaccount.google.com/apppasswords", "Google app passwords",
    ),
}


class ChannelDialog(QDialog):
    checked = pyqtSignal(str, object, str, bool, bool)

    def __init__(self, owner_check, parent=None):
        super().__init__(parent)
        self.owner_check = owner_check
        self.setWindowTitle("Personal channels")
        self.setMinimumWidth(490)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setStyleSheet("""
            QDialog, QWidget#ChannelPage {background: #121518; color: #edf1f3;}
            QLabel {color: #e1e7e8; background: transparent;}
            QLineEdit {color: #f2f5f6; background: #1b2025; border: 1px solid #4c555b; padding: 8px; border-radius: 5px;}
            QLineEdit:focus {border-color: #85cfbe;}
            QPushButton, QTabBar::tab {background: #242a30; color: #e4ebeb; padding: 7px 12px; border-radius: 5px;}
            QPushButton:hover, QTabBar::tab:selected {background: #344641; color: #c6f6e9;}
            QPushButton:disabled {color: #899296;}
            QTabWidget::pane {border: 1px solid #394148; border-radius: 5px;}
        """)
        self.tabs = QTabWidget()
        self.fields = {}
        self.baselines = {}
        self.read_controls = {}
        self.status = {}
        self.pending = set()
        self.code = secrets.token_hex(8)
        self.checked.connect(self._finish_check)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(13)
        title = QLabel("Where can Zorvex reach you?")
        font = title.font()
        font.setPointSize(18)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        layout.addWidget(QLabel("Choose a channel to set up. Each connection is saved separately in Keychain."))
        layout.addWidget(self.tabs)
        for channel, name in channels.NAMES.items():
            self.tabs.addTab(self._page(channel), name)
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        layout.addWidget(done, alignment=Qt.AlignmentFlag.AlignRight)

    def _page(self, channel):
        text, recipient_label, placeholder, sender_label, secret_label, url, link = _FORMS[channel]
        page = QWidget()
        page.setObjectName("ChannelPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        note = QLabel(text)
        note.setWordWrap(True)
        layout.addWidget(note)
        help_link = QLabel(f'<a href="{url}" style="color:#9edccb">{link}</a>')
        help_link.setOpenExternalLinks(True)
        layout.addWidget(help_link)
        form = QFormLayout()
        recipient, sender, secret = QLineEdit(), QLineEdit(), QLineEdit()
        recipient.setPlaceholderText(placeholder)
        form.addRow(recipient_label, recipient)
        if sender_label:
            sender.setPlaceholderText("Required with a Meta token" if channel == "whatsapp" else "Defaults to your delivery email")
            form.addRow(sender_label, sender)
        secret.setEchoMode(QLineEdit.EchoMode.Password)
        secret.setPlaceholderText("Leave blank for drafts")
        form.addRow(secret_label, secret)
        layout.addLayout(form)
        self.fields[channel] = (recipient, sender, secret)
        status = QLabel()
        status.setWordWrap(True)
        status.setTextFormat(Qt.TextFormat.PlainText)
        self.status[channel] = status
        if channel == "whatsapp":
            open_chat = QPushButton("Open saved chat in WhatsApp")
            open_chat.setToolTip("Open the saved destination number using the WhatsApp account on this device.")
            open_chat.clicked.connect(self._open_whatsapp)
            layout.addWidget(open_chat)
        if channel in ("gmail", "telegram"):
            text = ("Read replies from my delivery address when I ask"
                    if channel == "gmail" else "Read replies from this private bot chat when I ask")
            toggle = QCheckBox(text)
            toggle.setStyleSheet("color: #e1e7e8")
            layout.addWidget(toggle)
            self.read_controls[channel] = toggle
        if channel == "telegram":
            pair = QLabel(f"To pair, send this command in your bot’s private chat\n/start {self.code}")
            pair.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(pair)
            find = QPushButton("Find my private chat")
            find.clicked.connect(lambda: self._check(channel, pairing=True))
            layout.addWidget(find)
        layout.addStretch()
        layout.addWidget(status)
        buttons = QHBoxLayout()
        for label, callback in (("Save", self._save), ("Check access", self._check), ("Disconnect", self._disconnect)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, fn=callback: fn(channel))
            buttons.addWidget(button)
        layout.addLayout(buttons)
        try:
            if not self.owner_check():
                raise PermissionError()
            saved = channels.load(channel)
            if saved:
                for edit, value in zip(self.fields[channel], (saved.recipient, saved.sender, saved.secret)):
                    edit.setText(value)
                if channel in self.read_controls:
                    self.read_controls[channel].setChecked(saved.read_replies)
                status.setText("Direct-send credentials saved" if saved.secret else "Draft destination saved")
            else:
                status.setText("No destination saved")
        except (CredentialStoreError, ValueError, PermissionError):
            status.setText("Settings could not be read. Check owner access and unlock Keychain.")
        self.baselines[channel] = self._values(channel)
        return page

    def select(self, channel):
        if channel in channels.NAMES:
            self.tabs.setCurrentIndex(list(channels.NAMES).index(channel))

    def _values(self, channel):
        toggle = self.read_controls.get(channel)
        return channels.Account(*(edit.text() for edit in self.fields[channel]),
                                read_replies=bool(toggle and toggle.isChecked()))

    def _owner(self, channel):
        if self.owner_check():
            return True
        self.status[channel].setText("The owner session has expired. Sign in again.")
        return False

    def _open_whatsapp(self):
        from actions.app_automation import _international_digits
        if not self._owner("whatsapp"):
            return
        status = self.status["whatsapp"]
        try:
            saved = channels.load("whatsapp")
            if saved is None:
                status.setText("Save your WhatsApp number first.")
                return
            if "+" + _international_digits(self.fields["whatsapp"][0].text().strip()) != saved.recipient:
                status.setText("Save the new destination before opening its chat.")
                return
            url = QUrl("https://wa.me/" + saved.recipient[1:])
            opened = QDesktopServices.openUrl(url)
            status.setText("Chat link requested. Review the conversation in WhatsApp."
                           if opened else "The system could not open the WhatsApp link.")
        except (ValueError, CredentialStoreError) as exc:
            status.setText(str(exc))

    def _save(self, channel):
        if not self._owner(channel):
            return
        try:
            saved = channels.save(channel, self._values(channel))
            self.baselines[channel] = self._values(channel)
            self.status[channel].setText("Settings saved. Choose Check access to verify." if saved.secret
                                         else "Draft destination saved. Ask Zorvex to message you here.")
        except (ValueError, CredentialStoreError) as exc:
            self.status[channel].setText(str(exc))

    def _disconnect(self, channel):
        if not self._owner(channel):
            return
        try:
            channels.disconnect(channel)
        except CredentialStoreError as exc:
            self.status[channel].setText(str(exc))
            return
        for field in self.fields[channel]:
            field.clear()
        if channel in self.read_controls:
            self.read_controls[channel].setChecked(False)
        self.baselines[channel] = self._values(channel)
        self.status[channel].setText("Disconnected. The saved account and destination were removed.")

    def accept(self):
        if self.owner_check():
            for channel, previous in self.baselines.items():
                if self._values(channel) != previous:
                    self.select(channel)
                    self._save(channel)
                    if self._values(channel) != self.baselines[channel]:
                        return
        super().accept()

    def _check(self, channel, pairing=False):
        if not self._owner(channel) or channel in self.pending:
            return
        values = self._values(channel)
        self.pending.add(channel)
        self.status[channel].setText("Looking for your private chat…" if pairing else "Checking access…")

        def work():
            try:
                if not self.owner_check():
                    raise PermissionError("Owner session expired.")
                result = (channels.find_private_chat(values.secret.strip(), self.code) if pairing
                          else channels.check_access(channel, values))
                success = True
            except (channels.Rejected, channels.Unknown, ValueError, PermissionError) as exc:
                result, success = str(exc), False
            except Exception:
                result, success = "Could not check this connection.", False
            try:
                self.checked.emit(channel, values, result, success, pairing)
            except RuntimeError:
                pass  # The window was closed while the provider was responding.

        threading.Thread(target=work, name="channel-check", daemon=True).start()

    def _finish_check(self, channel, values, result, success, pairing):
        self.pending.discard(channel)
        if not self._owner(channel):
            return
        if self._values(channel) != values:
            self.status[channel].setText("Settings changed. Check the new values.")
        elif success and pairing:
            self.fields[channel][0].setText(result)
            self.status[channel].setText("Private chat found. Choose Save to connect it.")
        else:
            self.status[channel].setText(result)
