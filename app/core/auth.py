"""HTTP Basic over HTTPS, backed by a salted Argon2id password hash.

Only a genuinely unconfigured installation permits direct localhost access.
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict, deque
from threading import Lock

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from . import config

_basic = HTTPBasic(auto_error=False)
# Bound simultaneous memory-hard checks; Basic auth verifies each request.
MAX_PARALLEL_CHECKS = 4
_verify_lock = Lock()
_in_flight: dict[str, int] = {}
_password_hasher = PasswordHasher()


LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-forwarded-host", "x-real-ip", "tailscale-user-login")
LOCAL_NAMES = {"localhost", "127.0.0.1", "[::1]", "testserver"}

# Lockout: this many wrong passwords from one client within the window means 429 until it passes.
MAX_FAILS, FAIL_WINDOW_S = 10, 15 * 60
_fails: dict[str, deque] = defaultdict(deque)
log = logging.getLogger("auth")


def _client_key(request: Request) -> str:
    """Who is guessing. Behind tailscale serve every request comes from 127.0.0.1,
    so use the forwarded address it adds (only trusted from a local proxy). The proxy
    appends the real address, so take the last entry: earlier ones can be faked."""
    host = request.client.host if request.client else "?"
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[-1].strip() if host in LOCAL_HOSTS and fwd else host


def _recent_failures(key: str, now: float) -> int:
    q = _fails.get(key)
    while q and now - q[0] > FAIL_WINDOW_S:
        q.popleft()
    if not q:
        _fails.pop(key, None)
    return len(q) if q else 0


def require_user(request: Request, creds: HTTPBasicCredentials | None = Depends(_basic)) -> str:
    encoded = config.APP_PASSWORD_HASH
    if not encoded:
        if config.LEGACY_PASSWORD_CONFIGURED:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Migrate the dashboard to APP_PASSWORD_HASH.")
        # A proxy on this machine (tailscale serve) also connects from 127.0.0.1,
        # so a forwarded request counts as network traffic, not local use.
        # A page on another site can point its own hostname at 127.0.0.1 (DNS rebinding),
        # so the Host header must also be this machine.
        proxied = any(h in request.headers for h in PROXY_HEADERS)
        host_name = re.sub(r":\d+$", "", request.headers.get("host", ""))
        if request.client and request.client.host in LOCAL_HOSTS and not proxied and host_name in LOCAL_NAMES:
            return "local"
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Set APP_PASSWORD_HASH before exposing this app to a network.")
    if not creds:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": "Basic"})
    if not encoded.startswith("$argon2id$"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Dashboard password hash is invalid.")
    key = _client_key(request)
    with _verify_lock:
        failures = _recent_failures(key, time.monotonic())
        pending = _in_flight.get(key, 0)
        if failures >= MAX_FAILS:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong passwords. Try again later.")
        if failures + pending >= MAX_FAILS or sum(_in_flight.values()) >= MAX_PARALLEL_CHECKS:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Login verification busy. Try again.",
                                headers={"Retry-After": "1"})
        _in_flight[key] = pending + 1

    mismatch = False
    try:
        if _password_hasher.verify(encoded, creds.password):
            return creds.username or "me"
    except VerifyMismatchError:
        mismatch = True
    except (InvalidHashError, VerificationError):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Dashboard password hash is invalid.") from None
    finally:
        with _verify_lock:
            if mismatch:
                _fails[key].append(time.monotonic())
                failures = len(_fails[key])
            if _in_flight[key] == 1:
                del _in_flight[key]
            else:
                _in_flight[key] -= 1
    log.warning("wrong password from %s (%d in 15 min)", key, failures)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": "Basic"})
