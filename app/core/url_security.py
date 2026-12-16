"""SSRF-safe HTTP URL validation, redirect checking, and URL redaction utilities.

Adapted from Horizon's src/url_security.py pattern, with explicit allowlist support
for user-configured self-hosted services (e.g., self-hosted RSSHub).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Iterable, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_FEED_BYTES = 10 * 1024 * 1024  # 10 MiB
_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}


class UnsafeURLError(ValueError):
    """Raised when a URL targets an unsafe or non-public network resource."""


class ResponseTooLargeError(ValueError):
    """Raised when an HTTP response exceeds the configured byte limit."""


def _normalize_host(hostname: str) -> str:
    return hostname.rstrip(".").lower()


def is_local_url(url: str) -> bool:
    """Return True if URL targets localhost or a loopback IP address."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if not parsed.hostname:
        return False
    host = _normalize_host(parsed.hostname)
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        return False


def redact_url(url: str) -> str:
    """Strip embedded credentials, query strings, and fragments for safe logging."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def validate_http_url(
    url: str,
    *,
    allow_private_hosts: Iterable[str] = (),
) -> str:
    """Validate syntax, scheme, port, credentials, and localhost rules of an HTTP(S) URL."""
    if not url or not isinstance(url, str):
        raise UnsafeURLError("URL must be a non-empty string")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise UnsafeURLError(f"Invalid URL: {exc}") from exc

    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError("URL must use http or https")
    if not parsed.hostname:
        raise UnsafeURLError("URL has no hostname")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("URL must not contain embedded credentials")
    if port is not None and not 1 <= port <= 65535:
        raise UnsafeURLError("URL port is out of range")

    hostname = _normalize_host(parsed.hostname)
    allowed = {_normalize_host(h) for h in allow_private_hosts if h}
    if hostname not in allowed and (
        hostname == "localhost" or hostname.endswith(".localhost")
    ):
        raise UnsafeURLError("localhost destinations are not allowed")
    return url.strip()


async def _resolve_hostname(hostname: str, port: int) -> set[str]:
    try:
        literal = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        try:
            results = await asyncio.to_thread(
                socket.getaddrinfo,
                hostname,
                port,
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise UnsafeURLError(f"Could not resolve hostname: {hostname}") from exc
        return {str(result[4][0]) for result in results}
    return {str(literal)}


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_loopback
        and not ip.is_private
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


_PRIVATE_DOMAIN_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


async def validate_public_http_url(
    url: str,
    *,
    allow_private_hosts: Iterable[str] = (),
    via_proxy: bool = False,
) -> str:
    """Resolve hostname and require every returned IP to be globally routable.

    Hosts listed in `allow_private_hosts` bypass private/loopback IP rejection
    (intended for explicitly configured self-hosted services like RSSHub).

    When `via_proxy=True`, outbound connections resolve DNS on the remote proxy
    rather than locally. In that mode we still enforce strict scheme/credential/
    private-domain checks and reject any non-public IP literals, while skipping
    local DNS resolution (avoiding false blocks from DNS-poisoned Teredo
    `2001::/32` or Clash Fake-IP `198.18.0.0/15` responses).
    """
    cleaned = validate_http_url(url, allow_private_hosts=allow_private_hosts)
    parsed = urlsplit(cleaned)
    hostname = _normalize_host(parsed.hostname or "")
    allowed = {_normalize_host(h) for h in allow_private_hosts if h}
    if hostname in allowed:
        return cleaned

    if via_proxy:
        # Still block explicit IP literals pointing to non-public space
        try:
            ipaddress.ip_address(hostname.split("%", 1)[0])
        except ValueError:
            if any(hostname.endswith(sfx) for sfx in _PRIVATE_DOMAIN_SUFFIXES) or "." not in hostname:
                raise UnsafeURLError(f"Private/local hostname is not allowed: {hostname}")
            return cleaned
        if not _is_public_ip(hostname):
            raise UnsafeURLError(f"Destination resolves to a non-public address: {hostname}")
        return cleaned

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    addresses = await _resolve_hostname(hostname, port)
    if not addresses:
        raise UnsafeURLError(f"Hostname resolved to no addresses: {hostname}")

    for address in addresses:
        try:
            public = _is_public_ip(address)
        except ValueError as exc:
            raise UnsafeURLError(f"Resolver returned an invalid address: {address}") from exc
        if not public:
            raise UnsafeURLError(f"Destination resolves to a non-public address: {address}")
    return cleaned


def get_allowed_private_hosts(settings_obj) -> set[str]:
    """Build the set of explicitly trusted private hostnames from settings."""
    allowed: set[str] = set()
    extra = getattr(settings_obj, "ALLOWED_PRIVATE_HOSTS", None) or []
    for host in extra:
        if host and str(host).strip():
            allowed.add(_normalize_host(str(host).strip()))
    rsshub = getattr(settings_obj, "RSSHUB_BASE_URL", None) or ""
    if rsshub:
        try:
            parsed = urlsplit(rsshub)
            if parsed.hostname:
                allowed.add(_normalize_host(parsed.hostname))
        except ValueError:
            pass
    return allowed


def resolve_redirect_url(current_url: str, location: str) -> str:
    return urljoin(current_url, location)


def is_redirect_status(status_code: int) -> bool:
    return status_code in _REDIRECT_STATUS_CODES
