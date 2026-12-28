import platform
import re
import subprocess
import threading
import time
from functools import partial
from pathlib import Path

from core import outcome
from core.lazyimport import LazyModule, installed

# Imported on first USE, not at launch — see core/lazyimport.py. PAUSE is 0.06
# here rather than computer_control's 0.05, as it always was: typing into
# somebody else's chat window wants a little more room than a hotkey does.
_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")


def _configure_pyautogui(module) -> None:
    module.FAILSAFE = True
    module.PAUSE    = 0.06


pyautogui = LazyModule("pyautogui", _configure_pyautogui)
pyperclip = LazyModule("pyperclip")

def _get_os() -> str:
    return {"Darwin": "mac", "Windows": "windows", "Linux": "linux"}.get(
        platform.system(), "unsupported"
    )


def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _paste_text(text: str) -> None:
    _require_pyautogui()

    os_name = _get_os()
    paste_hotkey = ("command", "v") if os_name == "mac" else ("ctrl", "v")

    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.15)
        pyautogui.hotkey(*paste_hotkey)
        time.sleep(0.1)
    else:
        pyautogui.write(text, interval=0.03)


def _clear_and_paste(text: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    select_all = ("command", "a") if os_name == "mac" else ("ctrl", "a")
    pyautogui.hotkey(*select_all)
    time.sleep(0.1)
    pyautogui.press("delete")
    time.sleep(0.1)
    _paste_text(text)

def _open_app(app_name: str) -> bool:
    _require_pyautogui()
    os_name = _get_os()

    try:
        if os_name == "windows":
            pyautogui.press("win")
            time.sleep(0.5)
            _paste_text(app_name)
            time.sleep(0.6)
            pyautogui.press("enter")
            time.sleep(2.5)
            return True

        elif os_name == "mac":
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            if result.returncode != 0:
                result = subprocess.run(
                    ["open", "-a", f"{app_name}.app"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                )
            time.sleep(2.5)
            return result.returncode == 0

        else: 
            launched = False
            for launcher in [
                ["gtk-launch", app_name.lower()],
                [app_name.lower()],
            ]:
                try:
                    subprocess.Popen(
                        launcher,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    launched = True
                    break
                except FileNotFoundError:
                    continue
            time.sleep(2.5)
            return launched

    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open {app_name}: {e}")
        return False


def _open_browser_url(url: str) -> bool:
    import webbrowser
    try:
        if not webbrowser.open(url):
            return False
        time.sleep(4.0)
        return True
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open browser: {e}")
        return False

def _search_in_app(query: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    search_hotkey = ("command", "f") if os_name == "mac" else ("ctrl", "f")

    pyautogui.hotkey(*search_hotkey)
    time.sleep(0.5)
    _clear_and_paste(query)
    time.sleep(1.0)

def _desktop_send(app_name: str, receiver: str, message: str) -> str:
    if not _open_app(app_name):
        return outcome.failed(
            "send_message", f"{app_name} could not be opened, so nothing was "
            f"typed and no message was sent",
            platform=app_name, to=receiver,
        )

    time.sleep(1.0)
    _search_in_app(receiver)
    pyautogui.press("enter")
    time.sleep(0.8)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    # UNVERIFIED, AND THAT IS THE HONEST ANSWER.
    #
    # Everything above is keystrokes with sleeps between them: press Win, type
    # the app name, Ctrl+F, type the contact, Enter, paste, Enter. Nothing
    # reads back which window received any of it. On a machine one second
    # slower than these sleeps assume, the whole sequence lands somewhere else
    # — and the old code still returned "Message sent to X via Y."
    #
    # There is no read-back to add here without a driver per application, and
    # `_send_whatsapp` shows what that costs to build. Until one exists for a
    # given app, the truthful thing is to say the keystrokes went out and the
    # result is unconfirmed, which is something the user can glance at their
    # screen and check.
    return outcome.unverified(
        "send_message",
        f"the message was typed into {app_name} blind - no confirmation is "
        f"available for this app, so it is NOT known to have been sent",
        platform=app_name, to=receiver,
    )

def _messaging_draft(service: str, receiver: str, message: str, route: str) -> str:
    from actions.app_automation import _telegram_draft, _whatsapp_draft

    params = {"receiver": receiver, "message_text": message, "route": route}
    if service == "WhatsApp":
        # A send request needs a fixed destination. The standalone app tool
        # can open a contact picker when the user asks to choose a recipient.
        params["phone"] = receiver
    draft = _whatsapp_draft if service == "WhatsApp" else _telegram_draft
    facts = {"platform": service, "to": receiver, "send_action": "not performed"}
    try:
        return draft(params)
    except ValueError as exc:
        return outcome.ask("send_message", str(exc), **facts)
    except subprocess.TimeoutExpired:
        return outcome.unverified("send_message", "The draft open request timed out. Check the app for the draft. Nothing was sent.", **facts)
    except (OSError, RuntimeError):
        return outcome.failed("send_message", "Could not open the draft. Nothing was sent.", **facts)


def _send_whatsapp(receiver: str, message: str, *, authority=None, cancellation=None) -> str:
    """Use an optional verified driver, with an exact draft as the fallback."""
    try:
        from plugins import _whatsapp_core as wa
        transport, _ = wa.get()
    except Exception as exc:
        print(f"[SendMessage] WhatsApp driver unavailable ({type(exc).__name__}).")
        transport = None

    # Driver setup may outlive the owner session or the original request.
    if authority is not None:
        authority.check(write=True, admin=True)
    if cancellation is not None:
        cancellation.check()
    if transport is None:
        return _messaging_draft("WhatsApp", receiver, message, "auto")

    facts = {"platform": "WhatsApp", "to": receiver}
    try:
        sent, failure = transport.send_message_to(receiver, message)
    except Exception as exc:
        print(f"[SendMessage] WhatsApp driver result unavailable ({type(exc).__name__}).")
        return outcome.unverified(
            "send_message", "The WhatsApp driver stopped before reporting a result. Check the conversation before retrying.", **facts
        )
    if sent is True:
        return outcome.done("send_message", verified=True, **facts)
    if sent is False:
        return outcome.failed("send_message", failure or "The verified WhatsApp driver did not send the message", **facts)
    return outcome.unverified(
        "send_message", "The WhatsApp driver reported an unknown result. Check the conversation before retrying.", **facts
    )


def _send_telegram(receiver: str, message: str, *, route: str = "auto") -> str:
    return _messaging_draft("Telegram", receiver, message, route)

def _send_signal(receiver: str, message: str) -> str:
    return _desktop_send("Signal", receiver, message)


def _send_discord(receiver: str, message: str) -> str:
    return _desktop_send("Discord", receiver, message)


def _send_instagram(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.instagram.com/direct/new/"):
        return outcome.failed(
            "send_message", "Instagram could not be opened in the browser, so "
            "nothing was sent", platform="Instagram", to=receiver)

    _paste_text(receiver)
    time.sleep(1.5)

    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")   
    time.sleep(0.4)

    for _ in range(4):
        pyautogui.press("tab")
        time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(2.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return outcome.unverified(
        "send_message",
        "the message was typed into Instagram in the browser blind - the page "
        "was never read back, so it is NOT known to have been sent",
        platform="Instagram", to=receiver)


def _send_messenger(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.messenger.com/"):
        return outcome.failed(
            "send_message", "Messenger could not be opened in the browser, so "
            "nothing was sent", platform="Messenger", to=receiver)


    _search_in_app(receiver)
    time.sleep(0.5)
    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(1.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return outcome.unverified(
        "send_message",
        "the message was typed into Messenger in the browser blind - the page "
        "was never read back, so it is NOT known to have been sent",
        platform="Messenger", to=receiver)

_APPLE_MESSAGES_PLATFORMS = {
    "apple messages": "iMessage",
    "imessage": "iMessage",
    "messages": "iMessage",
    "sms": "SMS",
    "text": "iMessage",
    "text message": "iMessage",
}
_PHONE = re.compile(r"\+[1-9][0-9]{7,14}")
_EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_MESSAGES_SCRIPT = """on run argv
    set transport to item 1 of argv
    set recipientHandle to item 2 of argv
    set messageBody to item 3 of argv
    with timeout of 20 seconds
        tell application id "com.apple.MobileSMS"
            if transport is "SMS" then
                set sendingAccounts to every account whose service type is SMS and enabled is true
            else
                set sendingAccounts to every account whose service type is iMessage and enabled is true
            end if
            if (count of sendingAccounts) is 0 then return "no_enabled_account"
            set destination to participant recipientHandle of (item 1 of sendingAccounts)
            if (handle of destination) is not recipientHandle then return "recipient_mismatch"
            send messageBody to destination
            return "submitted"
        end tell
    end timeout
end run"""


def _messages_recipient(receiver: str, service: str) -> str:
    # A formatted international number is normalized before the owner reviews
    # it. An exact address keeps sending independent of window focus or names.
    phone = re.sub(r"[ ().-]", "", receiver)
    if _PHONE.fullmatch(phone):
        return phone
    if service == "iMessage" and len(receiver) <= 254 and _EMAIL.fullmatch(receiver):
        return receiver
    recipient = "one international phone number starting with +" + (
        " or one Apple Account email address" if service == "iMessage" else ""
    )
    raise ValueError(f"Provide {recipient}")


def _send_apple_messages(receiver: str, message: str, *, service: str, cancellation=None) -> str:
    from core.sandbox import ExecutionCancelled, run

    facts = {"platform": service, "to": receiver}
    setup = ("enable Text Message Forwarding to this Mac on your iPhone"
             if service == "SMS" else "sign in to iMessage in the Messages app")
    try:
        result = run(
            ["/usr/bin/osascript", "-e", _MESSAGES_SCRIPT, "--", service, receiver, message],
            cwd=Path.home(), timeout=25, cancellation=cancellation,
        )
    except (subprocess.TimeoutExpired, ExecutionCancelled):
        return outcome.unverified(
            "send_message", "Messages did not confirm the request. Check the conversation before retrying", **facts,
        )
    except OSError:
        return outcome.failed("send_message", "Could not start macOS Messages automation", **facts)

    if "(-1743)" in result.stderr:
        return outcome.failed(
            "send_message", "Allow Zorvex to control Messages under System Settings > Privacy & Security > Automation",
            **facts,
        )
    if "(-1712)" in result.stderr:
        return outcome.unverified(
            "send_message", "Messages timed out. Check the conversation before retrying", **facts,
        )
    status = result.stdout.strip()
    if not result.returncode and status == "submitted":
        return outcome.unverified(
            "send_message", "Apple Messages accepted the send request. Check the conversation for delivery status",
            **facts,
        )
    if not result.returncode and status == "no_enabled_account":
        return outcome.failed("send_message", f"No enabled {service} account in Messages. To set it up, {setup}", **facts)
    if not result.returncode and status == "recipient_mismatch":
        return outcome.failed("send_message", "Messages resolved a different address. Verify the recipient and try again", **facts)
    return outcome.failed(
        "send_message", f"Messages reported a send error. Check the conversation and recipient, then {setup} if needed",
        **facts,
    )


_WHATSAPP_PLATFORMS = {"whatsapp", "wp", "wapp"}
_TELEGRAM_PLATFORMS = {"telegram", "tg"}
_NAMED_MESSAGING_ROUTES = {
    "whatsapp desktop": ("whatsapp", "native"),
    "whatsapp web": ("whatsapp", "web"),
    "telegram desktop": ("telegram", "native"),
    "telegram web": ("telegram", "web"),
}
_PLATFORM_MAP = [
    (_WHATSAPP_PLATFORMS,                      _send_whatsapp),
    (_TELEGRAM_PLATFORMS,                      _send_telegram),
    ({"instagram", "ig", "insta"},            _send_instagram),
    ({"signal"},                               _send_signal),
    ({"discord"},                              _send_discord),
    ({"messenger", "facebook", "fb"},         _send_messenger),
]


def _resolve_platform(platform_str: str, *, authority=None, cancellation=None):
    key = platform_str.casefold().strip()
    if service := _APPLE_MESSAGES_PLATFORMS.get(key):
        return partial(_send_apple_messages, service=service, cancellation=cancellation)
    if key in _WHATSAPP_PLATFORMS and (authority is not None or cancellation is not None):
        return partial(_send_whatsapp, authority=authority, cancellation=cancellation)
    for keywords, handler in _PLATFORM_MAP:
        # Alias matching must be exact: "signal" contains Instagram's "ig"
        # alias, so substring matching sent Signal requests to Instagram.
        if key in keywords:
            return handler
    return lambda r, m: _desktop_send(platform_str.strip().title(), r, m)


def _personal_message(channel, receiver, message, subject, route, player, authority, cancellation,
                      *, draft_only=False):
    from dataclasses import replace
    from core import confirm, personal_channels as channels
    from memory.credential_store import CredentialStoreError

    def require_owner():
        if authority is None:
            raise PermissionError("Owner authority is required for personal channels")
        authority.check(write=True, admin=True)
        if cancellation is not None:
            cancellation.check()

    require_owner()
    name = channels.NAMES[channel]
    if len(message) > 4000 or (channel == "telegram" and len(message.encode("utf-16-le", errors="surrogatepass")) // 2 > 4096):
        return outcome.ask("send_message", "Use a shorter message for this channel.")
    if not isinstance(subject, str) or len(subject) > 200 or any(ord(c) < 32 for c in subject):
        return outcome.ask("send_message", "Use a single-line subject up to 200 characters.")
    try:
        saved = channels.load(channel)
    except (CredentialStoreError, ValueError):
        return outcome.failed("send_message", "Open Personal channels to check this connection and unlock the macOS Keychain.")
    if receiver.casefold() in {"me", "myself"}:
        if saved is None:
            if player is not None and hasattr(player, "open_personal_channels"):
                player.open_personal_channels(channel)
            return outcome.ask("send_message", f"Set your {name} destination in Setup → Personal channels, then ask again.")
        target = saved
    else:
        if not channels.valid_email(receiver):
            return outcome.ask("send_message", "Provide a single email address or use me for your saved Gmail destination.")
        target = replace(saved, recipient=receiver) if saved else channels.Account(recipient=receiver)
    if channel == "gmail" and route == "native":
        return outcome.ask("send_message", "Choose auto to use the Gmail connection or web for Gmail compose.")
    if draft_only or not target.secret or route != "auto":
        require_owner()
        if channel == "gmail":
            return channels.gmail_draft(target.recipient, message, subject)
        if channel == "telegram" and target.recipient.isdecimal():
            return outcome.ask("send_message", "Bot chat IDs support direct sending. Choose auto, or give an @username or international phone for a draft.")
        return _messaging_draft(name, target.recipient, message, route)

    def before_send():
        require_owner()
        if channels.load(channel) != saved:
            raise ValueError("The channel settings changed. Review the updated account and request the send again.")

    def submit_reviewed():
        try:
            receipt = channels.submit(channel, target, message, subject, before_send)
        except channels.Unknown as exc:
            receipt = f"{exc} Check the conversation before retrying."
        except (channels.Rejected, ValueError, CredentialStoreError) as exc:
            receipt = str(exc)
        if player is not None and hasattr(player, "request_say"):
            try:
                player.request_say("Report this channel result in the user's language: " + receipt)
            except Exception:
                pass  # The confirmation log still records the provider's receipt.
        return receipt

    detail = [f"To: {target.recipient}", f"Via: {name}"]
    if target.sender:
        detail.append(f"From: {target.sender}")
    if channel == "gmail":
        detail.append(f"Subject: {subject}")
    detail.extend(("", message))
    review = confirm.request(
        key=f"personal-message-{channel}", title=f"Send via {name} to {target.recipient}?",
        detail="\n".join(detail), run=submit_reviewed,
    )
    return outcome.ask("send_message", review, platform=name)


def send_message(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
    authority=None,
    cancellation=None,
) -> str:
    params = parameters or {}
    receiver = params.get("receiver", "")
    message_text = params.get("message_text", "")
    platform = params.get("platform", "whatsapp")
    route = params.get("route", "auto")
    draft_only = params.get("draft_only", False)
    if type(draft_only) is not bool:
        return outcome.failed("send_message", "draft_only must be true or false")
    if not all(isinstance(field, str) for field in (receiver, message_text, platform, route)):
        return outcome.failed("send_message", "Recipient, message, platform, and route must be text")
    if "\x00" in message_text or any(char in receiver + platform for char in "\x00\r\n"):
        return outcome.failed("send_message", "Invalid characters in the recipient, platform, or message")
    receiver = receiver.strip()
    platform = platform.strip()
    route = route.strip().casefold()

    if not receiver:
        return outcome.failed("send_message", "no recipient was given")
    if not message_text.strip():
        return outcome.failed("send_message", "no message text was given",
                              to=receiver)
    key = platform.casefold()
    if route not in {"auto", "native", "web"}:
        return outcome.ask("send_message", "Choose auto, native, or web for route")
    if key in _NAMED_MESSAGING_ROUTES:
        key, named_route = _NAMED_MESSAGING_ROUTES[key]
        if route not in {"auto", named_route}:
            return outcome.ask("send_message", "The platform name and route name specify different clients. Choose one client.")
        route = named_route
    whatsapp_platform = key in _WHATSAPP_PLATFORMS
    telegram_platform = key in _TELEGRAM_PLATFORMS
    if draft_only and not whatsapp_platform:
        return outcome.ask("send_message", "Use draft_only for WhatsApp drafts.")
    if key == "gmail" or (receiver.casefold() in {"me", "myself"} and (whatsapp_platform or telegram_platform)):
        channel = "whatsapp" if whatsapp_platform else "telegram" if telegram_platform else "gmail"
        return _personal_message(channel, receiver, message_text, params.get("subject") or "Message from Zorvex",
                                 route, player, authority, cancellation, draft_only=draft_only)
    if route != "auto" and not (whatsapp_platform or telegram_platform):
        return outcome.ask("send_message", "Native and web route choices are available for WhatsApp and Telegram")
    native_service = _APPLE_MESSAGES_PLATFORMS.get(key)
    if native_service:
        if _get_os() != "mac":
            return outcome.failed("send_message", "Apple Messages requires macOS", platform=native_service)
        try:
            receiver = _messages_recipient(receiver, native_service)
        except ValueError as exc:
            return outcome.ask("send_message", str(exc), platform=native_service)
        platform = native_service

    whatsapp_draft_only = whatsapp_platform and (
        draft_only or route != "auto" or not installed("plugins._whatsapp_core"))
    if not (native_service or whatsapp_platform or telegram_platform or _PYAUTOGUI):
        return outcome.failed(
            "send_message",
            "PyAutoGUI is not installed, so the desktop cannot be driven - "
            "run: pip install pyautogui",
            to=receiver, platform=platform,
        )

    if authority is None:
        raise PermissionError("Owner authority is required to use the messaging action")
    authority.check(write=True, admin=True)
    if cancellation is not None:
        cancellation.check()
    if telegram_platform or whatsapp_draft_only:
        service = "Telegram" if telegram_platform else "WhatsApp"
        return _messaging_draft(service, receiver, message_text, route)

    print(f"[SendMessage] 📨 {platform} → {receiver}")
    if player:
        player.write_log(f"[msg] {platform} → {receiver}")   # the message itself IS the news

    def start_send():
        # Approval can arrive after the session has been revoked or the task
        # cancelled. The UI button authorizes only this action, not an expired
        # owner session.
        authority.check(write=True, admin=True)
        if cancellation is not None:
            cancellation.check()
        threading.Thread(
            target=_send_and_report,
            args=(player, platform, receiver, message_text, authority, cancellation),
            daemon=True, name="send-message",
        ).start()
        return outcome.started("send_message", platform=platform, to=receiver)

    # External messages are irreversible. The owner sees the exact destination
    # and text before sending; model-supplied parameters alone are not approval.
    from core import confirm
    if confirm.pending_title():
        return outcome.ask("send_message", "Answer the confirmation already on screen first",
                           platform=platform, to=receiver)
    return confirm.request(
        key=f"send-message-{platform.casefold()}-{receiver.casefold()}",
        title=f"Send message to {receiver} via {platform}?",
        detail=f"To: {receiver}\nPlatform: {platform}\n\nMessage:\n{message_text}",
        run=start_send,
    )


def _send_and_report(player, platform: str, receiver: str,
                     message_text: str, authority=None, cancellation=None) -> None:
    """Do the sending, then say what actually happened — including when it did
    not happen, and including when nobody can tell.

    Every path here reports. A tool that says `started` and then goes quiet on
    failure has only moved the false success one step later, which is the whole
    thing this rewrite exists to stop.
    """
    try:
        if authority is None:
            raise PermissionError("Owner authority is required to send a message")
        authority.check(write=True, admin=True)
        if cancellation is not None:
            cancellation.check()
        send = _resolve_platform(platform, authority=authority, cancellation=cancellation)
        result = send(receiver, message_text)
    except Exception as exc:
        print(f"[SendMessage] {type(exc).__name__}: {exc}")
        result = outcome.failed("send_message", f"it failed: {exc}",
                                to=receiver, platform=platform)

    # A prefix test on a fixed vocabulary, not a search for the word "sent".
    # The old check was `"sent" in text and "not sent" not in text`, which is
    # one careless rewording away from putting a tick next to a message that
    # never went.
    verified = result.startswith(f"status={outcome.DONE} ")

    # The full status line goes to the TERMINAL, where a developer reads it.
    # The activity log beside the assistant's own sentences is for the
    # conversation and for things that went wrong — a line reading
    # `status=done action=send_message verified=true` there is machinery
    # showing through, and it was reported as exactly that.
    print(f"[SendMessage] {'✅' if verified else '⚠️'} {result[:160]}")
    if player and outcome.is_problem(result):
        if platform in ("iMessage", "SMS"):
            player.write_log(f"[msg] Delivery to {receiver} is unconfirmed. Check Apple Messages.")
        else:
            player.write_log(f"[msg] Could not confirm the message to {receiver}. See the terminal.")

    if verified:
        # It went, and the user asked for it to go. Announcing a success they
        # already expect is noise — the log and the panel carry the record.
        return

    if player and hasattr(player, "request_say"):
        try:
            player.request_say(
                "Tell the user, in one or two short sentences in their own "
                "language, exactly what this says happened — and if it says "
                "the message was not sent or not confirmed, say that plainly "
                "rather than claiming it was sent: " + result
            )
        except Exception:
            pass


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "send_message",
    "description": (
        "Send a text using Apple Messages on macOS (iMessage or SMS), or the named messaging app. "
        "Use iMessage for a generic text request on macOS and SMS when SMS is requested. "
        "For iMessage use an exact international phone number or Apple Account email, "
        "and for SMS use an exact international phone number. Ask if the address is missing. "
        "Apple Messages sends only after the owner reviews the recipient and content. "
        "A Messages submission is not a delivery receipt. "
        "For requests to message the owner via WhatsApp, Telegram or Gmail, use receiver=me. "
        "Personal channels resolve in the app and support reviewed direct submissions or drafts. "
        "For other recipients Telegram opens a draft for an exact @username or +international phone number. "
        "For WhatsApp requests to type, fill, or prepare a draft, set draft_only=true. "
        "A WhatsApp draft uses an exact +international phone number or the owner's saved destination. "
        "Use the requested route. The user reviews and sends any draft. "
        "When send_action is 'not performed', report the draft outcome and that no message was sent. "
        "Other fallback UI paths may be unverified. "
        "Set platform and write message_text in the USER'S OWN LANGUAGE, exactly "
        "what they asked to be said. "
        "Sends run in the background after confirmation. On status=started, say the send is in progress. "
        "On status=done, report that the driver confirmed the send. On status=unverified, say what "
        "the app reported and that delivery is unconfirmed. On status=failed, report the error."
    ),
    "tier": "core",
    "brief": (
        "Send a text using the requested app and exact recipient. Use iMessage for a generic Mac text. "
        "Use draft_only=true when asked to type or prepare WhatsApp text. For WhatsApp, Telegram or Gmail to the owner "
        "use receiver=me with the named platform. Preserve the user's wording, "
        "ask the user to review drafts, and report only the state the tool returns."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "receiver": {
                "type": "STRING",
                "description": "Use me for the saved owner destination on WhatsApp, Telegram or Gmail. Exact address for Apple Messages. For Telegram use @username or +international phone. For a WhatsApp draft use +international phone. Otherwise use the recipient contact name."
            },
            "message_text": {
                "type": "STRING",
                "description": "The message to send"
            },
            "platform": {
                "type": "STRING",
                "description": "Messaging platform, for example iMessage, SMS, WhatsApp, Telegram, or Gmail"
            },
            "draft_only": {
                "type": "BOOLEAN",
                "description": "For WhatsApp, open a draft for review even when direct sending is configured."
            },
            "subject": {
                "type": "STRING",
                "description": "Optional single-line Gmail subject."
            },
            "route": {
                "type": "STRING",
                "enum": ["auto", "native", "web"],
                "description": "Auto uses the saved direct connection when available. Web and native request drafts. Gmail supports auto and web."
            }
        },
        "required": [
            "receiver",
            "message_text",
            "platform"
        ]
    },
    "handler": send_message,
}
