import json
import pathlib

import pytest

from m97 import traffic, usage

NET_DEV = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 44941904  303937    0    0    0     0          0         0 44941904  303937    0    0    0     0       0          0
enp97s0:       0       0    0    0    0     0          0         0        0       0    0    0    0     0       0          0
wlp99s0: 1277293139  875339    0 3698    0     0          0         0 18732341  187313    0    0    0     0       0          0
veth0: 500 5 0 0 0 0 0 0 600 6 0 0 0 0 0 0
broken: x y
"""


def test_parse_net_dev():
    assert traffic.parse_net_dev(NET_DEV) == {"lo": (44941904, 44941904), "enp97s0": (0, 0),
                                              "wlp99s0": (1277293139, 18732341), "veth0": (500, 600)}


def _fake_tree(root, interfaces):
    """A fake /proc/net/dev and /sys/class/net. `interfaces`: name -> (operstate, physical, wireless)."""
    (root / "proc/net").mkdir(parents=True)
    (root / "proc/net/dev").write_text(NET_DEV)
    for name, (operstate, physical, wireless) in interfaces.items():
        d = root / "sys/class/net" / name
        d.mkdir(parents=True)
        (d / "operstate").write_text(operstate + "\n")
        if physical:
            (d / "device").mkdir()
        if wireless:
            (d / "wireless").mkdir()


def test_read_interfaces_keeps_the_physical_ones(tmp_path):
    _fake_tree(tmp_path, {"lo": ("unknown", False, False), "enp97s0": ("down", True, False),
                          "wlp99s0": ("up", True, True), "veth0": ("up", False, False)})
    found = traffic.read_interfaces(root=str(tmp_path))   # a str is as good as a Path
    assert found == {"enp97s0": {"up": False, "wireless": False, "down_bytes": 0, "up_bytes": 0},
                     "wlp99s0": {"up": True, "wireless": True, "down_bytes": 1277293139, "up_bytes": 18732341}}


def test_read_interfaces_without_proc_is_empty(tmp_path):
    assert traffic.read_interfaces(root=tmp_path) == {}


def test_read_boot_id(tmp_path):
    assert traffic.read_boot_id(root=tmp_path) is None
    path = tmp_path / "proc/sys/kernel/random/boot_id"
    path.parent.mkdir(parents=True)
    path.write_text("4c1e3b0e-0000\n")
    assert traffic.read_boot_id(root=pathlib.Path(tmp_path)) == "4c1e3b0e-0000"


def test_deltas_count_a_new_or_recreated_interface_from_zero():
    previous = {"a": (100, 10), "b": (5000, 500), "gone": (1, 1)}
    now = {"a": (150, 12), "b": (30, 7), "new": (40, 4)}
    assert traffic.deltas(previous, now) == {"a": (50, 2), "b": (30, 7), "new": (40, 4)}


def test_rates_are_bits_per_second():
    assert traffic.rates({"a": (0, 0)}, {"a": (1000, 250)}, 2.0) == {"a": (4000.0, 1000.0)}
    assert traffic.rates({"a": (0, 0)}, {"a": (1000, 250)}, 0.0) == {}


def test_account_adds_per_interface_and_leaves_its_input_alone():
    day = {"idle_s": 5.0, "traffic": {"a": {"down_bytes": 10, "up_bytes": 1}}}
    after = traffic.account(day, {"a": (5, 2), "b": (7, 0), "quiet": (0, 0)})
    assert after == {"idle_s": 5.0, "traffic": {"a": {"down_bytes": 15, "up_bytes": 3},
                                                "b": {"down_bytes": 7, "up_bytes": 0}}}
    assert day == {"idle_s": 5.0, "traffic": {"a": {"down_bytes": 10, "up_bytes": 1}}}
    assert traffic.account(None, {"quiet": (0, 0)}) == {}, "nothing carried adds no table"


def test_parse_active_wifi():
    text = ("2063259d-f5b8:802-11-wireless:wlp99s0\n"
            "c2ba42cf-d620:loopback:lo\n"
            "aaaa:802-3-ethernet:enp97s0\n"
            "bbbb:802-11-wireless:\n")          # a profile being activated, with no device yet
    assert traffic.parse_active_wifi(text) == [("2063259d-f5b8", "wlp99s0")]


def test_wifi_ssids_unescapes_and_survives_a_missing_nmcli(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        out = ("u1:802-11-wireless:wlp1s0\n" if "--active" in args else r"Café\:5G\\x" + "\n")
        return type("Result", (), {"stdout": out, "check_returncode": lambda self: None})()

    monkeypatch.setattr(traffic.subprocess, "run", fake_run)
    assert traffic.wifi_ssids() == {"wlp1s0": r"Café:5G\x"}
    assert not any("wifi" in args for args in calls), "listing access points could trigger a scan"

    def missing(args, **kwargs):
        raise FileNotFoundError("nmcli")
    monkeypatch.setattr(traffic.subprocess, "run", missing)
    assert traffic.wifi_ssids() == {}


@pytest.mark.parametrize("value, expected", [(None, "–"), (0, "0 bit/s"), (999, "999 bit/s"), (999.6, "1.00 kbit/s"),
                                             (12_345, "12.3 kbit/s"), (123_456, "123 kbit/s"),
                                             (1_234_567, "1.23 Mbit/s")])
def test_format_rate(value, expected):
    assert traffic.format_rate(value) == expected


def test_format_bytes():
    assert traffic.format_bytes(1_277_293_139) == "1.28 GB"
    assert traffic.format_bytes(18_732_341) == "18.7 MB"


# --------------------------------------------------------------------------------
# On disk, with the usage tally

def test_traffic_and_counters_round_trip(tmp_path):
    path = tmp_path / "usage.json"
    tally = {"2026-12-17": {"idle_s": 1.0, "traffic": {"wlp1s0": {"down_bytes": 12, "up_bytes": 3}}}}
    usage.save_usage(path, tally, maybe_boot_id="boot-1", counters={"wlp1s0": (100, 20)})
    assert usage.load_usage(path) == tally
    assert usage.load_counters(path) == ("boot-1", {"wlp1s0": (100, 20)})


def test_counters_absent_or_bad_read_as_none(tmp_path):
    path = tmp_path / "usage.json"
    usage.save_usage(path, {"2026-12-17": {"idle_s": 1.0}})
    assert usage.load_counters(path) == (None, {}), "a tally saved without counters has none"
    path.write_text(json.dumps({"counters": {"boot_id": "b", "interfaces": {"ok": [1, 2], "bad": [1], "worse": "x"}},
                                "2026-12-17": {"traffic": {"ok": {"down_bytes": 5}, "bad": {"down_bytes": "x"},
                                                           "worse": 3}}}))
    assert usage.load_counters(path) == ("b", {"ok": (1, 2)})
    assert usage.load_usage(path) == {"2026-12-17": {"traffic": {"ok": {"down_bytes": 5, "up_bytes": 0}}}}


def test_a_day_summary_carries_the_traffic():
    import datetime
    tally = {"2026-12-16": {"traffic": {"a": {"down_bytes": 1, "up_bytes": 2}}}}
    assert usage.day_summary(tally, datetime.date(2026, 12, 16))["traffic"] == {"a": {"down_bytes": 1, "up_bytes": 2}}
    assert usage.day_summary(tally, datetime.date(2026, 12, 15))["traffic"] == {}


# --------------------------------------------------------------------------------
# The hub: the traffic while m97 was down, within one boot

def _hub(tmp_path, monkeypatch, boot_id):
    from m97 import hub as hub_module
    from m97.settings import load

    monkeypatch.setattr(traffic, "read_boot_id", lambda: boot_id)
    return hub_module.Hub(load("/nonexistent/settings.toml"), state_path=tmp_path / "state.json")


def _reading(down, up, *, name="wlp1s0"):
    return {name: {"up": True, "wireless": True, "down_bytes": down, "up_bytes": up}}


def _today(hub):
    import datetime
    return hub.usage[datetime.date.today().isoformat()].get("traffic", {})


def test_the_gap_while_m97_was_down_is_counted_within_one_boot(tmp_path, monkeypatch):
    first = _hub(tmp_path, monkeypatch, "boot-1")
    first._count_traffic(0.0, _reading(1000, 100))
    first._count_traffic(1.0, _reading(1500, 150))
    assert first.interfaces["wlp1s0"]["down_bit_s"] == 4000.0
    assert _today(first) == {"wlp1s0": {"down_bytes": 500, "up_bytes": 50}}, "the first reading counts nothing"
    first._save_usage()

    second = _hub(tmp_path, monkeypatch, "boot-1")
    second._count_traffic(50.0, _reading(9500, 950))
    assert _today(second) == {"wlp1s0": {"down_bytes": 8500, "up_bytes": 850}}, "the gap is counted"
    assert second.interfaces["wlp1s0"]["down_bit_s"] is None, "no rate across the gap"


def test_after_a_reboot_the_saved_counters_mean_nothing(tmp_path, monkeypatch):
    first = _hub(tmp_path, monkeypatch, "boot-1")
    first._count_traffic(0.0, _reading(1000, 100))
    first._count_traffic(1.0, _reading(1500, 150))
    first._save_usage()
    assert usage.load_counters(tmp_path / "usage.json")[0] == "boot-1", (
        "no counters were saved, so this fixture cannot tell a reboot from no saved counters")

    second = _hub(tmp_path, monkeypatch, "boot-2")
    second._count_traffic(50.0, _reading(9500, 950))
    assert _today(second) == {"wlp1s0": {"down_bytes": 500, "up_bytes": 50}}, "only the first run's traffic"


def test_no_counters_are_saved_before_the_first_reading(tmp_path, monkeypatch):
    first = _hub(tmp_path, monkeypatch, "boot-1")
    first.usage = {"2026-12-17": {"idle_s": 1.0}}
    first._save_usage()
    assert usage.load_counters(tmp_path / "usage.json") == (None, {})
