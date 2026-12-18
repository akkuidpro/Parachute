"""The only way Parachute talks to the network.

Every HTTP client comes from `client()`, which refuses any host that is not
OpenAI's sign-in or API host, or the local server set in config.
"""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

from parachute import __version__

OPENAI_HOSTS = frozenset({"auth.openai.com", "api.openai.com"})
USER_AGENT = f"Parachute/{__version__}"

_extra_hosts: set[str] = set()


class BlockedHostError(RuntimeError):
    pass


def allow_local_server(base_url: str) -> None:
    host = urlparse(base_url).hostname
    if host:
        _extra_hosts.add(host.lower())


def allowed(host: str) -> bool:
    host = host.lower()
    return host in OPENAI_HOSTS or host in _extra_hosts


def _guard(request: httpx.Request) -> None:
    if not allowed(request.url.host):
        raise BlockedHostError(f"Blocked a network call to {request.url.host}: not OpenAI or your local server.")


def client(timeout: float = 30.0, **kwargs) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
        event_hooks={"request": [_guard]},
        follow_redirects=False,
        **kwargs,
    )


# ---------------------------------------------------------------- process-wide guard
# A Python audit hook sees every host name this process tries to look up, whatever
# library does it. Anything that is not OpenAI, the configured local server, this PC
# or a proxy from the environment is refused before a connection is made.

_guard_installed = False
guard_enabled = False
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _proxy_hosts() -> set[str]:
    import os

    hosts = set()
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        value = os.environ.get(var)
        if value:
            host = urlparse(value if "://" in value else f"http://{value}").hostname
            if host:
                hosts.add(host.lower())
    return hosts


def host_allowed_by_guard(host) -> bool:
    if host is None:
        return True  # local bind / wildcard lookups
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).lower().strip("[]")
    return allowed(host) or host in _LOOPBACK or host.startswith("127.") or host in _proxy_hosts()


def install_guard() -> None:
    """Turn on the process-wide guard (idempotent)."""
    import sys

    global _guard_installed, guard_enabled
    guard_enabled = True
    if _guard_installed:
        return

    def hook(event: str, args: tuple) -> None:
        if guard_enabled and event == "socket.getaddrinfo" and not host_allowed_by_guard(args[0]):
            raise BlockedHostError(f"Blocked a network call to {args[0]}: not OpenAI or your local server.")

    sys.addaudithook(hook)
    _guard_installed = True
