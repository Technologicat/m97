"""Network traffic: what each network interface carries, live and per day.

Only interfaces backed by hardware count, those with a `device` link in sysfs: Ethernet, Wi-Fi, a USB modem.
Virtual ones (a container's veth, a bridge, a VPN tunnel) carry traffic that also crosses a physical
interface, and counting them would count it twice. Loopback is virtual too.

The kernel's byte counters run from when the interface was created, so the traffic between two samples is
the difference between them. The per-day tally sits in the usage tally (see `usage`), under each day's
`"traffic"`: `{interface: {"down_bytes": …, "up_bytes": …}}`.
"""

import logging
import pathlib
import subprocess

__all__ = ["parse_net_dev", "read_interfaces", "read_boot_id",
           "deltas", "rates", "account",
           "parse_active_wifi", "wifi_ssids",
           "format_rate", "format_bytes"]

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------------
# Reading

def parse_net_dev(text):
    """Parse `/proc/net/dev` into `{interface: (bytes received, bytes sent)}`. A line that does not parse is
    skipped."""
    counters = {}
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        fields = rest.split()
        if not sep or len(fields) < 9:   # the two header lines have no colon, or too few fields
            continue
        try:
            counters[name.strip()] = (int(fields[0]), int(fields[8]))
        except ValueError:
            continue
    return counters


def read_interfaces(*, root="/"):
    """The physical interfaces and their counters: `{name: {"up": bool, "wireless": bool, "down_bytes": int,
    "up_bytes": int}}`.

    `up` is the kernel's operational state, so an Ethernet port with no cable is down even though it is
    enabled. Empty if `/proc/net/dev` cannot be read. `root` relocates every path, for testing.
    """
    root = pathlib.Path(root)
    try:
        counters = parse_net_dev((root / "proc/net/dev").read_text())
    except OSError:
        return {}
    interfaces = {}
    for name, (received, sent) in counters.items():
        sysfs = root / "sys/class/net" / name
        if not (sysfs / "device").exists():
            continue
        try:
            up = (sysfs / "operstate").read_text().strip() == "up"
        except OSError:
            up = False
        interfaces[name] = {"up": up, "wireless": (sysfs / "wireless").exists(),
                            "down_bytes": received, "up_bytes": sent}
    return interfaces


def read_boot_id(*, root="/"):
    """The kernel's ID of this boot, or `None`. Counters saved under one boot ID continue under the same one."""
    try:
        return pathlib.Path(root, "proc/sys/kernel/random/boot_id").read_text().strip() or None
    except OSError:
        return None


# --------------------------------------------------------------------------------
# Counting

def deltas(previous, now):
    """The bytes each interface carried between two readings: `{name: (down, up)}`.

    `previous` and `now` map an interface to its `(down, up)` counters. An interface missing from `previous`
    has been created since, so all of its count is new; so is a counter that went backwards, which means the
    interface was removed and created again (a USB adapter unplugged and plugged back in).
    """
    result = {}
    for name, counters in now.items():
        before = previous.get(name, (0, 0))
        result[name] = tuple(c - b if c >= b else c for b, c in zip(before, counters))
    return result


def rates(previous, now, seconds):
    """`deltas` as bits per second over `seconds`: `{name: (down, up)}`; `{}` for no time elapsed."""
    if seconds <= 0:
        return {}
    return {name: (8 * down / seconds, 8 * up / seconds) for name, (down, up) in deltas(previous, now).items()}


def account(day, carried):
    """One day's tally with traffic added. Returns a new dict; `day` (or `None`, for a new day) is untouched.

    `carried` maps an interface to the `(down, up)` bytes to add, as `deltas` gives them. An interface that
    carried nothing is not added.
    """
    day = dict(day or {})
    traffic = {name: dict(figures) for name, figures in day.get("traffic", {}).items()}
    for name, (down, up) in carried.items():
        if not (down or up):
            continue
        figures = traffic.setdefault(name, {"down_bytes": 0, "up_bytes": 0})
        figures["down_bytes"] += down
        figures["up_bytes"] += up
    if traffic:
        day["traffic"] = traffic
    return day


# --------------------------------------------------------------------------------
# Wi-Fi network names

def _unescape(value):
    """Undo nmcli's terse-mode escaping, a backslash before `:` and `\\`."""
    out, chars = [], iter(value)
    for char in chars:
        out.append(next(chars, "") if char == "\\" else char)
    return "".join(out)


def parse_active_wifi(text):
    """Parse `nmcli -t -f UUID,TYPE,DEVICE connection show --active` into `[(uuid, device)]` for Wi-Fi."""
    found = []
    for line in text.splitlines():
        fields = line.split(":")
        if len(fields) == 3 and fields[1] == "802-11-wireless" and fields[0] and fields[2]:
            found.append((fields[0], fields[2]))
    return found


def wifi_ssids():
    """The network name each Wi-Fi interface is connected to: `{device: ssid}`.

    Asks NetworkManager about the active connections, so nothing is scanned. Empty if NetworkManager is not
    there or does not answer.
    """
    def nmcli(*args):
        result = subprocess.run(["nmcli", "-t", *args], capture_output=True, text=True, timeout=5)
        result.check_returncode()
        return result.stdout

    try:
        return {device: _unescape(nmcli("-g", "802-11-wireless.ssid", "connection", "show", uuid).strip())
                for uuid, device in parse_active_wifi(nmcli("-f", "UUID,TYPE,DEVICE", "connection", "show",
                                                            "--active"))}
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"could not ask NetworkManager for the Wi-Fi network names: {exc}")
        return {}


# --------------------------------------------------------------------------------
# Text

_PREFIXES = ("", "k", "M", "G", "T", "P")


def _si(value, unit):
    """`value` with an SI prefix, three significant digits: `999 kbit/s`, `1.20 Mbit/s`, `12.0 GB`."""
    i = 0
    while abs(value) >= 999.5 and i < len(_PREFIXES) - 1:
        value /= 1000
        i += 1
    decimals = 0 if (i == 0 or abs(value) >= 99.95) else (1 if abs(value) >= 9.995 else 2)
    return f"{value:.{decimals}f} {_PREFIXES[i]}{unit}"


def format_rate(maybe_bits_per_s):
    """A rate in bits per second as text, `–` for `None`."""
    return "–" if maybe_bits_per_s is None else _si(maybe_bits_per_s, "bit/s")


def format_bytes(maybe_bytes):
    """A byte count as text, in SI units (`1.28 GB`, not GiB), `–` for `None`."""
    return "–" if maybe_bytes is None else _si(maybe_bytes, "B")
