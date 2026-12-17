import datetime
import json
import time
import types

from m97 import report
from m97.access import Decision
from m97.cli import main
from m97.hub import Hub
from m97.services import Service

UTC = datetime.UTC


def make_hub(*, ready=True):
    """A stand-in for `m97.hub.Hub`, carrying the state `report.snapshot` reads."""
    gufo = Service(key="gufo", title="gufo", container="gufo", run_args=None, ready_url="", start_timeout=1,
                   port=8080, url_path="/v1")
    owui = Service(key="openwebui", title="Open WebUI", container="open-webui", run_args=None, ready_url="",
                   start_timeout=1, port=3000, browsable=True)
    now = time.monotonic()
    hub = types.SimpleNamespace(
        access=Decision(allowed=True, pin_required=False, reason="", network="home"),
        services={"gufo": gufo, "openwebui": owui},
        state={"gufo": "running" if ready else None, "openwebui": "running"},
        ready={"gufo": ready, "openwebui": True},
        scope={"gufo": "all" if ready else None, "openwebui": "local"},
        error={"gufo": "", "openwebui": ""},
        problem={"gufo": "" if ready else "gufo stopped unexpectedly at 2026-11-20 09:00.\n\nIts last log lines:\nboom",
                 "openwebui": ""},
        props={"model_alias": "flash-next", "build_info": "0.34.0 (2845939)",
               "default_generation_settings": {"n_ctx": 262144}},
        slots=[{"id": 0, "busy": True, "n_ctx": 262144, "prompt_tokens": 24, "decoded": 180, "tps": 22.0,
                "fill": (24 + 180) / 262144},
               {"id": 1, "busy": False, "n_ctx": 262144, "prompt_tokens": None, "decoded": None, "tps": None,
                "fill": None}],
        metrics={"llamacpp:requests_deferred": 0.0},
        gen_tps=51.0,
        memory={},
        latest={"ppt_w": 104.1, "cpu_temp_c": None, "gpu_busy_pct": 99, "cpu_thread_pct": {0: 3.0, 16: 74.0},
                "ram_used_gib": 113.3, "ram_total_gib": 123.5},
        cpu_cores=[[0, 16]],
        requests=[{"time": datetime.datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC), "prompt_tokens": 6509,
                   "cached_tokens": 6509, "generated_tokens": 300, "duration_ms": 6400.0, "ttft_ms": 10.0,
                   "decode_tps": 46.7, "prefill_tps": 0.0, "finish": "length"},
                  {"time": datetime.datetime(2026, 11, 20, 9, 1, 0, tzinfo=UTC), "prompt_tokens": 17,
                   "cached_tokens": 0, "generated_tokens": 838, "duration_ms": 92861.3, "ttft_ms": 125.6,
                   "decode_tps": 40.4, "prefill_tps": 138.8, "finish": "stop"}],
        history=[(now - 2.0, {"ppt_w": 20.0, "gpu_busy_pct": 3, "cpu_busy_pct": 1.0, "gen_tps": None,
                              "traffic": {"wlp1s0": (8000.4, 800.0)}}),
                 (now - 1.0, {"ppt_w": 104.1, "gpu_busy_pct": 99, "cpu_busy_pct": 7.0, "gen_tps": 51.0,
                              "traffic": {"wlp1s0": (1_234_567.8, 9_876.5), "enp2s0": (0.0, 0.0)}})],
        interval=1.0,
        usage={datetime.date.today().isoformat(): {"serving_s": 5400.0, "idle_s": 1800.0, "serving_wh": 120.4,
                                                   "gpu_other_s": 360.0, "gpu_other_wh": 9.6,
                                                   "traffic": {"wlp1s0": {"down_bytes": 1_280_000_000,
                                                                          "up_bytes": 19_000_000}}}},
        interfaces={"wlp1s0": {"up": True, "wireless": True, "down_bit_s": 1_234_567.8, "up_bit_s": 9_876.5},
                    "enp2s0": {"up": True, "wireless": False, "down_bit_s": 0.0, "up_bit_s": 0.0},
                    "enp3s0": {"up": False, "wireless": False, "down_bit_s": None, "up_bit_s": None}},
        ssids={"wlp1s0": "Kotiverkko"},
    )
    hub.status = lambda key: "running" if hub.ready[key] else "stopped"
    hub.note = {"gufo": "", "openwebui": ""}
    hub.shown_note = lambda key: Hub.shown_note(hub, key)
    return hub


def test_snapshot_with_gufo_ready():
    payload = report.snapshot(make_hub())
    json.dumps(payload)                                                   # serializable as it stands
    assert payload["schema"] == report.SCHEMA
    assert payload["network"] == {"trusted": True, "name": "home"}
    assert payload["services"]["gufo"]["url"].endswith(":8080/v1")
    assert payload["services"]["openwebui"]["url"] == "http://127.0.0.1:3000"
    assert payload["model"] == {"name": "flash-next", "gufo_version": "0.34.0", "context_tokens": 262144}
    assert payload["generation"] == {"tps": 51.0, "deferred": 0.0, "prefill": None}
    assert payload["sessions"][0]["generated_tokens"] == 180
    assert payload["host"]["cpu_thread_pct"] == {"0": 3.0, "16": 74.0}
    assert payload["host"]["cpu_temp_c"] is None, "a missing sensor is null"
    assert "history" not in payload


def test_a_service_note_is_the_one_the_page_shows():
    hub = make_hub()
    hub.state["gufo"] = "outside"
    hub.note["openwebui"] = "waiting for gufo"
    services = report.snapshot(hub)["services"]
    assert services["openwebui"]["note"] == "waiting for gufo", "a note from an action under way"
    assert services["gufo"]["note"] == "started outside m97", "a note from the state alone"


def test_requests_newest_first_with_derived_speeds():
    requests = report.snapshot(make_hub())["requests"]
    assert [r["time"] for r in requests] == ["2026-11-20T09:01:00Z", "2026-11-20T09:00:00Z"]
    assert requests[0]["output_tps"] == round(838 / ((92861.3 - 125.6) / 1000), 1)   # as the page shows it
    assert requests[0]["first_token_s"] == 0.13 and requests[0]["prefill_tps"] == 139
    assert requests[0]["decode_tps"] == 40.4
    assert requests[1]["prompt_cached"] is True and requests[0]["prompt_cached"] is False


def test_snapshot_with_gufo_down_reports_the_problem():
    payload = report.snapshot(make_hub(ready=False))
    assert payload["model"] is None and payload["generation"] is None and payload["sessions"] == []
    assert payload["services"]["gufo"]["url"] is None
    assert payload["services"]["gufo"]["error"].startswith("gufo stopped unexpectedly")


def test_history_only_on_request():
    payload = report.snapshot(make_hub(), history=True)
    history = payload["history"]
    assert history["interval_s"] == 1.0
    assert history["ppt_w"] == [20.0, 104.1]
    assert history["seconds_ago"][0] > history["seconds_ago"][1], "oldest first"
    assert history["traffic"] == {"enp2s0": {"down_bit_s": [None, 0], "up_bit_s": [None, 0]},
                                  "wlp1s0": {"down_bit_s": [8000, 1234568], "up_bit_s": [800, 9876]}}


def test_interfaces_in_the_snapshot_and_the_report():
    payload = report.snapshot(make_hub())
    assert payload["interfaces"]["wlp1s0"] == {"up": True, "wireless": True, "ssid": "Kotiverkko",
                                               "down_bit_s": 1234568, "up_bit_s": 9876}
    assert payload["interfaces"]["enp3s0"]["up"] is False, "an interface that is down is listed too"
    assert payload["interfaces"]["enp2s0"]["ssid"] is None
    assert payload["usage"]["today"]["traffic"] == {"wlp1s0": {"down_bytes": 1_280_000_000, "up_bytes": 19_000_000}}
    text = report.format_report(payload)
    assert 'network     enp2s0   ↓ 0 bit/s   ↑ 0 bit/s' in text
    assert '            wlp1s0 "Kotiverkko"   ↓ 1.23 Mbit/s   ↑ 9.88 kbit/s' in text
    assert "enp3s0" not in text, "only what is up is shown"
    assert "traffic     today:  wlp1s0 ↓ 1.28 GB ↑ 19.0 MB" in text
    del payload["interfaces"]
    for hours in payload["usage"].values():
        del hours["traffic"]
    text = report.format_report(payload)
    assert "network     " not in text and "traffic" not in text, "an older m97 sends neither"


def test_format_report():
    text = report.format_report(report.snapshot(make_hub()))
    assert 'trusted network "home"' in text
    assert "flash-next, 256 Ki context, gufo 0.34.0" in text
    assert "51.0 tok/s; sessions: 22.0 tok/s, 1 idle; fullest context 0.1 %" in text
    assert "busiest thread 74 %" in text
    assert "17 → 838 tokens" in text and "(40.4 decoding)" in text
    assert "cached" in text
    assert "prefill     " not in text, "nothing is prefilling"


def test_prefill_in_the_snapshot_and_the_report():
    hub = make_hub()
    hub.slots[1] = {"id": 1, "busy": True, "n_ctx": 262144, "prompt_tokens": 20224, "decoded": 0, "tps": None,
                    "fill": 20224 / 262144, "cached": 0, "prefill_total": 20224, "prefill_done": 8192,
                    "prefilling": True, "prefill_tps": 1365.33, "prefill_eta_s": 8.81}
    payload = report.snapshot(hub)
    assert payload["generation"]["prefill"] == {"sessions": 1, "done": 8192, "total": 20224, "tps": 1365,
                                                "eta_s": 9}
    assert payload["sessions"][1]["prefilling"] and payload["sessions"][1]["prefill_tps"] == 1365
    assert payload["sessions"][0]["prefilling"] is False, "a slot from before the prefill fields reads as not"
    assert "prefill     1,365 tok/s, 8,192 of 20,224 tokens, 9 s left" in report.format_report(payload)


def test_format_report_with_gufo_down_shows_only_the_summary():
    text = report.format_report(report.snapshot(make_hub(ready=False)))
    assert "model       not ready" in text
    assert "gufo stopped unexpectedly" in text
    assert "boom" not in text, "the log lines are left to the page and `podman logs`"


def test_usage_in_the_snapshot_and_the_report():
    payload = report.snapshot(make_hub())
    today = payload["usage"]["today"]
    assert (today["serving_h"], today["idle_h"], today["gpu_other_h"]) == (1.5, 0.5, 0.1)
    assert today["serving_wh"] == 120 and isinstance(today["serving_wh"], int)
    assert payload["usage"]["last_7_days"]["serving_h"] == 1.5
    text = report.format_report(payload)
    assert "today:  serving 1.5 h, loaded idle 0.5 h" in text and "other GPU use 0.1 h" in text
    del payload["usage"]
    assert "usage" not in report.format_report(payload), "an older m97 sends no usage"


def test_usage_report_lists_days_oldest_first_including_unseen_ones():
    now = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=UTC).astimezone()
    tally = {"2026-11-19": {"stopped_s": 3600.0}}
    days = report.usage_report(tally, days=3, now=now)["days"]
    assert [d["date"] for d in days] == [(now.date() - datetime.timedelta(days=n)).isoformat() for n in (2, 1, 0)]
    unseen = days[0]
    assert unseen["m97_off_h"] in (23.0, 24.0, 25.0) and unseen["serving_h"] == 0.0, "a day never seen is m97 off"


def test_report_command_exits_1_when_nothing_answers(capsys):
    assert main(["report", "--url", "http://127.0.0.1:1"]) == 1
    assert "no answer from http://127.0.0.1:1/api/status" in capsys.readouterr().err


def test_numbers_have_the_page_decimals():
    hub = make_hub()
    hub.gen_tps = 3.997884663252176
    hub.latest = dict(hub.latest, ppt_w=59.6123, gpu_busy_pct=99, load1=2.0123, ram_total_gib=123.46,
                      some_new_sensor=1.23456)
    payload = report.snapshot(hub)
    assert payload["generation"]["tps"] == 4.0
    assert payload["host"]["ppt_w"] == 59.6
    assert payload["host"]["load1"] == 2.01
    assert payload["host"]["ram_total_gib"] == 123 and isinstance(payload["host"]["ram_total_gib"], int)
    assert payload["host"]["some_new_sensor"] == 1.23456, "a key the table does not know passes through"
    assert payload["sessions"][0]["fill"] == 0.001


# --------------------------------------------------------------------------------
# Memory in parts

HOST = {"ram_total_gib": 123.0, "ram_available_gib": 11.0, "gtt_used_gib": 100.0, "ram_programs_gib": 10.0,
        "ram_kernel_gib": 3.0, "ram_cache_gib": 6.0, "ram_free_gib": 4.0}


def test_memory_parts_take_the_services_out_of_the_whole():
    held = {"gufo": {"gtt": 99 * 2**30, "ram": 7 * 2**30, "cache": 2**29}}
    parts = report.memory_parts(HOST, held, {"gufo": "gufo", "openwebui": "Open WebUI"})
    assert [p["key"] for p in parts] == ["gufo", "other", "kernel", "cache", "free"], \
        "a service holding nothing it was asked about has no part"
    gufo, other = parts[0], parts[1]
    assert (gufo["gib"], gufo["gpu_gib"], gufo["ram_gib"], gufo["cache_gib"]) == (106.0, 99.0, 7.0, 0.5)
    assert (other["gpu_gib"], other["ram_gib"]) == (1.0, 3.0)
    assert sum(p["gib"] for p in parts) == HOST["ram_total_gib"]


def test_memory_parts_clamp_a_rest_that_comes_out_negative():
    # A service read up to ten seconds before the host can hold more than the host now reports in all.
    held = {"gufo": {"gtt": 101 * 2**30, "ram": 11 * 2**30, "cache": 0}}
    other = report.memory_parts(HOST, held, {"gufo": "gufo"})[1]
    assert (other["gpu_gib"], other["ram_gib"], other["gib"]) == (0.0, 0.0, 0.0)


def test_memory_parts_need_every_host_figure():
    assert report.memory_parts(dict(HOST, ram_cache_gib=None), {}, {}) == []


def test_memory_in_the_snapshot_and_the_report():
    hub = make_hub()
    hub.latest.update(HOST)
    hub.memory = {"gufo": {"gtt": 99 * 2**30, "ram": 7 * 2**30, "cache": 0},
                  "openwebui": {"gtt": 0, "ram": int(0.62 * 2**30), "cache": 0}}
    payload = report.snapshot(hub)
    assert payload["memory"]["total_gib"] == 123 and payload["memory"]["available_gib"] == 11.0
    assert [p["key"] for p in payload["memory"]["parts"]] == ["gufo", "other", "openwebui", "kernel", "cache", "free"], \
        "the programs largest first, the rest after them"
    assert payload["memory"]["parts"][2] == {"key": "openwebui", "title": "Open WebUI", "gib": 0.6, "gpu_gib": 0.0,
                                             "ram_gib": 0.6, "cache_gib": 0.0}
    text = report.format_report(payload)
    memory_line = next(line for line in text.splitlines() if line.startswith("memory"))
    assert memory_line.endswith("   11.0 GiB available")
    assert "gufo 106.0 · Other programs 3.4 · Open WebUI 0.6 · Kernel 3.0 · Page cache 6.0 · Free 4.0" in text


def test_report_of_an_older_m97_without_memory_parts():
    payload = report.snapshot(make_hub())
    del payload["memory"]
    assert "available" not in report.format_report(payload)
