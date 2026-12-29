"""Host sensors on an AMD APU: power, temperatures, GPU load and clock, CPU load, RAM and GTT, and what a
cgroup's processes hold of the last two.

Reads sysfs and procfs only, so it needs no root. The hwmon sensors are found by driver name, since hwmon
indices are not stable across boots. A sensor that is missing, or that fails to read, comes back as `None`,
so the page shows a blank rather than the sampler failing.
"""

import os
import pathlib

__all__ = ["find_hwmon",
           "parse_proc_stat", "parse_meminfo",
           "parse_flat_keyed", "parse_drm_fdinfo", "cgroup_memory",
           "parse_pressure", "io_pressure",
           "cpu_cores",
           "make_sampler"]


def find_hwmon(name, *, root="/"):
    """Return the hwmon directory whose `name` file says `name`, or `None`."""
    for d in sorted(pathlib.Path(root, "sys/class/hwmon").glob("hwmon*")):
        try:
            if (d / "name").read_text().strip() == name:
                return d
        except OSError:
            continue
    return None


def _read_int(path):
    if path is None:
        return None
    try:
        return int(pathlib.Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def _scale(value, divisor):
    return None if value is None else value / divisor


def parse_proc_stat(text):
    """Return `{name: (busy, total)}` jiffies for the `cpu` lines of /proc/stat.

    `"cpu"` is the whole machine, `"cpu0"`, `"cpu1"`, ... each hardware thread. Busy is everything except
    idle and iowait. Guest time is already counted in user and nice, so it is left out of the total rather
    than counted twice. A line that does not parse is skipped.
    """
    stats = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("cpu"):
            continue
        try:
            values = [int(v) for v in fields[1:9]]  # user nice system idle iowait irq softirq steal
        except ValueError:
            continue
        if len(values) < 4:
            continue
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        stats[fields[0]] = (total - idle, total)
    return stats


def _busy_pct(before, now):
    if before is None or now is None or now[1] <= before[1]:
        return None
    return 100.0 * (now[0] - before[0]) / (now[1] - before[1])


def parse_meminfo(text):
    """Return `{key: bytes}` for the `kB` lines of /proc/meminfo."""
    info = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        fields = rest.split()
        if len(fields) == 2 and fields[1] == "kB":
            try:
                info[key] = int(fields[0]) * 1024
            except ValueError:
                continue
    return info


def parse_flat_keyed(text):
    """Return `{key: int}` for the `key value` lines of a cgroup file such as `memory.stat`."""
    values = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        try:
            values[key] = int(value)
        except ValueError:
            continue
    return values


_SIZE_UNITS = {"": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}


def parse_drm_fdinfo(text):
    """The GTT a DRM client holds, from a `/proc/<pid>/fdinfo/<fd>` entry: `((device, client id), bytes)`, or
    `None` for a file that is not a DRM client or gives no GTT figure.

    Several file descriptors, in one process or several, may share one client, hence the key.
    """
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    client = fields.get("drm-client-id")
    # `drm-resident-gtt` is the current name; older kernels give only `drm-memory-gtt`.
    size = fields.get("drm-resident-gtt", fields.get("drm-memory-gtt"))
    if client is None or size is None:
        return None
    number, _, unit = size.partition(" ")
    try:
        return (fields.get("drm-pdev", ""), client), int(number) * _SIZE_UNITS[unit]
    except (ValueError, KeyError):
        return None


def cgroup_memory(cgroup, *, root="/"):
    """What the processes of a cgroup hold, in bytes: `{"ram": ..., "cache": ..., "gtt": ...}`, or `None` if the
    cgroup is gone.

    `cgroup` is the path as `/proc/<pid>/cgroup` and systemd's `ControlGroup` give it. `ram` is the anonymous
    memory charged to the cgroup, `cache` the page cache. GTT is not charged to cgroups, so it is summed over
    the DRM clients of the processes in the cgroup and below it, each client once.
    """
    directory = pathlib.Path(root, "sys/fs/cgroup", cgroup.lstrip("/"))
    try:
        stat = parse_flat_keyed((directory / "memory.stat").read_text())
    except OSError:
        return None
    clients = {}
    for procs in directory.rglob("cgroup.procs"):
        try:
            pids = procs.read_text().split()
        except OSError:
            continue
        for pid in pids:
            fds = pathlib.Path(root, "proc", pid, "fd")
            try:
                names = os.listdir(fds)
            except OSError:   # the process has exited
                continue
            for name in names:
                try:
                    # A browser holds hundreds of descriptors; only the GPU's are worth opening.
                    if not os.readlink(fds / name).startswith("/dev/dri/"):
                        continue
                    maybe_client = parse_drm_fdinfo(pathlib.Path(root, "proc", pid, "fdinfo", name).read_text())
                except OSError:
                    continue
                if maybe_client is not None:
                    clients[maybe_client[0]] = maybe_client[1]
    return {"ram": stat.get("anon", 0), "cache": stat.get("file", 0), "gtt": sum(clients.values())}


def parse_pressure(text):
    """The `some avg10` of a `/proc/pressure/*` file: the percentage of the last 10 s in which at least one task
    waited for the resource. `None` if the text has no such line."""
    for line in text.splitlines():
        kind, _, fields = line.partition(" ")
        if kind == "some":
            for field in fields.split():
                name, _, value = field.partition("=")
                if name == "avg10":
                    try:
                        return float(value)
                    except ValueError:
                        return None
    return None


def io_pressure(*, root="/"):
    """The machine's I/O pressure now, as `parse_pressure` gives it; `None` where the kernel does not report it."""
    try:
        return parse_pressure(pathlib.Path(root, "proc/pressure/io").read_text())
    except OSError:
        return None


def cpu_cores(*, root="/"):
    """The hardware threads grouped by physical core: a list of cores, each a sorted list of CPU numbers.

    Threads share a core when their sysfs `topology` gives the same package, die and core ID. Cores are
    ordered by their lowest CPU number. A CPU whose core ID cannot be read counts as a core of its own.
    """
    cores = {}
    for d in pathlib.Path(root, "sys/devices/system/cpu").glob("cpu[0-9]*"):
        cpu = int(d.name[3:])
        ids = tuple(_read_int(d / "topology" / name) for name in ("physical_package_id", "die_id", "core_id"))
        cores.setdefault(ids if ids[2] is not None else ("alone", cpu), []).append(cpu)
    return sorted((sorted(threads) for threads in cores.values()), key=min)


def make_sampler(*, root="/"):
    """Locate the sensors once, and return a function that takes one sample as a dict.

    The keys: `ppt_w` (socket power), `cpu_temp_c` (Tctl), `gpu_temp_c` (edge), `gpu_busy_pct`, `gpu_mhz`,
    `cpu_busy_pct`, `cpu_thread_pct`, `load1`, `ram_used_gib` (total less available), `ram_total_gib`,
    `ram_available_gib`, the RAM by kind (`ram_free_gib`, `ram_programs_gib`, `ram_cache_gib` for the page
    cache, `ram_kernel_gib` for the rest), `gtt_used_gib`, `gtt_total_gib`; GTT is RAM too, the part of it
    the GPU has mapped, and the five kinds sum to the total. Any of them may be `None`. `cpu_busy_pct` is the share of CPU time spent busy since the
    previous sample, so the first sample has `None` there; `cpu_thread_pct` is the same per hardware thread,
    a dict from CPU number to percentage, `None` for a thread that has no figure.

    `root` relocates every path, for testing against a fake tree.
    """
    root = pathlib.Path(root)
    amdgpu = find_hwmon("amdgpu", root=root)
    k10temp = find_hwmon("k10temp", root=root)
    # The DRM device behind the amdgpu hwmon holds gpu_busy_percent and the GTT counters.
    device = (amdgpu / "device") if amdgpu is not None else None
    proc = root / "proc"

    def at(base, name):
        return None if base is None else base / name

    previous = {}  # name -> (busy, total) jiffies at the last sample

    def cpu_busy():
        """`(whole machine %, [per thread %])` since the last call."""
        nonlocal previous
        try:
            now = parse_proc_stat((proc / "stat").read_text())
        except OSError:
            now = {}
        before, previous = previous, now
        per_thread = {int(name[3:]): _busy_pct(before.get(name), stat)
                      for name, stat in now.items() if name[3:].isdigit()}
        return _busy_pct(before.get("cpu"), now.get("cpu")), (per_thread or None)

    def load1():
        try:
            return float((proc / "loadavg").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def sample():
        cpu_pct, thread_pct = cpu_busy()
        try:
            meminfo = parse_meminfo((proc / "meminfo").read_text())
        except OSError:
            meminfo = {}
        ram_total = meminfo.get("MemTotal")
        ram_available = meminfo.get("MemAvailable")
        gtt_used = _read_int(at(device, "mem_info_gtt_used"))
        free, programs = meminfo.get("MemFree"), meminfo.get("AnonPages")
        cache = (meminfo["Cached"] + meminfo.get("Buffers", 0)) if "Cached" in meminfo else None
        # GTT pages are the driver's own, in none of meminfo's categories, so the kernel's share is what remains
        # once those and GTT are taken from the total. Checked on the AI server 2026-11-30: GTT, programs, page
        # cache, slab and free summed to within 0.5 GiB of the total.
        parts = (ram_total, free, programs, cache, gtt_used)
        kernel = (max(0, ram_total - free - programs - cache - gtt_used)
                  if all(part is not None for part in parts) else None)
        return {
            "ppt_w": _scale(_read_int(at(amdgpu, "power1_input")), 1e6),        # µW
            "cpu_temp_c": _scale(_read_int(at(k10temp, "temp1_input")), 1e3),   # m°C
            "gpu_temp_c": _scale(_read_int(at(amdgpu, "temp1_input")), 1e3),
            "gpu_busy_pct": _read_int(at(device, "gpu_busy_percent")),
            "gpu_mhz": _scale(_read_int(at(amdgpu, "freq1_input")), 1e6),       # Hz
            "cpu_busy_pct": cpu_pct,
            "cpu_thread_pct": thread_pct,
            "load1": load1(),
            "ram_used_gib": (_scale(ram_total - ram_available, 2**30)
                             if ram_total is not None and ram_available is not None else None),
            "ram_total_gib": _scale(ram_total, 2**30),
            "ram_available_gib": _scale(ram_available, 2**30),
            "ram_free_gib": _scale(free, 2**30),
            "ram_programs_gib": _scale(programs, 2**30),
            "ram_cache_gib": _scale(cache, 2**30),
            "ram_kernel_gib": _scale(kernel, 2**30),
            "gtt_used_gib": _scale(gtt_used, 2**30),
            "gtt_total_gib": _scale(_read_int(at(device, "mem_info_gtt_total")), 2**30),
        }

    return sample
