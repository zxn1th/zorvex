"""Native Apple Mail adapter. All calls require a reviewed runtime step.
AppleScript values travel as argv, never interpolated source. No credentials stored.
"""
import asyncio
import platform
from pathlib import Path

_SCRIPT = '''on run argv
set operation to item 1 of argv
if operation is "inbox" then
    tell application "Mail"
        set output to ""
        set messagesToRead to messages of inbox
        set countToRead to count of messagesToRead
        if countToRead > 10 then set countToRead to 10
        repeat with i from 1 to countToRead
            set m to item i of messagesToRead
            set output to output & "ID: " & (id of m as text) & " | From: " & sender of m & " | Subject: " & subject of m & linefeed
        end repeat
        return output
    end tell
else
    set recipientAddress to item 2 of argv
    set messageSubject to item 3 of argv
    set messageBody to item 4 of argv
    tell application "Mail"
        set m to make new outgoing message with properties {subject:messageSubject, content:messageBody, visible:true}
        tell m to make new to recipient at end of to recipients with properties {address:recipientAddress}
        if operation is "send" then
            send m
            return "Mail accepted the send request; delivery is unverified."
        end if
        return "Mail created an outgoing compose window; nothing was sent."
    end tell
end if
end run'''


async def mail(inputs, authority, cancellation=None):
    from core.sandbox import arun
    authority.check(write=True, admin=True)
    if platform.system() != 'Darwin': raise RuntimeError('Apple Mail requires macOS')
    operation = inputs['operation']
    if operation not in ('inbox','draft','send'): raise ValueError('Unknown Mail operation')
    recipient, subject, body = (inputs.get(k, '') for k in ('recipient','subject','body'))
    if operation != 'inbox' and (not recipient or '@' not in recipient or any(c in recipient for c in '\r\n\x00')):
        raise ValueError('One explicit email address is required')
    if any('\x00' in value for value in (subject,body)): raise ValueError('Invalid mail content')
    authority.check(write=True, admin=True)
    result = await arun(['/usr/bin/osascript','-e',_SCRIPT,operation,recipient,subject,body],
                        cwd=Path.home(), timeout=30, cancellation=cancellation)
    authority.check(write=True, admin=True)
    if result.returncode: raise RuntimeError('Mail automation failed; check macOS Automation permission and Mail account setup')
    return {'status':'observed' if operation=='inbox' else 'unverified',
            'text':result.stdout.decode('utf-8',errors='replace')[:16000], 'delivery_verified':False}


def mail_tool():
    from core.intelligence.tools import Tool
    from pathlib import Path
    return Tool('apple_mail', 'Apple Mail: inbox reads up to 10 message headers; draft opens a compose window; send submits an email. Requires approval of exact arguments. Sending does not prove delivery.',
                {'type':'object','properties':{'operation':{'type':'string','enum':['inbox','draft','send']},
                 'recipient':{'type':'string'},'subject':{'type':'string'},'body':{'type':'string'}},'required':['operation']},
                mail, approval=True, verify=lambda inputs,result: inputs['operation']=='inbox' and result.get('status')=='observed',
                unavailable=lambda: None if platform.system()=='Darwin' and Path('/System/Applications/Mail.app').is_dir() else 'Apple Mail is not installed on this platform',adapter='native_mail')


async def whatsapp_draft(inputs, authority, cancellation=None):
    from core.sandbox import arun
    from urllib.parse import urlencode
    import re
    authority.check(write=True,admin=True)
    if platform.system()!='Darwin': raise RuntimeError('This desktop adapter requires macOS')
    phone=inputs['phone'];text=inputs['text']
    if not re.fullmatch(r'\+[1-9][0-9]{7,14}',phone): raise ValueError('Full international phone number required')
    if not text or len(text)>4000 or '\x00' in text: raise ValueError('Invalid WhatsApp draft')
    url='whatsapp://send?'+urlencode({'phone':phone[1:],'text':text})
    result=await arun(['/usr/bin/open','-a','WhatsApp',url],cwd=Path.home(),timeout=30,cancellation=cancellation)
    authority.check(write=True,admin=True)
    if result.returncode: raise RuntimeError('WhatsApp desktop could not open the draft')
    return {'status':'unverified','sent':False,'detail':'Draft open request accepted. Review recipient and content in WhatsApp; press Send yourself.'}


def whatsapp_tool():
    from core.intelligence.tools import Tool
    from pathlib import Path
    return Tool('whatsapp_desktop_draft','Open an exact recipient and message draft in WhatsApp desktop. Requires an international phone number. Does not send or verify delivery.',
                {'type':'object','properties':{'phone':{'type':'string'},'text':{'type':'string'}},'required':['phone','text']},
                whatsapp_draft,approval=True,adapter='native_whatsapp_draft',
                unavailable=lambda: None if platform.system()=='Darwin' and any(p.is_dir() for p in (Path('/Applications/WhatsApp.app'),Path.home()/'Applications/WhatsApp.app')) else 'WhatsApp desktop is not installed on this platform')
