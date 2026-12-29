import pathlib

import pytest

from m97.sensors import (cgroup_memory, cpu_cores, io_pressure, make_sampler, parse_drm_fdinfo, parse_flat_keyed,
                         parse_meminfo, parse_pressure, parse_proc_stat)

STAT_1 = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 2 3 4 5 6 7 8 9 10\n"
STAT_2 = "cpu  160 0 70 900 70 0 0 0 0 0\n"   # +80 busy of +200 total
MEMINFO = "MemTotal:       129462172 kB\nMemFree:  1000 kB\nMemAvailable:   11726392 kB\nHugePages_Total: 0\n"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def tree(tmp_path):
    """A fake / with an amdgpu and a k10temp hwmon, as on a Strix Halo machine."""
    device = tmp_path / "sys/devices/pci0000:00/0000:bd:00.0"
    write(device / "gpu_busy_percent", "37\n")
    write(device / "mem_info_gtt_used", f"{104 * 2**30}\n")
    write(device / "mem_info_gtt_total", f"{116 * 2**30}\n")
    amdgpu = tmp_path / "sys/class/hwmon/hwmon3"
    write(amdgpu / "name", "amdgpu\n")
    write(amdgpu / "power1_input", "64000000\n")
    write(amdgpu / "temp1_input", "58000\n")
    write(amdgpu / "freq1_input", "2170000000\n")
    (amdgpu / "device").symlink_to(device)
    k10temp = tmp_path / "sys/class/hwmon/hwmon1"
    write(k10temp / "name", "k10temp\n")
    write(k10temp / "temp1_input", "59125\n")
    write(tmp_path / "proc/stat", STAT_1)
    write(tmp_path / "proc/meminfo", MEMINFO)
    write(tmp_path / "proc/loadavg", "0.42 0.30 0.20 1/900 12345\n")
    return tmp_path


def test_parse_proc_stat():
    stats = parse_proc_stat(STAT_1)
    assert stats["cpu"] == (150, 1000)
    assert stats["cpu0"] == (1 + 2 + 3 + 6 + 7 + 8, 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8)
    assert parse_proc_stat("intr 1 2 3\n") == {}
    assert parse_proc_stat("cpu  x y z\n") == {}


def test_parse_meminfo():
    info = parse_meminfo(MEMINFO)
    assert info["MemTotal"] == 129462172 * 1024
    assert "HugePages_Total" not in info          # no unit, so not a size


@pytest.mark.parametrize("as_type", [str, pathlib.Path])
def test_sample(tree, as_type):
    sample = make_sampler(root=as_type(tree))
    first = sample()
    assert first["ppt_w"] == 64.0
    assert first["cpu_temp_c"] == pytest.approx(59.125)
    assert first["gpu_temp_c"] == 58.0
    assert first["gpu_busy_pct"] == 37
    assert first["gpu_mhz"] == 2170.0
    assert first["gtt_used_gib"] == 104.0
    assert first["gtt_total_gib"] == 116.0
    assert first["load1"] == pytest.approx(0.42)
    assert first["ram_total_gib"] == pytest.approx(129462172 / 2**20)
    assert first["ram_used_gib"] == pytest.approx((129462172 - 11726392) / 2**20)
    assert first["cpu_busy_pct"] is None, "there is no previous sample to take a difference against"
    write(tree / "proc/stat", STAT_2)
    assert sample()["cpu_busy_pct"] == pytest.approx(40.0)


def test_per_thread(tree):
    write(tree / "proc/stat", "cpu  0 0 0 0 0 0 0 0\ncpu1 0 0 0 100 0 0 0 0\ncpu0 0 0 0 100 0 0 0 0\n")
    sample = make_sampler(root=tree)
    assert sample()["cpu_thread_pct"] == {0: None, 1: None}
    write(tree / "proc/stat", "cpu  0 0 0 0 0 0 0 0\ncpu1 50 0 0 150 0 0 0 0\ncpu0 25 0 0 175 0 0 0 0\n")
    assert sample()["cpu_thread_pct"] == {0: pytest.approx(25.0), 1: pytest.approx(50.0)}


def test_cpu_cores_group_siblings_whatever_the_numbering(tmp_path):
    # Siblings adjacent (0,1 and 2,3), core IDs not in CPU order, two packages, and one CPU with no topology.
    topology = {0: (0, 0, 4), 1: (0, 0, 4), 2: (0, 0, 0), 3: (0, 0, 0), 4: (1, 0, 4), 5: None}
    for cpu, ids in topology.items():
        d = tmp_path / f"sys/devices/system/cpu/cpu{cpu}/topology"
        d.mkdir(parents=True)
        if ids is not None:
            for name, value in zip(("physical_package_id", "die_id", "core_id"), ids):
                (d / name).write_text(f"{value}\n")
    (tmp_path / "sys/devices/system/cpu/cpufreq").mkdir()      # not a CPU
    assert cpu_cores(root=tmp_path) == [[0, 1], [2, 3], [4], [5]]


def test_missing_sensors_give_none(tmp_path):
    sample = make_sampler(root=tmp_path)            # an empty tree: no hwmon, no proc
    values = sample()
    assert all(value is None for value in values.values()), values


def test_unreadable_sensor_gives_none(tree):
    (tree / "sys/class/hwmon/hwmon3/power1_input").write_text("garbage\n")
    assert make_sampler(root=tree)()["ppt_w"] is None


def test_counter_reset_gives_none(tree):
    sample = make_sampler(root=tree)
    sample()
    write(tree / "proc/stat", "cpu  1 0 1 1 0 0 0 0 0 0\n")     # totals went backwards
    assert sample()["cpu_busy_pct"] is None


# --------------------------------------------------------------------------------
# RAM by kind, and what a cgroup holds

def test_ram_by_kind_sums_to_the_total(tree):
    gib = 2**20   # kB per GiB
    write(tree / "proc/meminfo", f"MemTotal: {123 * gib} kB\nMemFree: {4 * gib} kB\nMemAvailable: {11 * gib} kB\n"
                                 f"Buffers: {gib // 2} kB\nCached: {6 * gib} kB\nAnonPages: {5 * gib} kB\n")
    first = make_sampler(root=tree)()
    assert first["ram_free_gib"] == 4.0
    assert first["ram_available_gib"] == 11.0
    assert first["ram_programs_gib"] == 5.0
    assert first["ram_cache_gib"] == 6.5
    assert first["ram_kernel_gib"] == pytest.approx(123 - 4 - 5 - 6.5 - 104)
    kinds = ("ram_free_gib", "ram_programs_gib", "ram_cache_gib", "ram_kernel_gib", "gtt_used_gib")
    assert sum(first[kind] for kind in kinds) == pytest.approx(first["ram_total_gib"])


def test_ram_by_kind_is_none_without_its_figures(tree):
    first = make_sampler(root=tree)()   # the fixture's meminfo has no AnonPages nor Cached
    assert first["ram_programs_gib"] is None and first["ram_cache_gib"] is None and first["ram_kernel_gib"] is None
    assert first["ram_free_gib"] is not None


def test_parse_flat_keyed():
    assert parse_flat_keyed("anon 7\nfile 3\nbogus x\n") == {"anon": 7, "file": 3}


DRM_FDINFO = ("drm-driver:\tamdgpu\ndrm-client-id:\t16\ndrm-pdev:\t0000:bd:00.0\n"
              "drm-total-gtt:\t104580648 KiB\ndrm-shared-gtt:\t128 MiB\ndrm-resident-gtt:\t104580636 KiB\n"
              "drm-memory-gtt: \t104580636 KiB\n")


def test_parse_drm_fdinfo():
    assert parse_drm_fdinfo(DRM_FDINFO) == (("0000:bd:00.0", "16"), 104580636 * 1024)
    older = "drm-client-id:\t3\ndrm-memory-gtt:\t2 MiB\n"   # a kernel that gives only the older name
    assert parse_drm_fdinfo(older) == (("", "3"), 2 * 2**20)
    assert parse_drm_fdinfo("pos:\t0\nflags:\t02\n") is None, "not a DRM file"
    assert parse_drm_fdinfo("drm-client-id:\t3\ndrm-resident-gtt:\t2 PiB\n") is None, "an unknown unit"


def _process(root, pid, fds):
    """A fake process: `fds` maps a descriptor to (link target, fdinfo text)."""
    for fd, (target, info) in fds.items():
        (root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)
        (root / f"proc/{pid}/fd/{fd}").symlink_to(target)
        write(root / f"proc/{pid}/fdinfo/{fd}", info)


def test_cgroup_memory_sums_each_gpu_client_once(tmp_path):
    scope = tmp_path / "sys/fs/cgroup/user.slice/libpod-abc.scope"
    write(scope / "memory.stat", f"anon {7 * 2**30}\nfile {2**29}\nkernel 123\n")
    write(scope / "cgroup.procs", "")
    write(scope / "container/cgroup.procs", "100\n101\n")   # podman puts the processes one level down
    client = "drm-client-id:\t5\ndrm-pdev:\tgpu\ndrm-resident-gtt:\t{} KiB\n"
    _process(tmp_path, 100, {"7": ("/dev/dri/renderD128", client.format(2**20)),
                             "8": ("/dev/dri/renderD128", client.format(2**20)),   # the same client again
                             "9": ("/home/me/notes.txt", client.replace("5", "6").format(2**20))})
    _process(tmp_path, 101, {"3": ("/dev/dri/renderD128", client.replace("5", "9").format(2**19))})
    held = cgroup_memory("/user.slice/libpod-abc.scope", root=tmp_path)
    assert held["ram"] == 7 * 2**30 and held["cache"] == 2**29
    # Client 5 once (1 GiB) and client 9 (0.5 GiB). Descriptor 9 is not the GPU's, and its fdinfo is not read.
    assert held["gtt"] == 2**30 + 2**29


def test_cgroup_memory_of_a_gone_cgroup_is_none(tmp_path):
    assert cgroup_memory("/user.slice/gone.service", root=tmp_path) is None


PRESSURE = ("some avg10=86.62 avg60=46.77 avg300=12.03 total=112081379\n"
            "full avg10=85.10 avg60=45.90 avg300=11.80 total=110479175\n")


def test_parse_pressure_reads_some_avg10():
    assert parse_pressure(PRESSURE) == 86.62


def test_parse_pressure_without_a_some_line_is_none():
    assert parse_pressure("full avg10=1.00 avg60=0.00 avg300=0.00 total=1\n") is None
    assert parse_pressure("") is None


def test_io_pressure_reads_the_kernel_file(tmp_path):
    (tmp_path / "proc" / "pressure").mkdir(parents=True)
    (tmp_path / "proc" / "pressure" / "io").write_text(PRESSURE)
    assert io_pressure(root=tmp_path) == 86.62


def test_io_pressure_where_the_kernel_reports_none_is_none(tmp_path):
    assert io_pressure(root=tmp_path) is None
