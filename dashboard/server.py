"""Zorvex owner-authenticated companion. Production requires TLS; explicit
loopback development mode permits HTTP. No automatic firewall changes.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import secrets
import socket
import string
import tempfile
import threading
import time
from pathlib import Path

_DEPS_OK = False
_UPLOAD_OK = False
asyncio = None
FastAPI = WebSocket = WebSocketDisconnect = Request = None
HTMLResponse = JSONResponse = FileResponse = None
UploadFile = FastAPIFile = uvicorn = None


def _load_web_dependencies() -> bool:
    """Load the optional web stack only when a dashboard instance is requested."""
    global _DEPS_OK, _UPLOAD_OK, asyncio, FastAPI, WebSocket, WebSocketDisconnect, Request
    global HTMLResponse, JSONResponse, FileResponse, UploadFile, FastAPIFile, uvicorn
    if asyncio is None:
        import asyncio as _asyncio
        asyncio = _asyncio
    if _DEPS_OK:
        return True
    try:
        from fastapi import FastAPI as _FastAPI, WebSocket as _WebSocket
        from fastapi import WebSocketDisconnect as _WebSocketDisconnect, Request as _Request
        from fastapi.responses import (HTMLResponse as _HTMLResponse,
                                       JSONResponse as _JSONResponse,
                                       FileResponse as _FileResponse)
        import uvicorn as _uvicorn
    except ImportError:
        return False
    FastAPI, WebSocket, WebSocketDisconnect, Request = (
        _FastAPI, _WebSocket, _WebSocketDisconnect, _Request)
    HTMLResponse, JSONResponse, FileResponse = (
        _HTMLResponse, _JSONResponse, _FileResponse)
    uvicorn = _uvicorn
    _DEPS_OK = True
    try:
        from fastapi import UploadFile as _UploadFile, File as _FastAPIFile
        UploadFile, FastAPIFile = _UploadFile, _FastAPIFile
        _UPLOAD_OK = True
    except Exception:
        _UPLOAD_OK = False
    return True

BASE_DIR    = Path(__file__).resolve().parent.parent
STATIC_DIR  = Path(__file__).parent / "static"
# The port people TYPE, and the port the app actually runs on.
#
# They are not the same, and that is the fix for the most confusing failure
# this dashboard had. A bare `192.168.1.108:8000` typed into a phone browser is
# tried over HTTP; against a TLS listener that means the connection is accepted,
# found to carry no handshake, and closed — which Chrome reports as "refused to
# connect". The server is running perfectly and the user is told it is off.
#
# So the port people reach for answers in the protocol they reach for it with,
# and sends them one hop to the secure one. The QR code carries the secure URL
# directly, so it never takes the hop.
PORT        = 8000      # HTTP, redirects to SECURE_PORT
SECURE_PORT = 8001      # HTTPS, the dashboard itself
MAX_UPLOAD_MB = 500


def _make_uploads_dir() -> Path:
    """Return (and create) the cross-platform uploads folder."""
    for candidate in [
        Path.home() / "Downloads" / "Zorvex Uploads",
        Path.home() / "Documents" / "Zorvex Uploads",
        BASE_DIR / "uploads",
    ]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            pass
    return BASE_DIR / "uploads"


UPLOADS_DIR = None

def _get_gemini_key() -> str | None:
    from memory.config_manager import get_gemini_key
    return get_gemini_key()

_KEY_CHARS = [c for c in (string.ascii_uppercase + string.digits)
              if c not in ('O', 'I', 'L', '0', '1')]

# ── AES-256-CBC ───────────────────────────────────────────────────────────────
_AES_SALT = b'ZORVEX-DASHBOARD-v1'


# Rounds for the pairing key -> AES key derivation.
#
# WHY THIS IS NOT ONE ROUND OF SHA-256, WHICH IS WHAT IT WAS
#     The pairing key is short because a person has to read it off a screen and
#     type it into a phone. Eight characters from a 31-letter alphabet is about
#     forty bits — fine against someone guessing at the login endpoint, which
#     is rate limited below, and NOT fine against someone who captured one
#     encrypted command and can guess offline as fast as their GPU allows.
#
#     At one round of SHA-256 that offline search is seconds. PBKDF2 at 200k
#     rounds makes each guess about five orders of magnitude more expensive
#     while costing this server ~80 ms once per session, at pairing time, where
#     nobody is waiting on a millisecond.
_KDF_ROUNDS = 200_000


def _derive_key(session_key: str) -> bytes:
    """Pairing key → 32-byte AES-256 key, deliberately slowly. See _KDF_ROUNDS."""
    return hashlib.pbkdf2_hmac(
        "sha256", session_key.encode("utf-8"), _AES_SALT, _KDF_ROUNDS, dklen=32
    )


def _decrypt(aes_key: bytes, enc_b64: str) -> str:
    """Decrypt base64(nonce[12] ‖ ciphertext‖tag) with AES-256-GCM.

    GCM RATHER THAN THE CBC THIS REPLACES
        CBC has no authentication. It hides a message and does nothing to stop
        one being CHANGED: an attacker on the same network can flip bits in the
        ciphertext and the server decrypts whatever falls out, with no way to
        tell. For a channel whose whole purpose is carrying commands to an
        assistant that opens applications and sends messages, "the text was
        secret" is the smaller half of what matters — "the text is the one that
        was sent" is the other half, and CBC never provided it.

        GCM authenticates as it decrypts. A single altered byte raises
        InvalidTag and the request is refused rather than obeyed.

    The old CBC path is not kept as a fallback on purpose. An attacker who can
    choose which format the server accepts can simply choose the weak one, and
    a downgrade left available is a downgrade that will be used.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = base64.b64decode(enc_b64)
    if len(raw) < 13:
        raise ValueError("ciphertext too short to contain a nonce")
    nonce, payload = raw[:12], raw[12:]
    return AESGCM(aes_key).decrypt(nonce, payload, None).decode("utf-8")


_BLOCK_CACHE = None


def blocking_firewall_rules() -> list:
    """Inbound Windows BLOCK rules aimed at the interpreter running this app.

    Public, read-only and never elevated, so the interface can warn about the
    one failure that is invisible from inside the app: a block rule overrides
    every allow rule, so the server listens correctly and the phone still
    cannot reach it. Empty on every other platform and whenever nothing is
    blocked.

    -> [(rule name, program path), ...]
    """
    import sys
    if sys.platform != "win32":
        return []

    # Cached for the process. Reading every inbound rule costs about a second,
    # and this is called from the Qt thread when the Remote Control panel
    # opens — a second of frozen interface every time, for an answer that only
    # changes when somebody edits their firewall.
    global _BLOCK_CACHE
    if _BLOCK_CACHE is not None:
        return _BLOCK_CACHE
    import os
    import subprocess

    py_exe = sys.executable
    sibling = os.path.join(
        os.path.dirname(py_exe),
        "pythonw.exe" if py_exe.lower().endswith("python.exe") else "python.exe")
    wanted = {py_exe.lower()}
    if os.path.exists(sibling):
        wanted.add(sibling.lower())

    found: list = []
    try:
        r = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             "name=all", "dir=in", "verbose"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20,
        )
        name = program = None
        for line in r.stdout.splitlines():
            if line.startswith("Rule Name:"):
                name = line.split(":", 1)[1].strip()
                program = None
            elif line.startswith("Program:"):
                program = line.split(":", 1)[1].strip().lower()
            elif line.startswith("Action:"):
                if (name and program and program in wanted
                        and line.split(":", 1)[1].strip().lower() == "block"
                        and (name, program) not in found):
                    found.append((name, program))
    except Exception as exc:
        print(f"[Dashboard] could not read the firewall rules: {exc}")
    _BLOCK_CACHE = found
    return found


def _ensure_network_access(*ports: int) -> None:
    """Cross-platform, best-effort: open port in the OS firewall for LAN access.

    Runs in a background thread — never blocks uvicorn startup.

    Windows : writes a .bat file, runs it elevated via Windows ShellExecuteW
              (native UAC dialog, guaranteed to appear). One-time setup.
    macOS   : osascript admin dialog if the Application Firewall is on.
    Linux   : pkexec GUI → sudo -n → prints manual command as fallback.
    """
    import sys, subprocess, os, tempfile, threading

    # ── Windows ──────────────────────────────────────────────────────────────
    if sys.platform == "win32":
        import ctypes, time

        # Every port in one pass. Called once per port, this asked for
        # elevation once per port — two UAC dialogs for one dashboard, and two
        # racing .bat files whose output interleaved into contradictory
        # messages on the console.
        port_rules = {pt: f"Zorvex Dashboard Port {pt}" for pt in ports}
        prog_rule  = "Zorvex Dashboard Python"

        # BOTH interpreters, because the app runs under either one.
        #
        # THIS IS THE BUG THAT MADE THE PHONE UNREACHABLE FROM THE SHORTCUT.
        #     Started from an editor the app runs under `python.exe`. The
        #     desktop shortcut targets `pythonw.exe`, so that there is no
        #     console window — a different executable, and Windows Firewall
        #     rules are per-executable. Allowing one said nothing about the
        #     other, and the symptom was a dashboard that worked when launched
        #     one way and "refused to connect" when launched the other, on the
        #     same machine and the same network.
        py_exe = sys.executable
        _sibling = os.path.join(os.path.dirname(py_exe),
                                "pythonw.exe" if py_exe.lower().endswith("python.exe")
                                else "python.exe")
        py_exes = [py_exe] + ([_sibling] if os.path.exists(_sibling) else [])

        def _netsh_rule_exists(name: str) -> bool:
            try:
                r = subprocess.run(
                    ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                )
                return r.returncode == 0 and "No rules match" not in r.stdout
            except Exception:
                return False

        def _network_is_public() -> bool:
            try:
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "(Get-NetConnectionProfile | "
                     "Where-Object {$_.NetworkCategory -eq 'Public'} | "
                     "Measure-Object).Count"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                )
                return r.stdout.strip() not in ("", "0")
            except Exception:
                return False

        # One implementation, at module scope — see blocking_firewall_rules().
        # There were briefly two, and they disagreed about their return type,
        # which surfaced as 'too many values to unpack' in the error path.
        blocked      = blocking_firewall_rules()
        missing_ports = [pt for pt, nm in port_rules.items()
                         if not _netsh_rule_exists(nm)]
        need_prog    = not _netsh_rule_exists(prog_rule)
        need_private = _network_is_public()

        if blocked:
            print(f"[Dashboard] Windows is BLOCKING inbound connections to "
                  f"{', '.join(sorted(set(os.path.basename(e) for e in py_exes)))} "
                  f"({len(blocked)} block rule(s)). Your phone cannot reach the "
                  f"dashboard until those are removed — asking for permission "
                  f"to do that now.")

        if not missing_ports and not need_prog and not need_private and not blocked:
            return  # already fully configured

        # Build a .bat file — netsh + powershell, runs fast when elevated
        bat_lines = ["@echo off"]
        if need_private:
            bat_lines.append(
                'powershell -NoProfile -NonInteractive -Command "'
                'Get-NetConnectionProfile | '
                "Where-Object {$_.NetworkCategory -eq 'Public'} | "
                'Set-NetConnectionProfile -NetworkCategory Private"'
            )
        for pt in missing_ports:
            bat_lines.append(
                f'netsh advfirewall firewall add rule '
                f'name="{port_rules[pt]}" protocol=TCP dir=in '
                f'localport={pt} action=allow'
            )
        # Remove the blocks FIRST. Adding an allow rule beside a block rule
        # changes nothing at all — Windows resolves the conflict in the block's
        # favour — so this is the line that actually fixes the connection.
        for rule_name in blocked:
            bat_lines.append(
                f'netsh advfirewall firewall delete rule '
                f'name="{rule_name}" dir=in'
            )

        if need_prog or blocked:
            # One allow rule per interpreter. `add rule` with an existing name
            # appends rather than replacing, so deleting first keeps this from
            # accumulating a new copy on every launch.
            bat_lines.append(
                f'netsh advfirewall firewall delete rule name="{prog_rule}" dir=in'
            )
            for exe in py_exes:
                bat_lines.append(
                    f'netsh advfirewall firewall add rule '
                    f'name="{prog_rule}" dir=in action=allow '
                    f'program="{exe}" enable=yes'
                )

        # Say what will be attempted, so a UAC prompt nobody expected has a
        # reason attached to it in the terminal.
        if blocked:
            print("[Dashboard] The Windows prompt about to appear is Zorvex "
                  "removing those block rules. Declining it leaves the phone "
                  "dashboard unreachable, and nothing else is affected.")

        bat_body = "\r\n".join(bat_lines) + "\r\n"
        fd, bat_path = tempfile.mkstemp(suffix=".bat", prefix="zorvex_fw_")
        try:
            os.write(fd, bat_body.encode("mbcs"))   # Windows cmd.exe expects ANSI
            os.close(fd)
        except Exception:
            try:
                os.close(fd)
            except Exception:
                pass
            return

        # ── Try running directly (succeeds when already admin) ────────────────
        try:
            r = subprocess.run(
                [bat_path], capture_output=True, timeout=8, shell=True
            )
            if r.returncode == 0:
                print(f"[Dashboard] Firewall configured for {', '.join(str(pt) for pt in ports)}.")
                try:
                    os.unlink(bat_path)
                except Exception:
                    pass
                return
        except Exception:
            pass

        # ── ShellExecuteW: native UAC elevation (most reliable on Windows) ────
        # ShellExecuteW with verb "runas" always shows the UAC dialog regardless
        # of UAC level settings. Non-blocking — uvicorn is already running.
        print("[Dashboard] One-time network setup required.")
        print("[Dashboard] >>> A Windows security dialog will appear — click 'Yes' <<<")
        try:
            ret = ctypes.windll.shell32.ShellExecuteW(
                None,       # hwnd  (no parent window)
                "runas",    # verb  (request elevation)
                bat_path,   # file  (our .bat)
                None,       # params
                None,       # working dir
                0,          # SW_HIDE (run without a visible cmd window)
            )
            if int(ret) > 32:
                # ShellExecuteW returns immediately; bat finishes in ~1 second.
                # Sleep briefly so the rules are in place before the first retry.
                time.sleep(2)
                # CHECK, DO NOT ASSUME. ShellExecuteW succeeding means the
                # dialog was accepted, not that netsh did what was asked — and
                # the whole point of this release is not to report an outcome
                # nobody looked at.
                still = blocking_firewall_rules()
                if still:
                    print("[Dashboard] ⚠️  Windows is STILL blocking inbound "
                          "connections to this interpreter.")
                    print("[Dashboard] ⚠️  Remove these by hand in Windows "
                          "Defender Firewall > Inbound Rules: "
                          + ", ".join(sorted({n for n, _ in still})))
                else:
                    print(f"[Dashboard] Network setup complete — "
                          f"{', '.join(str(pt) for pt in ports)} open.")
                    print("[Dashboard] Refresh your phone browser to connect.")
            else:
                print("[Dashboard] Setup was not allowed.")
                if blocked:
                    print("[Dashboard] Your phone CANNOT reach the dashboard "
                          "until this is done: Windows has block rules for "
                          + ", ".join(sorted({n for n, _ in blocked}))
                          + " which override every allow rule.")
                    print("[Dashboard] Either restart Zorvex and accept the "
                          "prompt, or delete those rules in Windows Defender "
                          "Firewall > Inbound Rules.")
                else:
                    print("[Dashboard] Phone connections may fail until Zorvex "
                          "is run as Administrator.")
        except Exception as e:
            print(f"[Dashboard] Firewall setup error: {e}")
        finally:
            # Cleanup after the bat has had time to run
            def _cleanup(path: str) -> None:
                time.sleep(5)
                try:
                    os.unlink(path)
                except Exception:
                    pass
            threading.Thread(target=_cleanup, args=(bat_path,), daemon=True).start()
        return

    # ── macOS ─────────────────────────────────────────────────────────────────
    if sys.platform == "darwin":
        fw_ctl = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        try:
            r = subprocess.run(
                [fw_ctl, "--getglobalstate"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if "disabled" in r.stdout.lower():
                return  # firewall off — nothing to do

            py = sys.executable
            listed = subprocess.run(
                [fw_ctl, "--listapps"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if py in listed.stdout:
                return  # already allowed

            print("[Dashboard] One-time network setup — enter your password in the macOS dialog.")
            subprocess.run(
                ["osascript", "-e",
                 f'do shell script "{fw_ctl} --add {py} && {fw_ctl} --unblockapp {py}"'
                 f' with administrator privileges'],
                timeout=60,
            )
        except Exception:
            pass  # macOS firewall is off by default — silent failure is fine
        return

    # ── Linux ─────────────────────────────────────────────────────────────────
    def _privileged(cmd: list[str]) -> bool:
        for prefix in (["pkexec"], ["sudo", "-n"]):
            try:
                r = subprocess.run(prefix + cmd, capture_output=True, timeout=30)
                if r.returncode == 0:
                    return True
            except Exception:
                pass
        return False

    try:  # ufw
        r = subprocess.run(["ufw", "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        if "active" in r.stdout.lower():
            for port in ports:
                if _privileged(["ufw", "allow", f"{port}/tcp"]):
                    print(f"[Dashboard] ufw: port {port} allowed.")
                else:
                    print(f"[Dashboard] Run manually:  sudo ufw allow {port}/tcp")
            return
    except FileNotFoundError:
        pass

    try:  # firewalld
        r = subprocess.run(
            ["firewall-cmd", "--state"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        if "running" in r.stdout.lower():
            for port in ports:
                ok = (_privileged(["firewall-cmd", "--add-port", f"{port}/tcp", "--permanent"])
                      and _privileged(["firewall-cmd", "--reload"]))
                if ok:
                    print(f"[Dashboard] firewalld: port {port} allowed.")
                else:
                    print(f"[Dashboard] Run manually:  sudo firewall-cmd --add-port={port}/tcp --permanent && sudo firewall-cmd --reload")
            return
    except FileNotFoundError:
        pass

    try:  # iptables (not persistent but works until reboot)
        r = subprocess.run(["iptables", "-L", "INPUT", "-n"], capture_output=True, timeout=5)
        if r.returncode == 0:
            for port in ports:
                if _privileged(["iptables", "-A", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"]):
                    print(f"[Dashboard] iptables: port {port} opened.")
                else:
                    print(f"[Dashboard] Run manually:  sudo iptables -A INPUT -p tcp --dport {port} -j ACCEPT")
    except FileNotFoundError:
        pass  # no iptables means firewall is probably off — nothing to do




# ── helpers ───────────────────────────────────────────────────────────────────

def _local_ip() -> str:
    """Return the best LAN-facing IPv4 address, no internet required."""
    # Method 1: route trick (fast, works when internet is available)
    for probe in ("8.8.8.8", "1.1.1.1", "192.168.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.5)
                s.connect((probe, 80))
                ip = s.getsockname()[0]
            if not ip.startswith("127."):
                return ip
        except Exception:
            pass

    # Method 2: hostname resolution (works offline on most systems)
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass

    # Method 3: enumerate all interfaces (fully offline, no external deps)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass

    return "127.0.0.1"


def _ensure_certs() -> bool:
    """
    Make sure config/certs holds a TLS key pair, generating a self-signed one the
    first time the dashboard runs.

    The pair is deliberately NOT shipped in the repository. A private key that
    every user downloads is the same as having no private key at all: anyone can
    present a certificate that matches it. Generating locally gives each install
    its own key, costs about a second, and happens exactly once.

    Returns True when a usable pair exists afterwards. Production never falls
    back to plain HTTP if the key pair cannot be prepared.
    """
    certs = BASE_DIR / "config" / "certs"
    key_p = certs / "zorvex.key"
    crt_p = certs / "zorvex.crt"
    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        print("[Dashboard] cryptography is required to create the production TLS certificate.")
        print("[Dashboard] Install it with:  pip install cryptography")
        return False

    try:
        certs.mkdir(parents=True, exist_ok=True, mode=0o700)
        if certs.parent.is_symlink():
            raise RuntimeError("config directory must not be a symlink")
        os.chmod(certs.parent, 0o700)
        if certs.is_symlink():
            raise RuntimeError("TLS certificate directory must not be a symlink")
        os.chmod(certs, 0o700)

        required_ips = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}
        required_dns = {"localhost"}
        from security import deployment
        _, bind_host = deployment()
        if bind_host not in ("0.0.0.0", "::"):
            try:
                required_ips.add(ipaddress.ip_address(bind_host))
            except ValueError:
                required_dns.add(bind_host)
        try:
            for entry in socket.getaddrinfo(socket.gethostname(), None):
                candidate = ipaddress.ip_address(entry[4][0].split("%", 1)[0])
                if not candidate.is_loopback and not candidate.is_link_local:
                    required_ips.add(candidate)
        except OSError:
            pass
        try:
            candidate = ipaddress.ip_address(_local_ip())
            if not candidate.is_loopback and not candidate.is_link_local:
                required_ips.add(candidate)
        except ValueError:
            pass

        if key_p.exists() and crt_p.exists() and not key_p.is_symlink() and not crt_p.is_symlink():
            try:
                existing_key = serialization.load_pem_private_key(key_p.read_bytes(), password=None)
                existing_cert = x509.load_pem_x509_certificate(crt_p.read_bytes())
                san = existing_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                has_names = required_dns.issubset(set(san.get_values_for_type(x509.DNSName)))
                has_ips = required_ips.issubset(set(san.get_values_for_type(x509.IPAddress)))
                matches = existing_key.public_key().public_numbers() == existing_cert.public_key().public_numbers()
                now = datetime.datetime.now(datetime.timezone.utc)
                valid_now = existing_cert.not_valid_before_utc <= now < existing_cert.not_valid_after_utc
                if has_names and has_ips and matches and valid_now:
                    os.chmod(key_p, 0o600)
                    os.chmod(crt_p, 0o644)
                    return True
            except Exception:
                pass

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        who = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, "Zorvex Dashboard"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Zorvex"),
        ])

        # The SAN has to cover every address the phone might use: the LAN IP the
        # QR code encodes, plus localhost when testing on the machine itself.
        alt = [x509.DNSName(name) for name in sorted(required_dns)]
        alt.extend(x509.IPAddress(address) for address in sorted(required_ips, key=str))

        # Timezone-aware UTC: datetime.utcnow() is deprecated from Python 3.12 on,
        # and the builder normalises aware values to UTC itself.
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(who)
            .issuer_name(who)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )

        key_bytes = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        cert_bytes = cert.public_bytes(serialization.Encoding.PEM)

        def _atomic_private_write(path: Path, payload: bytes, mode: int) -> None:
            fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=certs)
            try:
                os.fchmod(fd, mode)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, path)
                os.chmod(path, mode)
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise

        _atomic_private_write(key_p, key_bytes, 0o600)
        _atomic_private_write(crt_p, cert_bytes, 0o644)

        print(f"[Dashboard] Generated a self-signed certificate for this machine: {certs}")
        return True
    except Exception as e:
        print(f"[Dashboard] Certificate generation failed: {e}")
        return False


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


# ── DashboardServer ───────────────────────────────────────────────────────────

# How long an auth token stays valid, and how many failed logins an address
# gets before it has to wait.
#
# The old code had neither. A token, once issued, worked until the process
# ended — no expiry, no logout — and /login accepted unlimited guesses at the
# pairing key as fast as a script could send them. Eight characters is a large
# space, but "large" is not the same as "let them try forever": the point of a
# limit is that an attacker's cost grows while a person who mistypes their key
# twice never notices it exists.
_TOKEN_TTL_SECONDS = 12 * 3600
_LOGIN_MAX_TRIES   = 6
_LOGIN_WINDOW      = 300.0      # seconds the counter looks back over
_LOGIN_LOCKOUT     = 300.0      # seconds an address waits after using them up


class _Throttle:
    """Failed-attempt counter, per client address.

    Deliberately tiny and in memory: it protects a pairing key that is itself
    only alive for ten minutes, so nothing here needs to survive a restart.
    Successful logins clear the count, which keeps a household on one address
    from locking itself out because somebody fumbled the code once.
    """

    def __init__(self):
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked_for(self, who: str) -> float:
        """Seconds this address must wait, or 0."""
        now = time.time()
        with self._lock:
            tries = [t for t in self._fails.get(who, []) if now - t < _LOGIN_WINDOW]
            self._fails[who] = tries
            if len(tries) < _LOGIN_MAX_TRIES:
                return 0.0
            return max(0.0, _LOGIN_LOCKOUT - (now - tries[-1]))

    def record_failure(self, who: str) -> None:
        with self._lock:
            self._fails.setdefault(who, []).append(time.time())

    def clear(self, who: str) -> None:
        with self._lock:
            self._fails.pop(who, None)


class DashboardServer:

    def __init__(self, auth=None):
        deps_available = _load_web_dependencies()
        from core.owner_auth import OwnerAuth
        self.auth = auth or OwnerAuth()
        from security import TicketStore
        self._tickets = TicketStore(self.auth)
        self._ip                          = _local_ip()
        # token -> issued-at. A set had no way to expire anything; this does,
        # and `_auth` sweeps as it reads so nothing has to run a timer.
        self._tokens: dict[str, float]    = {}
        self._token_keys: dict[str, str]  = {}   # auth_token → session_key
        self._aes_cache:  dict[str, bytes]= {}   # session_key → AES bytes
        self._clients: set[WebSocket]     = set()
        self._history: list[dict]         = []
        self._command_queue               = asyncio.Queue(maxsize=100)
        self._wake_callback               = None
        self._connect_callback            = None
        self._pending_keys: dict[str, float] = {}
        self._throttle                    = _Throttle()
        self._device_sessions: dict[str, dict] = {}  # device_token → {session_key}
        self._phone_audio_queue: asyncio.Queue    = asyncio.Queue(maxsize=200)
        self._server = None
        self._uploads_dir                 = (UPLOADS_DIR or _make_uploads_dir()) if deps_available else None
        # Set by serve() when the port could not be taken, so the UI can say
        # why the QR code leads nowhere instead of showing it regardless.
        self._bind_error: str = ""
        self._login_html                  = _read("login.html")
        self._app_html                    = _read("app.html")
        self.app                          = self._build_app() if deps_available else None

    # ── one-time key management ───────────────────────────────────────────

    def new_key(self, expiry_secs: int = 600) -> str:
        now = time.time()
        self._pending_keys = {k: v for k, v in self._pending_keys.items() if v > now}
        key = ''.join(secrets.choice(_KEY_CHARS) for _ in range(8))
        self._pending_keys[key] = now + expiry_secs
        return key

    def dashboard_sign_in_url(self, token: str) -> str:
        """Create a one-use URL after local Touch ID sign-in."""
        if not self.auth.valid_dashboard_approval(token):
            raise PermissionError('Fresh Touch ID approval required')
        ticket = self._tickets.mint(token, 'sign-in', '/api/owner-login')
        return f'{self.get_url()}/login#{ticket}'

    @staticmethod
    def _ssl_enabled() -> bool:
        from security import deployment
        return deployment()[0] == "production"

    def get_url(self) -> str:
        from security import deployment
        mode, host = deployment()
        host = self._ip if host in ("0.0.0.0", "::") else host
        if ":" in host:
            host = f"[{host}]"
        return f"{'https' if mode == 'production' else 'http'}://{host}:{SECURE_PORT if mode == 'production' else PORT}"

    def get_manual_url(self) -> str:
        return self.get_url()

    def get_certificate_fingerprint(self) -> str:
        """Return the local TLS leaf certificate's SHA-256 fingerprint for pairing."""
        if not self._ssl_enabled():
            return ""
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes
            cert_path = BASE_DIR / "config" / "certs" / "zorvex.crt"
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            return cert.fingerprint(hashes.SHA256()).hex(":").upper()
        except Exception as exc:
            raise RuntimeError(f"Could not read the dashboard certificate fingerprint: {exc}") from exc

    def _aes_key(self, session_key: str) -> bytes:
        if session_key not in self._aes_cache:
            self._aes_cache[session_key] = _derive_key(session_key)
        return self._aes_cache[session_key]

    def _decrypt(self, token: str, enc_b64: str) -> str | None:
        sk = self._token_keys.get(token)
        if not sk:
            return None
        try:
            return _decrypt(self._aes_key(sk), enc_b64)
        except Exception:
            return None

    # ── callbacks ────────────────────────────────────────────────────────

    def set_wake_callback(self, fn) -> None:
        self._wake_callback = fn

    def set_connect_callback(self, fn) -> None:
        self._connect_callback = fn

    # ── broadcast ────────────────────────────────────────────────────────

    async def broadcast(self, msg: dict) -> None:
        self._history.append(msg)
        if len(self._history) > 300:
            self._history = self._history[-300:]
        dead: set[WebSocket] = set()
        for ws in list(self._clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.add(ws)
        self._clients -= dead

    # ── FastAPI app ───────────────────────────────────────────────────────

    def _build_app(self) -> "FastAPI":
        app = FastAPI(docs_url=None, redoc_url=None)
        from dashboard.request_validation import json_object, command_text
        from core.profiles import Profiles
        from dashboard.profile_api import install
        self.profiles = Profiles(self.auth)
        install(app, self.profiles)
        from dashboard.intelligence_api import install as install_intelligence
        install_intelligence(app, self.auth, self.profiles)
        from dashboard.execution_api import install as install_execution
        install_execution(app, self.auth, self.profiles)

        def _valid(tok: str) -> bool:
            return self.auth.valid(tok)

        def _auth(req: Request) -> bool:
            return _valid(req.headers.get("authorization", "")
                          .removeprefix("Bearer ").strip())

        def _who(req: Request) -> str:
            """The client address a throttle counts against."""
            return (getattr(getattr(req, "client", None), "host", "") or "unknown")

        @app.post("/api/auth/ticket")
        async def auth_ticket(req: Request):
            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            from core.authorization import Authorization
            policy = Authorization(self.auth, self.profiles)
            is_owner = self.auth.valid(token)
            is_profile = policy.permits(token, profile=True)
            if not (is_owner or is_profile):
                return JSONResponse({"error": "Unauthorized"}, status_code=401,
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            try:
                body = await json_object(req)
                purpose = body.get("purpose")
                resource_id = body.get("resource_id")
                if purpose == "ws":
                    allowed = {"/ws", "/ws/phone-audio", "/ws/profile", "/ws/profile-voice"}
                    if resource_id not in allowed:
                        raise ValueError("Unsupported WebSocket ticket scope")
                    if resource_id.startswith("/ws/profile") and not is_profile:
                        raise ValueError("Profile WebSocket requires a profile session")
                    if not resource_id.startswith("/ws/profile") and not is_owner:
                        raise ValueError("Owner session required")
                elif purpose == "download":
                    if not is_owner or not isinstance(resource_id, str) or not resource_id \
                            or resource_id in (".", "..") or "/" in resource_id or "\\" in resource_id:
                        raise ValueError("Invalid download ticket scope")
                else:
                    raise ValueError("Unsupported ticket purpose")
                ticket = self._tickets.mint(token, purpose, resource_id)
            except (ValueError, AttributeError, TypeError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400,
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            return JSONResponse({"ticket": ticket, "expires_in": 30},
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

        @app.get("/login", response_class=HTMLResponse)
        async def login_page():
            return HTMLResponse(self._login_html)

        @app.get("/", response_class=HTMLResponse)
        async def index():
            # Auth is handled client-side via sessionStorage bearer token.
            # Server-side header auth can't work here because browser navigations
            # don't send custom headers (location.href doesn't carry Authorization).
            html = (self._app_html
                    .replace("__IP__", self._ip)
                    .replace("__PORT__", str(PORT)))
            return HTMLResponse(html)

        @app.post("/api/owner-login")
        async def owner_login(req: Request):
            if self._throttle.blocked_for(_who(req)) > 0:
                return JSONResponse({"error": "Try again later"}, status_code=429)
            try:
                body = await json_object(req)
                approval = await asyncio.to_thread(
                    self._tickets.consume, body.get('ticket'), 'sign-in', '/api/owner-login',
                    self.auth.valid_dashboard_approval,
                )
                tok = None
                if approval:
                    tok = await asyncio.to_thread(self.auth.redeem_dashboard_sign_in, approval)
            except (ValueError, AttributeError):
                tok = None
            if not tok:
                self._throttle.record_failure(_who(req))
                return JSONResponse({"error": "Authentication failed"}, status_code=401)
            self._throttle.clear(_who(req))
            if self._connect_callback:
                try:
                    self._connect_callback()
                except RuntimeError:
                    pass  # The desktop window can close during redemption.
            return JSONResponse({"token": tok}, headers={"Cache-Control": "no-store"})

        @app.post("/api/logout")
        async def logout(req: Request):
            self.auth.revoke(req.headers.get("authorization", "").removeprefix("Bearer ").strip())
            return JSONResponse({"ok": True})

        @app.post("/api/revoke-devices")
        async def revoke_devices(req: Request):
            self.auth.revoke()
            return JSONResponse({"ok": True})

        @app.post("/api/command")
        async def command(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            body  = await json_object(req)
            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            enc   = body.get("enc", "")
            if not isinstance(enc, str):
                return JSONResponse({"error": "Encrypted command must be a string"}, status_code=422)
            if enc:
                text = self._decrypt(token, enc)
                if text is None:
                    return JSONResponse({"error": "Decryption failed"}, status_code=400)
            else:
                text = body.get("text", "")
            try:
                text = command_text(text)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=422)
            try:
                self._command_queue.put_nowait({"text": text, "token": token})
            except asyncio.QueueFull:
                return JSONResponse({"error": "Command queue is full; wait for pending work"}, status_code=429)
            if self._wake_callback:
                self._wake_callback()
            return JSONResponse({"ok": True})

        @app.post("/api/wake")
        async def wake_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if self._wake_callback:
                self._wake_callback()
            return JSONResponse({"ok": True})

        # ── Phone mic real-time audio → Gemini Live ──────────────────────────

        @app.websocket("/ws/phone-audio")
        async def phone_audio_ws(websocket: WebSocket):
            tok = websocket.scope.get("zorvex.owner_token", "")
            if not _valid(tok):
                await websocket.close(code=4001)
                return
            await websocket.accept()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Phone microphone live."}
            ))
            try:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        break
                    data = message.get("bytes")
                    if data is None:
                        await websocket.close(code=1003)
                        break
                    if not data or len(data) % 2:
                        await websocket.close(code=1007)
                        break
                    if len(data) > 65536:
                        await websocket.close(code=1009)
                        break
                    try:
                        self._phone_audio_queue.put_nowait(
                            {"data": data, "mime_type": "audio/pcm", "token": tok}
                        )
                    except asyncio.QueueFull:
                        pass  # drop frame rather than block
            except WebSocketDisconnect:
                pass
            finally:
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Phone microphone stopped."}
                ))

        # ── File sharing ──────────────────────────────────────────────────────

        def _safe_filename(raw: str) -> str:
            name = Path(raw).name                          # strip path components
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(". ")
            return name or "upload"

        if _UPLOAD_OK:
            @app.post("/api/upload")
            async def upload_file(req: Request, file: UploadFile = FastAPIFile(...)):
                if not _auth(req):
                    return JSONResponse({"error": "Unauthorized"}, status_code=401)

                safe = _safe_filename(file.filename or "upload")
                dest = self._uploads_dir / safe
                stem, suffix = Path(safe).stem, Path(safe).suffix
                counter = 1
                while dest.exists():
                    dest = self._uploads_dir / f"{stem}_{counter}{suffix}"
                    counter += 1

                size = 0
                max_bytes = MAX_UPLOAD_MB * 1024 * 1024
                try:
                    with open(dest, "xb") as fout:
                        while True:
                            chunk = await file.read(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                fout.close()
                                dest.unlink(missing_ok=True)
                                return JSONResponse(
                                    {"error": f"File too large (max {MAX_UPLOAD_MB} MB)"},
                                    status_code=413,
                                )
                            fout.write(chunk)
                except FileExistsError:
                    return JSONResponse({"error": "Upload destination already exists; retry"}, status_code=409)
                except Exception as exc:
                    try:
                        dest.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return JSONResponse({"error": str(exc)}, status_code=500)

                asyncio.create_task(self.broadcast({
                    "type": "file_received",
                    "name": dest.name,
                    "size": size,
                    "saved_to": str(self._uploads_dir),
                }))
                return JSONResponse({"ok": True, "name": dest.name, "size": size})
        else:
            @app.post("/api/upload")
            async def upload_unavailable(req: Request):
                return JSONResponse(
                    {"error": "File uploads require: pip install python-multipart"},
                    status_code=503,
                )

        @app.get("/api/files")
        async def list_files(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            files = []
            try:
                for f in sorted(
                    (p for p in self._uploads_dir.iterdir() if p.is_file() and not p.is_symlink()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                ):
                    files.append({"name": f.name, "size": f.stat().st_size})
            except Exception:
                pass
            return JSONResponse({"files": files})

        @app.get("/uploads/{filename}")
        async def download_file(filename: str, ticket: str = ""):
            safe = re.sub(r'[/\\]', '', filename)
            tok = self._tickets.consume(ticket, "download", safe, _valid)
            if not tok:
                return JSONResponse({"error": "Unauthorized"}, status_code=401,
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            path = self._uploads_dir / safe
            if path.is_symlink() or path.resolve().parent != self._uploads_dir.resolve():
                return JSONResponse({"error": "Forbidden"}, status_code=403)
            if not path.exists() or not path.is_file():
                return JSONResponse({"error": "Not found"}, status_code=404)
            return FileResponse(str(path), filename=safe)

        @app.websocket("/ws")
        async def ws_ep(websocket: WebSocket):
            tok = websocket.scope.get("zorvex.owner_token", "")
            if not _valid(tok):
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._clients.add(websocket)
            for entry in self._history[-50:]:
                try:
                    await websocket.send_json(entry)
                except Exception:
                    break
            try:
                while True:
                    try:
                        data = await websocket.receive_json()
                    except (ValueError, KeyError, TypeError):
                        await websocket.send_json({"type": "error", "text": "Valid JSON object required"})
                        continue
                    if not isinstance(data, dict):
                        await websocket.send_json({"type": "error", "text": "JSON object required"})
                        continue
                    if data.get("type") == "command":
                        enc = data.get("enc", "")
                        try:
                            if not isinstance(enc, str):
                                raise ValueError("Encrypted command must be a string")
                            t = command_text(self._decrypt(tok, enc) if enc else data.get("text", ""))
                            self._command_queue.put_nowait({"text": t, "token": tok})
                        except ValueError as exc:
                            await websocket.send_json({"type": "error", "text": str(exc)})
                            continue
                        except asyncio.QueueFull:
                            await websocket.send_json({"type": "error", "text": "Command queue is full; wait for pending work"})
                            continue
                        if self._wake_callback:
                            self._wake_callback()
                        await websocket.send_json({"type": "command_queued"})
            except WebSocketDisconnect:
                pass
            finally:
                self._clients.discard(websocket)

        from security import OwnerBoundary
        app.add_middleware(OwnerBoundary, auth=self.auth, profiles=self.profiles,
                           tickets=self._tickets)
        return app

    # ── serve ─────────────────────────────────────────────────────────────

    async def _serve_redirector(self) -> None:
        """A plain-HTTP listener whose only job is to send people to HTTPS.

        THE PROBLEM THIS SOLVES, WHICH LOOKED LIKE THE SERVER BEING DOWN
            Type `192.168.1.108:8000` into a phone browser and it tries HTTP.
            The TLS server accepts the connection, finds no handshake and
            closes it — which Chrome reports as "This site can't be reached,
            192.168.1.108 refused to connect". The server is running perfectly
            and the user is told it is off.

            The port that used to sit here was a SECOND HTTPS server, added on
            the belief that browsers upgrade a bare `ip:port` to https. Some
            do. Android Chrome does not, so the second port had exactly the
            same failure as the first.

        So this speaks HTTP, and answers everything with a redirect to the same
        path on the HTTPS port. Typing the address by hand now works, which is
        what people do when a QR code is inconvenient.
        """
        from fastapi.responses import RedirectResponse

        bounce = FastAPI(docs_url=None, redoc_url=None)

        @bounce.get("/{path:path}")
        async def _to_https(path: str, request: Request):
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(
                f"https://{self._ip}:{SECURE_PORT}/{path}{query}",
                status_code=307)

        cfg = uvicorn.Config(bounce, host="0.0.0.0", port=PORT,
                             log_level="warning")
        print(f"[Dashboard] Type by hand:  {self._ip}:{PORT}  "
              f"(sends you to the secure page)")
        self._server = uvicorn.Server(cfg)
        await self._server.serve()

    async def serve(self) -> None:
        if not _DEPS_OK:
            print("[Dashboard] fastapi/uvicorn not installed — dashboard disabled.")
            print("[Dashboard] Run:  pip install fastapi 'uvicorn[standard]' cryptography")
            return

        from security import deployment
        mode, host = deployment()
        use_ssl = mode == "production"
        if use_ssl and not _ensure_certs():
            self._bind_error = "Production dashboard TLS certificate could not be prepared"
            raise RuntimeError(self._bind_error)
        ssl_key = BASE_DIR / "config" / "certs" / "zorvex.key"
        ssl_cert = BASE_DIR / "config" / "certs" / "zorvex.crt"
        if use_ssl and not (ssl_key.is_file() and ssl_cert.is_file()):
            self._bind_error = "Production dashboard requires configured TLS certificate and key; no HTTP fallback"
            raise RuntimeError(self._bind_error)
        cfg = uvicorn.Config(
            self.app, host=host,
            port=SECURE_PORT if use_ssl else PORT, log_level="warning", access_log=False,
            proxy_headers=False,
            **({"ssl_keyfile": str(ssl_key), "ssl_certfile": str(ssl_cert)} if use_ssl else {}),
        )

        # CAN THIS PORT ACTUALLY BE TAKEN?
        #
        # uvicorn raises when the port is busy, and under pythonw.exe there is
        # no console for that to be seen in — so a second Zorvex, or anything
        # else already on 8000, produced a dashboard that was silently dead
        # while the HUD went on showing a QR code pointing at it. The phone
        # then reports ERR_CONNECTION_REFUSED, which is true and impossible to
        # act on.
        #
        # Asking first costs a millisecond and turns that into a sentence.
        import socket as _socket
        # No SO_REUSEADDR. On Windows that option lets a second socket bind a
        # port another socket already holds — which is exactly the condition
        # being tested for, so setting it made the probe always succeed.
        try:
            address = _socket.getaddrinfo(host, SECURE_PORT if use_ssl else PORT,
                                          type=_socket.SOCK_STREAM)[0]
        except OSError as exc:
            self._bind_error = f"Dashboard bind address {host!r} could not be resolved ({exc.__class__.__name__})"
            print(f"[Dashboard] {self._bind_error}")
            return
        _probe = _socket.socket(address[0], address[1], address[2])
        try:
            _probe.bind(address[4])
        except OSError as exc:
            _probe.close()
            self._bind_error = (
                f"Dashboard could not bind {host}:{SECURE_PORT if use_ssl else PORT}. "
                f"Check that the address belongs to this Mac and the port is available "
                f"({exc.__class__.__name__})")
            print(f"[Dashboard] {self._bind_error}")
            return
        _probe.close()

        print(f"[Dashboard] {self.get_url()}")
        print("[Dashboard] Press 'Remote Control' in Zorvex UI to get the QR code.")
        self._server = uvicorn.Server(cfg)
        await self._server.serve()

    def request_shutdown(self) -> None:
        """Tell the running uvicorn server to close its listeners cleanly."""
        if self._server is not None:
            self._server.should_exit = True
