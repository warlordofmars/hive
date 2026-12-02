# Copyright (c) 2026 John Carter. All rights reserved.
"""
SSRF-hardened download of a client-hosted file for ``share_file`` (#720).

ChatGPT can't put a generated image's bytes into a tool call; it hands
the tool a short-lived ``download_url`` on OpenAI's file hosts instead
(the Apps SDK ``openai/fileParams`` contract). Hive fetches that URL
server-side, so the fetch is treated as hostile input:

- **https only**, and the host must match the allow-list
  (``HIVE_SHARE_FILE_ALLOWED_HOSTS``, comma-separated; ``*.example.com``
  matches subdomains). Defaults to OpenAI's user-content hosts.
- **DNS is resolved by Hive and every address must be public** — no
  loopback, private, link-local, CGNAT, multicast or reserved ranges. The
  connection is then pinned to a vetted address (TLS still validates the
  real hostname via SNI), so a second DNS answer can't swap in an
  internal address between the check and the connect.
- **No redirects off the allow-list** — each hop is re-validated from
  scratch, at most ``_MAX_REDIRECTS`` of them.
- **Bounded**: connect/read timeouts, an overall deadline and a streamed
  10 MB cap (a lying or absent ``Content-Length`` can't get past it).
- No credentials or cookies are ever sent.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from hive.logging_config import get_logger

logger = get_logger("hive.file_fetch")

DEFAULT_ALLOWED_HOSTS = "*.oaiusercontent.com"

_MAX_REDIRECTS = 3
_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)
_DEADLINE_SECONDS = 25.0
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


class FetchError(Exception):
    """The file could not be fetched safely; the message is user-facing."""


@dataclass(frozen=True)
class FetchedFile:
    data: bytes
    host: str
    redirects: int


def allowed_hosts() -> list[str]:
    raw = os.environ.get("HIVE_SHARE_FILE_ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS)
    return [h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip()]


def host_allowed(host: str, patterns: list[str]) -> bool:
    """Exact match, or ``*.suffix`` matching any (non-empty) subdomain."""
    host = host.lower().rstrip(".")
    for pattern in patterns:
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and len(host) > len(pattern) - 1:
                return True
        elif host == pattern:
            return True
    return False


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def validate_url(url: str, patterns: list[str]) -> tuple[str, int]:
    """Check scheme, credentials and host of ``url``; return ``(host, port)``."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise FetchError("only https download URLs are accepted.")
    if parts.username or parts.password:
        raise FetchError("download URLs must not carry credentials.")
    host = (parts.hostname or "").lower()
    if not host:
        raise FetchError("the download URL has no host.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise FetchError("download URLs must use a hostname, not an IP address.")
    if not host_allowed(host, patterns):
        raise FetchError(f"host {host!r} is not an allowed file host.")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise FetchError("the download URL has an invalid port.") from exc
    if port != 443:
        raise FetchError("download URLs must use the default https port.")
    return host, port


async def _resolve_public(host: str, port: int) -> str:
    """Resolve ``host``; require every address to be public; return one."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError(f"could not resolve {host!r}.") from exc
    addresses = sorted({str(info[4][0]) for info in infos})
    if not addresses:
        raise FetchError(f"could not resolve {host!r}.")
    if not all(_is_public(a) for a in addresses):
        raise FetchError(f"host {host!r} resolves to a non-public address.")
    return addresses[0]


def _pinned_url(url: str, address: str) -> str:
    parts = urlsplit(url)
    literal = f"[{address}]" if ":" in address else address
    target = parts.path or "/"
    if parts.query:
        target += f"?{parts.query}"
    return f"https://{literal}{target}"


async def _fetch(url: str, max_bytes: int, patterns: list[str]) -> FetchedFile:
    current = url
    for hop in range(_MAX_REDIRECTS + 1):
        host, port = validate_url(current, patterns)
        address = await _resolve_public(host, port)
        # A fresh client per hop: a pooled connection must never carry a
        # request for a different host than it was opened (and vetted) for.
        async with (
            httpx.AsyncClient(follow_redirects=False, timeout=_TIMEOUT, trust_env=False) as client,
            client.stream(
                "GET",
                _pinned_url(current, address),
                headers={"Host": host, "Accept": "*/*"},
                extensions={"sni_hostname": host},
            ) as resp,
        ):
            if resp.status_code in _REDIRECT_CODES:
                location = resp.headers.get("location")
                if not location:
                    raise FetchError("the file host sent a redirect without a location.")
                current = urljoin(current, location)
                continue
            if resp.status_code != 200:
                raise FetchError(f"the file host answered HTTP {resp.status_code}.")
            declared = resp.headers.get("content-length")
            if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                raise FetchError(f"the file is larger than the {max_bytes}-byte limit.")
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise FetchError(f"the file is larger than the {max_bytes}-byte limit.")
                chunks.append(chunk)
            return FetchedFile(data=b"".join(chunks), host=host, redirects=hop)
    raise FetchError(f"too many redirects (more than {_MAX_REDIRECTS}).")


async def fetch_file(url: str, *, max_bytes: int) -> FetchedFile:
    """Download ``url`` under the rules in the module docstring."""
    patterns = allowed_hosts()
    try:
        return await asyncio.wait_for(_fetch(url, max_bytes, patterns), _DEADLINE_SECONDS)
    except FetchError:
        raise
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise FetchError("timed out downloading the file.") from exc
    # httpx.InvalidURL is not an HTTPError: a control character urlsplit
    # lets through (in the URL or a redirect Location) surfaces here.
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise FetchError(f"could not download the file ({type(exc).__name__}).") from exc
