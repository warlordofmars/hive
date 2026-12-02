# Copyright (c) 2026 John Carter. All rights reserved.
"""Unit tests for the SSRF-hardened ``share_file`` downloader (#720).

No test touches the network: DNS is answered by a fake ``getaddrinfo``
installed on the running event loop, and every ``httpx.AsyncClient`` the
module opens is routed through an ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from hive import file_fetch
from hive.file_fetch import (
    DEFAULT_ALLOWED_HOSTS,
    FetchedFile,
    FetchError,
    allowed_hosts,
    fetch_file,
    host_allowed,
    validate_url,
)

_REAL_ASYNC_CLIENT = httpx.AsyncClient

HOST = "files.oaiusercontent.com"
URL = f"https://{HOST}/file-abc/image.png?sig=xyz&se=1"
PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:4700::1111"
PATTERNS = ["*.oaiusercontent.com"]


def _addrinfo(address: str, port: int) -> tuple[Any, ...]:
    if ":" in address:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))


def _install_dns(monkeypatch, answers: dict[str, Any]) -> list[tuple[str, int, int]]:
    """Answer the running loop's ``getaddrinfo`` from ``answers``.

    Each value is a list of address strings, or an exception to raise.
    Returns the list of ``(host, port, type)`` lookups made.
    """
    calls: list[tuple[str, int, int]] = []

    async def fake_getaddrinfo(host, port, *, family=0, type=0, proto=0, flags=0):
        calls.append((host, port, type))
        answer = answers[host]
        if isinstance(answer, BaseException):
            raise answer
        return [_addrinfo(a, port) for a in answer]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake_getaddrinfo)
    return calls


def _install_transport(monkeypatch, handler: Callable[..., Any]) -> list[dict[str, Any]]:
    """Route every ``httpx.AsyncClient`` the module opens through ``handler``.

    Returns the constructor kwargs of each client opened.
    """
    opened: list[dict[str, Any]] = []

    def factory(**kwargs):
        opened.append(kwargs)
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(file_fetch.httpx, "AsyncClient", factory)
    return opened


def _ok(body: bytes = b"\x89PNG\r\n\x1a\nimage") -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    return handler


# ---------------------------------------------------------------------------
# Allow-list
# ---------------------------------------------------------------------------


class TestAllowedHosts:
    def test_default_is_openai_user_content(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        assert DEFAULT_ALLOWED_HOSTS == "*.oaiusercontent.com"
        assert allowed_hosts() == ["*.oaiusercontent.com"]

    def test_env_is_split_trimmed_lowercased_and_dot_stripped(self, monkeypatch):
        monkeypatch.setenv(
            "HIVE_SHARE_FILE_ALLOWED_HOSTS", " Files.Example.com. , *.CDN.example.com,, ,"
        )
        assert allowed_hosts() == ["files.example.com", "*.cdn.example.com"]


class TestHostAllowed:
    def test_exact_match(self):
        assert host_allowed("files.example.com", ["files.example.com"])
        assert not host_allowed("other.example.com", ["files.example.com"])

    def test_exact_match_is_case_insensitive(self):
        assert host_allowed("FILES.Example.COM", ["files.example.com"])

    def test_wildcard_matches_any_subdomain(self):
        assert host_allowed("a.oaiusercontent.com", PATTERNS)
        assert host_allowed("a.b.oaiusercontent.com", PATTERNS)

    def test_wildcard_does_not_match_bare_suffix(self):
        assert not host_allowed("oaiusercontent.com", PATTERNS)
        assert not host_allowed(".oaiusercontent.com", PATTERNS)

    def test_wildcard_does_not_match_lookalike(self):
        assert not host_allowed("evil-oaiusercontent.com", PATTERNS)
        assert not host_allowed("oaiusercontent.com.evil.net", PATTERNS)

    def test_trailing_dot_is_ignored(self):
        assert host_allowed("a.oaiusercontent.com.", PATTERNS)
        assert host_allowed("files.example.com.", ["files.example.com"])

    def test_no_patterns_allows_nothing(self):
        assert not host_allowed("a.oaiusercontent.com", [])

    def test_any_pattern_may_match(self):
        assert host_allowed("cdn.example.com", ["files.example.com", "*.example.com"])


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------


class TestValidateUrl:
    @pytest.mark.parametrize(
        "url",
        ["http://files.oaiusercontent.com/x", "ftp://files.oaiusercontent.com/x", "/relative"],
    )
    def test_https_only(self, url):
        with pytest.raises(FetchError, match="only https"):
            validate_url(url, PATTERNS)

    @pytest.mark.parametrize(
        "url",
        [
            "https://user:pw@files.oaiusercontent.com/x",
            "https://user@files.oaiusercontent.com/x",
            "https://:pw@files.oaiusercontent.com/x",
        ],
    )
    def test_credentials_rejected(self, url):
        with pytest.raises(FetchError, match="credentials"):
            validate_url(url, PATTERNS)

    def test_missing_host(self):
        with pytest.raises(FetchError, match="no host"):
            validate_url("https:///file.png", PATTERNS)

    @pytest.mark.parametrize("url", ["https://127.0.0.1/x", "https://[::1]/x", "https://8.8.8.8/"])
    def test_ip_literal_rejected_even_if_allow_listed(self, url):
        with pytest.raises(FetchError, match="hostname, not an IP"):
            validate_url(url, ["127.0.0.1", "::1", "8.8.8.8"])

    def test_disallowed_host(self):
        with pytest.raises(FetchError, match="not an allowed file host"):
            validate_url("https://evil.example.com/x", PATTERNS)

    @pytest.mark.parametrize("port", ["99999", "abc"])
    def test_invalid_port(self, port):
        with pytest.raises(FetchError, match="invalid port"):
            validate_url(f"https://{HOST}:{port}/x", PATTERNS)

    def test_non_default_port(self):
        with pytest.raises(FetchError, match="default https port"):
            validate_url(f"https://{HOST}:8443/x", PATTERNS)

    def test_ok_returns_lowercased_host_and_443(self):
        assert validate_url("https://Files.OAIUserContent.com/x?y=1", PATTERNS) == (HOST, 443)

    def test_explicit_443_is_ok(self):
        assert validate_url(f"https://{HOST}:443/x", PATTERNS) == (HOST, 443)


# ---------------------------------------------------------------------------
# DNS vetting
# ---------------------------------------------------------------------------


class TestResolvePublic:
    async def test_resolver_error_becomes_fetch_error(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: socket.gaierror(socket.EAI_NONAME, "nope")})
        with pytest.raises(FetchError, match="could not resolve") as exc:
            await file_fetch._resolve_public(HOST, 443)
        assert isinstance(exc.value.__cause__, OSError)

    async def test_empty_answer(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: []})
        with pytest.raises(FetchError, match="could not resolve"):
            await file_fetch._resolve_public(HOST, 443)

    @pytest.mark.parametrize(
        "address",
        [
            "10.0.0.1",  # private
            "172.16.5.4",  # private
            "192.168.1.1",  # private
            "127.0.0.1",  # loopback
            "169.254.169.254",  # link-local (instance metadata)
            "100.64.0.1",  # CGNAT
            "0.0.0.0",  # unspecified
            "224.0.0.251",  # multicast (is_global, but still refused)
            "::1",  # IPv6 loopback
            "fe80::1",  # IPv6 link-local
            "fc00::1",  # IPv6 unique-local
            "ff02::1",  # IPv6 multicast
            "::ffff:10.0.0.1",  # IPv4-mapped private
            "::ffff:127.0.0.1",  # IPv4-mapped loopback
        ],
    )
    async def test_non_public_address_refused(self, monkeypatch, address):
        _install_dns(monkeypatch, {HOST: [address]})
        with pytest.raises(FetchError, match="non-public address"):
            await file_fetch._resolve_public(HOST, 443)

    async def test_one_private_address_among_public_ones_refuses(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4, "10.0.0.1", PUBLIC_V6]})
        with pytest.raises(FetchError, match="non-public address"):
            await file_fetch._resolve_public(HOST, 443)

    async def test_all_public_returns_one_vetted_address(self, monkeypatch):
        calls = _install_dns(monkeypatch, {HOST: ["8.8.8.8", "1.1.1.1", "8.8.8.8"]})
        assert await file_fetch._resolve_public(HOST, 443) == "1.1.1.1"
        assert calls == [(HOST, 443, socket.SOCK_STREAM)]

    async def test_ipv4_mapped_public_address_is_public(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: ["::ffff:8.8.8.8"]})
        assert await file_fetch._resolve_public(HOST, 443) == "::ffff:8.8.8.8"


class TestPinnedUrl:
    def test_ipv4_keeps_path_and_query_drops_fragment(self):
        pinned = file_fetch._pinned_url(f"https://{HOST}/a/b.png?x=1&y=2#frag", PUBLIC_V4)
        assert pinned == f"https://{PUBLIC_V4}/a/b.png?x=1&y=2"

    def test_ipv6_is_bracketed(self):
        assert file_fetch._pinned_url(f"https://{HOST}/a", PUBLIC_V6) == f"https://[{PUBLIC_V6}]/a"

    def test_empty_path_becomes_slash(self):
        assert file_fetch._pinned_url(f"https://{HOST}", PUBLIC_V4) == f"https://{PUBLIC_V4}/"


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


class TestFetch:
    async def test_success_pins_the_connection_to_the_vetted_address(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nimage")

        opened = _install_transport(monkeypatch, handler)
        result = await file_fetch._fetch(URL, 1000, PATTERNS)

        assert result == FetchedFile(data=b"\x89PNG\r\n\x1a\nimage", host=HOST, redirects=0)
        (request,) = seen
        assert request.method == "GET"
        assert str(request.url) == f"https://{PUBLIC_V4}/file-abc/image.png?sig=xyz&se=1"
        assert request.headers["host"] == HOST
        assert request.extensions["sni_hostname"] == HOST
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        # A fresh, redirect-free, env-blind client with the module timeouts.
        assert opened == [
            {"follow_redirects": False, "timeout": file_fetch._TIMEOUT, "trust_env": False}
        ]

    async def test_ipv6_address_is_bracketed_in_the_pinned_url(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V6]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=b"data")

        _install_transport(monkeypatch, handler)
        await file_fetch._fetch(URL, 1000, PATTERNS)
        (request,) = seen
        assert str(request.url).startswith(f"https://[{PUBLIC_V6}]/file-abc/image.png")
        assert request.headers["host"] == HOST
        assert request.extensions["sni_hostname"] == HOST

    async def test_body_is_streamed_and_joined(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        async def body():
            for part in (b"ab", b"cd", b"ef"):
                yield part

        _install_transport(monkeypatch, lambda request: httpx.Response(200, content=body()))
        result = await file_fetch._fetch(URL, 6, PATTERNS)
        assert result.data == b"abcdef"

    async def test_relative_redirect_is_followed_and_revalidated(self, monkeypatch):
        calls = _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/file-abc/image.png":
                return httpx.Response(302, headers={"Location": "/final/image.png?t=2"})
            return httpx.Response(200, content=b"final")

        opened = _install_transport(monkeypatch, handler)
        result = await file_fetch._fetch(URL, 1000, PATTERNS)

        assert result == FetchedFile(data=b"final", host=HOST, redirects=1)
        assert [str(r.url) for r in seen] == [
            f"https://{PUBLIC_V4}/file-abc/image.png?sig=xyz&se=1",
            f"https://{PUBLIC_V4}/final/image.png?t=2",
        ]
        # Every hop resolves (and vets) DNS again and opens a fresh client.
        assert len(calls) == 2
        assert len(opened) == 2

    async def test_redirect_to_another_allowed_host(self, monkeypatch):
        other = "cdn.oaiusercontent.com"
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4], other: ["1.1.1.1"]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.headers["host"] == HOST:
                return httpx.Response(307, headers={"Location": f"https://{other}/blob"})
            return httpx.Response(200, content=b"cdn")

        _install_transport(monkeypatch, handler)
        result = await file_fetch._fetch(URL, 1000, PATTERNS)

        assert result == FetchedFile(data=b"cdn", host=other, redirects=1)
        assert str(seen[1].url) == "https://1.1.1.1/blob"
        assert seen[1].headers["host"] == other
        assert seen[1].extensions["sni_hostname"] == other

    async def test_redirect_to_non_allowed_host_refused(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(
            monkeypatch,
            lambda request: httpx.Response(
                301, headers={"Location": "https://metadata.internal/latest"}
            ),
        )
        with pytest.raises(FetchError, match="not an allowed file host"):
            await file_fetch._fetch(URL, 1000, PATTERNS)

    async def test_redirect_to_plain_http_refused(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(
            monkeypatch,
            lambda request: httpx.Response(308, headers={"Location": f"http://{HOST}/x"}),
        )
        with pytest.raises(FetchError, match="only https"):
            await file_fetch._fetch(URL, 1000, PATTERNS)

    async def test_redirect_without_location(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(monkeypatch, lambda request: httpx.Response(303))
        with pytest.raises(FetchError, match="without a location"):
            await file_fetch._fetch(URL, 1000, PATTERNS)

    async def test_exactly_max_redirects_is_allowed(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if len(seen) <= file_fetch._MAX_REDIRECTS:
                return httpx.Response(302, headers={"Location": f"/hop{len(seen)}"})
            return httpx.Response(200, content=b"ok")

        _install_transport(monkeypatch, handler)
        result = await file_fetch._fetch(URL, 1000, PATTERNS)
        assert result.redirects == file_fetch._MAX_REDIRECTS == 3

    async def test_too_many_redirects(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(302, headers={"Location": "/again"})

        _install_transport(monkeypatch, handler)
        with pytest.raises(FetchError, match=r"too many redirects \(more than 3\)"):
            await file_fetch._fetch(URL, 1000, PATTERNS)
        assert len(seen) == 4

    @pytest.mark.parametrize("status", [204, 403, 404, 500])
    async def test_non_200_status(self, monkeypatch, status):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(monkeypatch, lambda request: httpx.Response(status))
        with pytest.raises(FetchError, match=f"HTTP {status}"):
            await file_fetch._fetch(URL, 1000, PATTERNS)

    async def test_declared_content_length_over_cap_refused_before_reading(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(
            monkeypatch,
            # The body itself is tiny: only the header can trip the check.
            lambda request: httpx.Response(
                200, content=b"abc", headers={"Content-Length": "999999"}
            ),
        )
        with pytest.raises(FetchError, match="larger than the 10-byte limit"):
            await file_fetch._fetch(URL, 10, PATTERNS)

    async def test_streamed_body_over_cap_without_content_length(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        async def body():
            for _ in range(5):
                yield b"x" * 4

        def handler(request: httpx.Request) -> httpx.Response:
            response = httpx.Response(200, content=body())
            assert "content-length" not in response.headers
            return response

        _install_transport(monkeypatch, handler)
        with pytest.raises(FetchError, match="larger than the 10-byte limit"):
            await file_fetch._fetch(URL, 10, PATTERNS)

    async def test_lying_content_length_cannot_bypass_the_cap(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        async def body():
            yield b"y" * 64

        _install_transport(
            monkeypatch,
            lambda request: httpx.Response(200, content=body(), headers={"Content-Length": "5"}),
        )
        with pytest.raises(FetchError, match="larger than the 10-byte limit"):
            await file_fetch._fetch(URL, 10, PATTERNS)

    async def test_non_numeric_content_length_falls_back_to_streamed_cap(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        _install_transport(
            monkeypatch,
            lambda request: httpx.Response(200, content=b"tiny", headers={"Content-Length": "x"}),
        )
        result = await file_fetch._fetch(URL, 10, PATTERNS)
        assert result.data == b"tiny"

    async def test_private_dns_answer_refused_before_any_request(self, monkeypatch):
        _install_dns(monkeypatch, {HOST: ["169.254.169.254"]})
        opened = _install_transport(monkeypatch, _ok())
        with pytest.raises(FetchError, match="non-public address"):
            await file_fetch._fetch(URL, 1000, PATTERNS)
        assert opened == []


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


class TestFetchFile:
    async def test_success_uses_env_allow_list(self, monkeypatch):
        monkeypatch.setenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", "files.example.com")
        _install_dns(monkeypatch, {"files.example.com": [PUBLIC_V4]})
        _install_transport(monkeypatch, _ok(b"GIF89a..."))
        result = await fetch_file("https://files.example.com/a.gif", max_bytes=100)
        assert result == FetchedFile(data=b"GIF89a...", host="files.example.com", redirects=0)

    async def test_default_allow_list_rejects_other_hosts(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        with pytest.raises(FetchError, match="not an allowed file host"):
            await fetch_file("https://files.example.com/a.gif", max_bytes=100)

    async def test_fetch_error_passes_through(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        with pytest.raises(FetchError, match="only https") as exc:
            await fetch_file(f"http://{HOST}/x", max_bytes=100)
        assert exc.value.__cause__ is None

    async def test_httpx_timeout_becomes_fetch_error(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("read timed out", request=request)

        _install_transport(monkeypatch, handler)
        with pytest.raises(FetchError, match="timed out downloading") as exc:
            await fetch_file(URL, max_bytes=100)
        assert isinstance(exc.value.__cause__, httpx.ReadTimeout)

    async def test_overall_deadline_becomes_fetch_error(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        monkeypatch.setattr(file_fetch, "_DEADLINE_SECONDS", 0.05)
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        async def slow_handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return httpx.Response(200, content=b"too late")

        _install_transport(monkeypatch, slow_handler)
        with pytest.raises(FetchError, match="timed out downloading") as exc:
            await fetch_file(URL, max_bytes=100)
        assert isinstance(exc.value.__cause__, TimeoutError)

    async def test_other_http_error_becomes_fetch_error(self, monkeypatch):
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        _install_transport(monkeypatch, handler)
        with pytest.raises(FetchError, match=r"could not download the file \(ConnectError\)"):
            await fetch_file(URL, max_bytes=100)

    async def test_url_httpx_rejects_becomes_fetch_error(self, monkeypatch):
        # urlsplit lets a control character through, but httpx refuses to
        # build the request. httpx.InvalidURL is not an httpx.HTTPError, so
        # it needs its own handling to keep the FetchError contract that
        # share_file relies on.
        monkeypatch.delenv("HIVE_SHARE_FILE_ALLOWED_HOSTS", raising=False)
        _install_dns(monkeypatch, {HOST: [PUBLIC_V4]})
        opened = _install_transport(monkeypatch, _ok())
        with pytest.raises(FetchError, match=r"could not download the file \(InvalidURL\)"):
            await fetch_file(f"https://{HOST}/a\x01b.png", max_bytes=100)
        assert len(opened) == 1
