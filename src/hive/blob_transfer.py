# Copyright (c) 2026 John Carter. All rights reserved.
"""
Shared validation for direct blob transfer (#718, #719, #720).

``blob_upload_url`` / ``blob_commit``, ``blob_download_url`` and
``share_file`` all move image bytes without the model ever carrying
them. Before any of those bytes becomes a visible memory, Hive checks
three things itself rather than trusting the sender:

- **size** — at most ``MAX_BLOB_SIZE_BYTES`` (10 MB) and, for uploads,
  exactly the size the client declared;
- **type** — the content type is sniffed from the file's magic bytes and
  must be on the image allow-list (a declared type is only a claim);
- **checksum** — SHA-256 over the bytes, matched against the declared hash
  for uploads and recorded on the memory for later downloads.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone

# Image types direct transfer accepts. SVG is allowed but always served
# with ``Content-Disposition: attachment`` so a browser never renders it
# inline from the download link.
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
)

_CONTENT_TYPE_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}

_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}

# Default lifetime of a memory created by blob_commit / share_file. The
# images agents swap are working files, so they expire unless pinned.
DEFAULT_BLOB_TTL_SECONDS = 30 * 24 * 3600

_SHA256_HEX = re.compile(r"^[0-9a-fA-F]{64}$")
_SVG_SNIFF_BYTES = 4096


class TransferValidationError(ValueError):
    """The bytes (or the declared metadata) failed a transfer check."""


def normalise_content_type(content_type: str) -> str:
    """Lower-case, drop parameters (``; charset=…``) and resolve aliases."""
    base = content_type.split(";", 1)[0].strip().lower()
    return _CONTENT_TYPE_ALIASES.get(base, base)


def require_allowed_content_type(content_type: str) -> str:
    """Return the normalised type, or raise if it is not on the allow-list."""
    normalised = normalise_content_type(content_type)
    if normalised not in ALLOWED_CONTENT_TYPES:
        allowed = ", ".join(sorted(ALLOWED_CONTENT_TYPES))
        raise TransferValidationError(
            f"content_type {content_type!r} is not supported; allowed types: {allowed}."
        )
    return normalised


def _looks_like_svg(head: bytes) -> bool:
    """True when ``head`` is an XML/SVG document whose root element is ``<svg``."""
    try:
        text = head.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        # A multi-byte character may be cut at the sniff boundary; decode
        # leniently in that case — the structural check below still applies.
        text = head.decode("utf-8-sig", errors="ignore")
    text = text.lstrip()
    # Skip the prolog: XML declaration, comments, doctype, processing
    # instructions — anything that precedes the root element.
    while text.startswith("<?") or text.startswith("<!"):
        if text.startswith("<!--"):
            end = text.find("-->")
            if end == -1:
                return False
            text = text[end + 3 :].lstrip()
            continue
        end = text.find(">")
        if end == -1:
            return False
        text = text[end + 1 :].lstrip()
    return text[:4].lower() == "<svg" and (len(text) == 4 or not text[4].isalnum())


def sniff_content_type(data: bytes) -> str | None:
    """Identify an allow-listed image type from its magic bytes.

    Returns ``None`` when the bytes are not one of the accepted formats.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if _looks_like_svg(data[:_SVG_SNIFF_BYTES]):
        return "image/svg+xml"
    return None


def parse_sha256_hex(value: str) -> str:
    """Validate a hex SHA-256 digest and return it lower-cased."""
    candidate = value.strip()
    if not _SHA256_HEX.match(candidate):
        raise TransferValidationError(
            "sha256 must be the 64-character hex SHA-256 of the file "
            "(e.g. the first field of `shasum -a 256 <file>`)."
        )
    return candidate.lower()


def sha256_hex_to_b64(sha256_hex: str) -> str:
    """Hex digest → the base64 form S3's ``x-amz-checksum-sha256`` uses."""
    return base64.b64encode(binascii.unhexlify(sha256_hex)).decode("ascii")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_image_bytes(
    data: bytes,
    *,
    max_bytes: int,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    declared_type: str | None = None,
) -> tuple[str, str]:
    """Run the size / checksum / magic-byte checks over ``data``.

    Returns ``(content_type, sha256_hex)`` where ``content_type`` is the
    sniffed type. Raises ``TransferValidationError`` naming the first
    check that failed.
    """
    if len(data) == 0:
        raise TransferValidationError("the file is empty.")
    if len(data) > max_bytes:
        raise TransferValidationError(
            f"the file is {len(data)} bytes; the limit is {max_bytes} bytes."
        )
    if expected_size is not None and len(data) != expected_size:
        raise TransferValidationError(
            f"size mismatch: declared {expected_size} bytes, received {len(data)}."
        )
    digest = sha256_hex(data)
    if expected_sha256 is not None and digest != expected_sha256:
        raise TransferValidationError(
            f"sha256 mismatch: declared {expected_sha256}, received {digest}."
        )
    sniffed = sniff_content_type(data)
    if sniffed is None:
        allowed = ", ".join(sorted(ALLOWED_CONTENT_TYPES))
        raise TransferValidationError(
            f"the file content is not a supported image (allowed: {allowed})."
        )
    if declared_type is not None and sniffed != declared_type:
        raise TransferValidationError(
            f"content type mismatch: declared {declared_type}, but the file is {sniffed}."
        )
    return sniffed, digest


def download_filename(key: str, content_type: str) -> str:
    """A safe attachment filename derived from the memory key.

    Keeps the last path segment, replaces anything outside
    ``[A-Za-z0-9._-]`` (quotes included, so the Content-Disposition
    header can't be broken), trims leading/trailing ``.``, ``_`` and
    ``-`` and makes sure the extension matches the content type.
    """
    base = key.rstrip("/").rsplit("/", 1)[-1]
    # Leading "-" would make the name read as an option to curl/shasum.
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._-") or "file"
    safe = safe[:100]
    ext = _EXTENSIONS.get(content_type, "")
    lower = safe.lower()
    has_ext = lower.endswith(ext) or (ext == ".jpg" and lower.endswith(".jpeg"))
    if ext and not has_ext:
        safe += ext
    return safe


def default_blob_ttl_seconds() -> int:
    """Default expiry for transferred files; ``HIVE_BLOB_DEFAULT_TTL_SECONDS``."""
    return int(os.environ.get("HIVE_BLOB_DEFAULT_TTL_SECONDS", str(DEFAULT_BLOB_TTL_SECONDS)))


def resolve_expiry(ttl_seconds: int | None, pin: bool) -> datetime | None:
    """Expiry for a transferred file: pinned → never, else TTL or the default."""
    if pin:
        if ttl_seconds is not None:
            raise TransferValidationError("pass either pin=true or ttl_seconds, not both.")
        return None
    seconds = default_blob_ttl_seconds() if ttl_seconds is None else ttl_seconds
    if seconds <= 0:
        raise TransferValidationError("ttl_seconds must be a positive number of seconds.")
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)
