"""Process-wide stale-while-revalidate DNS cache for D1's K8s ndots:5 resolver.

On D1 (`options ndots:5 attempts:2 timeout:1`), uncached resolutions of `rlenv.baidu-int.com` and
`yy.dbh.baidu-int.com` try 3 K8s search suffixes first and intermittently fail with `EAI_AGAIN`.
This wrapper resolves multi-label non-cluster FQDNs with a trailing dot first (1 UDP query instead
of 4), caches positive answers for 300 s, retries transient `socket.gaierror`, and falls back to
last-known-good addresses when UDP DNS briefly drops packets.
"""
from __future__ import annotations

import ipaddress
import socket
import threading
import time
from typing import Any

_LOCK = threading.Lock()
_CACHE: dict[tuple[Any, ...], tuple[float, list[Any]]] = {}
_INSTALLED = False
_ORIG_GETADDRINFO = socket.getaddrinfo
FRESH_TTL = 300.0


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _fqdn_first(host: Any) -> list[Any]:
    if not isinstance(host, str) or not host or host == "localhost" or host.endswith(".") or _is_ip(host):
        return [host]
    if "." in host and not host.endswith(".local"):
        return [host + ".", host]
    return [host]


def _cached_getaddrinfo(host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0):
    if not isinstance(host, str) or not host or _is_ip(host):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
    key = (host.rstrip(".").lower(), port, family, type, proto, flags)
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit is not None and now - hit[0] < FRESH_TTL:
        return list(hit[1])
    last_err: Exception | None = None
    candidates = _fqdn_first(host)
    for attempt in range(4):
        for cand in candidates:
            try:
                res = _ORIG_GETADDRINFO(cand, port, family, type, proto, flags)
                if res:
                    with _LOCK:
                        _CACHE[key] = (time.monotonic(), res)
                    return list(res)
            except socket.gaierror as err:
                last_err = err
                continue
        if hit is not None:
            return list(hit[1])
        if attempt < 3:
            time.sleep(0.2 * (attempt + 1))
    if hit is not None:
        return list(hit[1])
    assert last_err is not None
    raise last_err


def install() -> None:
    global _INSTALLED
    with _LOCK:
        if _INSTALLED:
            return
        socket.getaddrinfo = _cached_getaddrinfo  # type: ignore[assignment]
        _INSTALLED = True
