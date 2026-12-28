# App automation on macOS

Zorvex exposes an `app_automation` action for app discovery, safe message
drafts, and recurring Apple Shortcuts. It complements the existing
`desktop_accessibility` and `browser_control` actions, which drive controls in
native apps and browsers on demand.

## Discover installed apps

Ask Zorvex to inventory apps. It reads app bundle metadata from
`/Applications`, `~/Applications`, and `/System/Applications` on request.
The inventory identifies Safari and Chrome web-app wrappers by bundle ID.

## Open WhatsApp, Telegram, Discord, and Slack

`service_status` checks for registered desktop clients and lists their official
web apps. For example, ask “Is Telegram available on this Mac?” or “Open
WhatsApp in my browser.” `open_service` prefers the desktop app when no route
is specified. Choose `native` for the registered Mac app or `web` for the
default browser. The `open_app` action also accepts those routes or names like
`WhatsApp Web` and `Telegram Desktop`. Sign in to each service in its own app. Account sign-in is
reported as unknown. [WhatsApp Web](https://web.whatsapp.com/) · [Telegram apps](https://telegram.org/apps) · [Discord](https://discord.com/) · [Slack](https://app.slack.com/)

For on-demand work, installed apps and Safari/Chrome app wrappers use
`desktop_accessibility`: list the running apps, focus the observed PID, inspect
controls, then act on a fresh observed control. Sites open in a browser tab use
`browser_control`. Zorvex can discover any installed app, but apps without a
dedicated service API depend on their accessible UI or a Shortcut you have
created for them.

Native UI control requires Accessibility permission for the app running
Zorvex. Check `desktop_accessibility status` in Zorvex, then enable the app
running Zorvex in **System Settings → Privacy & Security → Accessibility** and
restart it.

## Mail, WhatsApp, and Telegram drafts

- `mail_draft` requests a compose window in the default email app.
- For WhatsApp, ask Zorvex to type a draft and give the exact international
  `+phone` number, or say “to me” to use the number saved in Personal channels.
  Auto prefers WhatsApp Desktop and falls back to Click to Chat in the browser
  when the desktop route is unavailable. Ask for WhatsApp Web to use the
  browser directly. To pick the recipient yourself, ask for the WhatsApp
  contact picker with your draft. [WhatsApp Click to Chat](https://faq.whatsapp.com/5913398998672934/)
- `telegram_draft` prepares text for the exact `@username` or international
  `+phone` you supply. It prefers the desktop app. The `web` route opens a
  Telegram link in the browser, where Telegram may offer to open the desktop
  client. [Telegram links](https://core.telegram.org/api/links)

Draft links work without Accessibility permission. Check the recipient and
content in the app, then press Send yourself.

## Texts through Apple Messages

Ask Zorvex to send an iMessage to an international phone number or Apple
Account email address, or send an SMS to an international phone number. Review
the recipient and message in Zorvex and confirm. macOS may ask for permission
to control Messages. Allow it under **System Settings → Privacy & Security →
Automation**. Sign in to Messages, and set up Text Message Forwarding on your
iPhone for SMS. Apple Messages accepts the send request. Check the conversation
for delivery status. [Set up Messages on Mac](https://support.apple.com/guide/messages/set-up-messages-ichte16154fb/mac)

## Recurring app routines

Use Apple Shortcuts to define the actions for a routine, then ask Zorvex to
schedule that existing Shortcut. `shortcuts_list` returns names and stable
identifiers. `schedule_shortcut` accepts the identifier and a local time with a
`daily`, `weekdays`, or `weekly` cadence. Schedules are registered as per-user
`launchd` agents and survive Zorvex restarts. Use `list_schedules` and
`cancel_schedule` to manage them.

Running a Shortcut immediately or registering a recurring Shortcut opens the
owner confirmation banner in Zorvex. The routine and schedule are frozen while
that review is pending, and Zorvex rechecks the owner's session before starting.
The model's `confirm=true` flag cannot approve either operation. With no active
confirmation interface, neither operation runs.

Zorvex does not invent or create a Shortcut from an app name. The user must
specify the exact Shortcut and cadence before a recurring job is installed.
Shortcut contents can send messages or change data, so only schedule the routine
the user named. Jobs run in the logged-in user session; if the Mac sleeps, a
calendar job can run when it wakes, while a powered-off Mac waits until its next
scheduled occurrence. See [Apple's launchd scheduling guide](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html).
