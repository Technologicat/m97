"""Who may press the buttons: anyone while the machine is on a trusted network, and elsewhere whoever knows the PIN.

Viewing is always open; only starting and stopping services is gated. The `m97 gufo` and `m97 openwebui`
commands are allowed instead from the machine itself (`is_local`), by the user m97 runs as: they send a token
that m97 writes at each start to a file only that user can read. A trusted network is recognized by the
UUID of the NetworkManager connection the machine is using, optionally narrowed by a subnet. NetworkManager
offers a saved Wi-Fi profile only to an access point with the same SSID *and* compatible security, so a WPA
profile is not matched by an open network that borrows its name.
"""

import dataclasses
import hmac
import ipaddress
import logging
import os
import pathlib
import secrets
import subprocess
import time

__all__ = ["active_connections", "parse_active_connections", "parse_addresses", "network_started",
           "trusted_network",
           "pin_matches", "make_rate_limiter",
           "Decision", "decide",
           "is_local",
           "token_path", "write_token", "read_token", "token_matches"]

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------------
# What network the machine is on

def parse_active_connections(text):
    """Parse `nmcli -t -f UUID,DEVICE connection show --active` into a list of `(uuid, device)`."""
    connections = []
    for line in text.splitlines():
        uuid, sep, device = line.partition(":")
        if sep and uuid:
            connections.append((uuid, device))
    return connections


def parse_addresses(text):
    """Parse `nmcli -g IP4.ADDRESS device show <dev>` into a list of `ipaddress.IPv4Interface`.

    nmcli separates several addresses with ` | `; anything that is not an address is skipped.
    """
    addresses = []
    for item in text.replace("|", "\n").split():
        try:
            addresses.append(ipaddress.ip_interface(item))
        except ValueError:
            continue
    return addresses


def _nmcli(*args):
    result = subprocess.run(["nmcli", "-t", *args], capture_output=True, text=True, timeout=5)
    result.check_returncode()
    return result.stdout


def active_connections():
    """Return the machine's active NetworkManager connections as a list of `(uuid, [addresses])`.

    Empty if NetworkManager is not there or does not answer, which makes every network untrusted.
    """
    try:
        connections = parse_active_connections(_nmcli("-f", "UUID,DEVICE", "connection", "show", "--active"))
        return [(uuid, parse_addresses(_nmcli("-g", "IP4.ADDRESS", "device", "show", device)) if device else [])
                for uuid, device in connections]
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"could not ask NetworkManager for the active connections, so no network is trusted: {exc}")
        return []


def network_started(timeout):
    """Wait until NetworkManager has finished bringing up the connections it starts at boot; at once if it has.

    Returns whether it finished within `timeout` seconds. `False` also if NetworkManager is not there to ask.
    """
    # Which network is trusted is decided from the active connections, so a decision taken while some are
    # still coming up can go the wrong way: one connection up, the trusted one a few seconds behind it.
    try:
        result = subprocess.run(["nm-online", "--wait-for-startup", "--quiet", "--timeout", str(int(timeout))],
                                capture_output=True, text=True, timeout=timeout + 5)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"could not ask NetworkManager whether its startup is complete: {exc}")
        return False
    return result.returncode == 0


def trusted_network(networks, connections):
    """Return the name of the trusted network the machine is on, or `None`.

    `networks` is the `access.trusted_networks` setting: a list of tables with `name`, `connections` (a list
    of connection UUIDs) and optionally `subnet`. `connections` is what `active_connections` returns. A
    network matches when one of its UUIDs is active and, if it names a subnet, that connection has an
    address inside it.
    """
    for network in networks:
        uuids = set(network.get("connections", []))
        maybe_subnet = network.get("subnet")
        try:
            subnet = ipaddress.ip_network(maybe_subnet, strict=False) if maybe_subnet else None
        except ValueError:
            logger.warning(f"trusted network {network.get('name')!r}: `subnet` {maybe_subnet!r} is not a subnet, "
                           f"so the network never matches")
            continue
        for uuid, addresses in connections:
            if uuid not in uuids:
                continue
            if subnet is None or any(address.ip in subnet for address in addresses):
                return network.get("name") or uuid
    return None


# --------------------------------------------------------------------------------
# The PIN

def pin_matches(configured, given):
    """Whether `given` is the configured PIN. An empty configured PIN matches nothing."""
    if not configured:
        return False
    return hmac.compare_digest(configured.encode("utf-8"), (given or "").encode("utf-8"))


def make_rate_limiter(*, max_failures=5, window=300.0, clock=time.monotonic):
    """Make a limiter for wrong PINs: at most `max_failures` per client within `window` seconds.

    Returns `(allowed, record_failure)`. `allowed(client)` says whether the client may try now;
    `record_failure(client)` counts a wrong PIN. `client` is any hashable key, e.g. the client's address.
    """
    # Against a four-digit PIN: 10^4 values, so 5,000 guesses on average; at the defaults, one guess a minute,
    # that is 5,000 min ≈ 3.5 days per address, and a week to exhaust the space.
    failures = {}  # client -> monotonic times of recent failures

    def recent(client):
        now = clock()
        times = [t for t in failures.get(client, []) if now - t < window]
        if times:
            failures[client] = times
        else:
            failures.pop(client, None)
        return times

    def allowed(client):
        return len(recent(client)) < max_failures

    def record_failure(client):
        failures.setdefault(client, []).append(clock())

    return allowed, record_failure


# --------------------------------------------------------------------------------
# The decision the page shows

@dataclasses.dataclass(frozen=True, kw_only=True)
class Decision:
    """Whether the buttons are open, and a sentence for the page saying why.

    `allowed`: open without a PIN. `pin_required`: a PIN would open them. Both false: locked, and `reason`
    says what to configure. `network`: the name of the trusted network the machine is on, or `None`.
    """
    allowed: bool
    pin_required: bool
    reason: str
    network: str | None = None


def decide(access_settings, connections):
    """Decide whether the buttons are open, given the `access` settings and the active connections."""
    name = trusted_network(access_settings.get("trusted_networks", []), connections)
    if name is not None:
        return Decision(allowed=True, pin_required=False, reason=f"On the trusted network “{name}”.", network=name)
    if access_settings.get("pin"):
        return Decision(allowed=False, pin_required=True,
                        reason="Not on a trusted network: enter the PIN to use the buttons.")
    return Decision(allowed=False, pin_required=False,
                    reason="Locked: this machine is not on a trusted network, and no PIN is set. To use the buttons "
                           "here, set `pin` under `[access]` in ~/.config/m97/settings.toml, or add this network "
                           "to `trusted_networks` there.")


# --------------------------------------------------------------------------------
# The command line

def is_local(host):
    """Whether a request from `host`, a client address as text, comes from this machine: a loopback address.
    Anything that is not an IP address counts as remote."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except (TypeError, ValueError):
        return False


def token_path(state_path):
    """Where the token goes: `control-token` beside the state file `state_path`."""
    return pathlib.Path(state_path).with_name("control-token")


def write_token(path):
    """Write a fresh random token to `path`, readable by this user only, and return it.

    Written to a new file and renamed into place, so an existing file with looser permissions is replaced
    rather than reused.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    temporary.replace(path)
    return token


def read_token(path):
    """The token in `path`, or `None` if the file cannot be read."""
    try:
        return pathlib.Path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def token_matches(expected, given):
    """Whether `given` is the token m97 wrote. With no token written (`expected` empty), nothing matches."""
    if not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), (given or "").encode("utf-8"))
