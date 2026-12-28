"""Read short passages from public sources for the research brief."""
from html.parser import HTMLParser
from ipaddress import ip_address
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

import certifi
import urllib3


class _Paragraphs(HTMLParser):
    _hidden = {"nav", "header", "footer", "form", "script", "style", "svg", "noscript", "template"}
    _blocks = {"p", "li", "h1", "h2", "h3", "div", "section", "br", "tr", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self._hidden:
            self.hidden.append(tag)
        elif tag in self._blocks and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif tag in self._blocks and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def _public_address(host, port):
    records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [ip_address(record[4][0]) for record in records]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or getattr(ip, "is_site_local", False) for ip in addresses):
        raise ValueError("Source has no public address")
    return str(next((ip for ip in addresses if ip.version == 4), addresses[0]))


def _document(url):
    # Connect to the checked IP, retaining the original hostname for TLS and
    # Host. Recheck each redirect. No browser cookies or machine proxy settings.
    deadline = time.monotonic() + 4.5
    limit = 384 * 1024
    for _ in range(3):
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.port not in {None, 80, 443} or "\\" in url
                or re.search(r"[\x00-\x20\x7f]", url)):
            return None
        host = parts.hostname.encode("idna").decode()
        secure = parts.scheme == "https"
        port = parts.port or (443 if secure else 80)
        ip = _public_address(host, port)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        pool = (urllib3.HTTPSConnectionPool(ip, port, server_hostname=host, assert_hostname=host,
                                            cert_reqs="CERT_REQUIRED", ca_certs=certifi.where())
                if secure else urllib3.HTTPConnectionPool(ip, port))
        with pool:
            path = parts.path or "/"
            target = path + ("?" + parts.query if parts.query else "")
            with pool.urlopen("GET", target, redirect=False, retries=False, preload_content=False,
                              timeout=urllib3.Timeout(total=remaining, read=min(2, remaining)),
                              headers={"Host": parts.netloc, "Accept-Encoding": "identity",
                                       "Accept": "text/html,text/plain", "User-Agent": "ZorvexResearch/1.0"}) as reply:
                if reply.status in {301, 302, 303, 307, 308}:
                    location = reply.headers.get("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                media = reply.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if (reply.status != 200 or media not in {"text/html", "text/plain"}
                        or reply.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    return None
                buf = bytearray()
                while len(buf) < limit and time.monotonic() < deadline:
                    chunk = reply.read1(min(16384, limit - len(buf)), decode_content=False)
                    if not chunk:
                        break
                    buf.extend(chunk)
                return media, buf.decode("utf-8", errors="replace")
    return None


def source_passage(url, query):
    """Select relevant passages in document order. An unreadable page yields no evidence."""
    try:
        document = _document(url)
        if not document:
            return ""
        media, body = document
        if media == "text/html":
            parser = _Paragraphs()
            parser.feed(body)
            body = "".join(parser.parts)
        keywords = set(re.findall(r"\w{3,}", query.casefold()))
        candidates = []
        seen = set()
        for line in body.splitlines():
            paragraph = " ".join(line.split())
            if len(paragraph) < 55 or paragraph in seen:
                continue
            seen.add(paragraph)
            # Bound each candidate before ranking so a match near the end of
            # a long line cannot give unrelated introductory text a high score.
            for start in range(0, min(len(paragraph), 6000), 600):
                excerpt = paragraph[start:start + 600].strip()
                if len(excerpt) < 55:
                    continue
                score = len(keywords.intersection(re.findall(r"\w{3,}", excerpt.casefold())))
                candidates.append((score, len(candidates), excerpt))
        best = sorted(candidates, key=lambda row: (-row[0], row[1]))[:3]
        return "\n".join(row[2] for row in sorted(best, key=lambda row: row[1]))
    except (OSError, ValueError, UnicodeError, urllib3.exceptions.HTTPError):
        return ""
