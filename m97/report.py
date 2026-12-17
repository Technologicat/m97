"""The dashboard's data as one JSON-ready dict, and as text for `m97 report`.

`snapshot` builds the payload `GET /api/status` serves, from the hub, and `usage_report` the one of
`GET /api/usage`; `format_report` turns a status payload back into a few lines of text. Both are pure: the first reads the hub and touches nothing else, the second reads
only the payload, so `m97 report` can format what another machine's m97 sent.
"""

import datetime
import socket
import time

from . import __version__, gufo, services, traffic, usage

__all__ = ["SCHEMA", "snapshot", "usage_report", "format_report"]

# The payload's shape. Bump when a key changes meaning or goes away; adding a key needs no bump.
SCHEMA = 1


# Numbers are rounded to the decimals the page shows them with, so that a figure an agent quotes from here is
# the one the person beside it sees on the page. Keep these in step with app.py's formats.
DECIMALS = {"ppt_w": 1, "cpu_temp_c": 0, "gpu_temp_c": 0, "gpu_busy_pct": 0, "gpu_mhz": 0, "cpu_busy_pct": 0,
            "load1": 2, "ram_used_gib": 1, "ram_total_gib": 0, "gtt_used_gib": 1, "gtt_total_gib": 0,
            "ram_available_gib": 1, "ram_free_gib": 1, "ram_programs_gib": 1, "ram_cache_gib": 1,
            "ram_kernel_gib": 1, "gib": 1,
            "gen_tps": 1, "tps": 1, "output_tps": 1, "decode_tps": 1, "prefill_tps": 0, "first_token_s": 2,
            "duration_s": 1, "thread_pct": 0, "fill": 3,   # fill: a fraction, so 3 decimals is the page's 0.1 %
            "hours": 1, "wh": 0, "eta_s": 0, "bit_s": 0}


def _round(value, key):
    """`value` rounded as `DECIMALS[key]` says; an int when that is 0. `None` and non-numbers pass through."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    ndigits = DECIMALS[key]
    return int(round(value)) if ndigits == 0 else round(value, ndigits)


def _iso(when):
    """An aware `datetime` as ISO 8601 in UTC, seconds precision, with a `Z`."""
    return when.astimezone(datetime.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ms_to_s(value):
    return value / 1000 if isinstance(value, (int, float)) else None


def _request(record):
    return {"time": _iso(record["time"]),
            "prompt_tokens": record.get("prompt_tokens"),
            "generated_tokens": record.get("generated_tokens"),
            "output_tps": _round(gufo.output_tps(record), "output_tps"),
            "decode_tps": _round(record.get("decode_tps"), "decode_tps"),
            "prefill_tps": _round(record.get("prefill_tps"), "prefill_tps"),
            "prompt_cached": gufo.prompt_fully_cached(record),
            "first_token_s": _round(_ms_to_s(record.get("ttft_ms")), "first_token_s"),
            "duration_s": _round(_ms_to_s(record.get("duration_ms")), "duration_s"),
            "finish": record.get("finish")}


def _usage_hours(summaries):
    """Usage summaries (`usage.day_summary`), summed, in hours and Wh as the page shows them, and the bytes
    each interface carried."""
    def total(key):
        return sum(s[key] for s in summaries)
    names = (*usage.CATEGORIES, "m97_off", "gpu_other")
    carried = {}
    for s in summaries:
        for name, figures in s["traffic"].items():
            sums = carried.setdefault(name, {"down_bytes": 0, "up_bytes": 0})
            sums["down_bytes"] += figures["down_bytes"]
            sums["up_bytes"] += figures["up_bytes"]
    return {**{f"{name}_h": _round(total(f"{name}_s") / 3600, "hours") for name in names},
            **{f"{name}_wh": _round(total(f"{name}_wh"), "wh") for name in (*usage.CATEGORIES, "gpu_other")},
            "traffic": dict(sorted(carried.items()))}


def _usage_summaries(tally, days, now):
    today = now.astimezone().date()
    return [usage.day_summary(tally, today - datetime.timedelta(days=n), now=now) for n in range(days - 1, -1, -1)]


def usage_report(tally, *, days=14, now=None):
    """The payload of `GET /api/usage`: the last `days` days, oldest first, today included."""
    now = now or datetime.datetime.now(datetime.UTC)
    return {"schema": SCHEMA,
            "days": [{"date": s["date"], **_usage_hours([s])} for s in _usage_summaries(tally, days, now)]}


def memory_parts(latest, memory, titles):
    """The RAM in parts: each service that holds some and other programs, largest first, then the kernel, the
    page cache, and free memory. The parts sum to the total.

    `latest` is a host sample (`sensors.make_sampler`), `memory` maps a service's key to what it holds
    (`sensors.cgroup_memory`), and `titles` maps keys to titles, in the page's order. Each part is a dict with
    `key`, `title` and `gib`; a service and other programs also have `gpu_gib`, their GTT, and `ram_gib`, the
    rest, and a service `cache_gib`, its share of the page cache. `[]` while a host figure is missing.
    """
    kinds = ("gtt_used_gib", "ram_programs_gib", "ram_kernel_gib", "ram_cache_gib", "ram_free_gib")
    if any(latest.get(kind) is None for kind in kinds):
        return []
    parts = []
    gpu_left, ram_left = latest["gtt_used_gib"], latest["ram_programs_gib"]
    for key, title in titles.items():
        if (held := memory.get(key)) is None:
            continue
        gpu, ram = held["gtt"] / 2**30, held["ram"] / 2**30
        gpu_left, ram_left = gpu_left - gpu, ram_left - ram
        parts.append({"key": key, "title": title, "gib": gpu + ram, "gpu_gib": gpu, "ram_gib": ram,
                      "cache_gib": held["cache"] / 2**30})
    # The services' figures are up to `hub.MEMORY_EVERY` older than the host's, so the rest can come out
    # slightly negative.
    gpu_left, ram_left = max(0.0, gpu_left), max(0.0, ram_left)
    parts.append({"key": "other", "title": "Other programs", "gib": gpu_left + ram_left,
                  "gpu_gib": gpu_left, "ram_gib": ram_left})
    parts.sort(key=lambda part: -part["gib"])   # stable, so equal parts keep the page's order
    parts += [{"key": "kernel", "title": "Kernel", "gib": latest["ram_kernel_gib"]},
              {"key": "cache", "title": "Page cache", "gib": latest["ram_cache_gib"]},
              {"key": "free", "title": "Free", "gib": latest["ram_free_gib"]}]
    return parts


def snapshot(hub, *, history=False):
    """What the dashboard shows, as a JSON-ready dict; the README's "The data as JSON" lists the keys.

    `history` adds the sparkline series, oldest first.
    """
    access = hub.access
    payload = {
        "schema": SCHEMA,
        "m97_version": __version__,
        "time": _iso(datetime.datetime.now(datetime.UTC)),
        "hostname": socket.gethostname(),
        "network": {"trusted": access.allowed, "name": access.network},
        "services": {key: {"title": service.title,
                           "status": hub.status(key),
                           "container": hub.state[key] if service.container else None,
                           "unit": hub.state[key] if service.unit else None,
                           "note": hub.shown_note(key) or None,
                           "url": services.service_url(service, hub.scope[key]),
                           "scope": hub.scope[key],
                           "error": (hub.error[key] or hub.problem[key]) or None}
                     for key, service in hub.services.items()},
        "model": None,
        "generation": None,
        "sessions": [],
        "host": dict({key: _round(value, key) if key in DECIMALS else value  # a new sensor passes through
                      for key, value in hub.latest.items()},
                     cpu_thread_pct={str(cpu): _round(pct, "thread_pct") for cpu, pct in
                                     (hub.latest.get("cpu_thread_pct") or {}).items()},
                     cpu_cores=hub.cpu_cores),
        "interfaces": {name: {"up": i["up"], "wireless": i["wireless"], "ssid": hub.ssids.get(name),
                              "down_bit_s": _round(i["down_bit_s"], "bit_s"), "up_bit_s": _round(i["up_bit_s"], "bit_s")}
                       for name, i in sorted(hub.interfaces.items())},
        "requests": [_request(r) for r in reversed(hub.requests)],
        "memory": {"total_gib": _round(hub.latest.get("ram_total_gib"), "ram_total_gib"),
                   "available_gib": _round(hub.latest.get("ram_available_gib"), "ram_available_gib"),
                   "parts": [{name: _round(value, "gib") if name.endswith("gib") else value
                              for name, value in part.items()}
                             for part in memory_parts(hub.latest, hub.memory,
                                                      {k: s.title for k, s in hub.services.items()})]},
    }
    week = _usage_summaries(hub.usage, 7, datetime.datetime.now(datetime.UTC))
    payload["usage"] = {"today": _usage_hours(week[-1:]), "last_7_days": _usage_hours(week)}
    if hub.ready["gufo"]:
        props = hub.props or {}
        payload["model"] = {"name": props.get("model_alias") or props.get("model"),
                            "gufo_version": (props.get("build_info") or "").split(" ")[0] or None,
                            "context_tokens": (props.get("default_generation_settings") or {}).get("n_ctx")}
        maybe_deferred = hub.metrics.get("llamacpp:requests_deferred")
        prefill = gufo.prefill_summary(hub.slots)
        payload["generation"] = {"tps": _round(hub.gen_tps, "gen_tps"),
                                 "deferred": None if maybe_deferred is None else int(maybe_deferred),
                                 "prefill": None if prefill is None else
                                 dict(prefill, tps=_round(prefill["tps"], "prefill_tps"),
                                      eta_s=_round(prefill["eta_s"], "eta_s"))}
        payload["sessions"] = [{"id": s["id"], "busy": s["busy"], "tps": _round(s.get("tps"), "tps"),
                                "prompt_tokens": s["prompt_tokens"], "generated_tokens": s["decoded"],
                                "context_tokens": s["n_ctx"], "fill": _round(s["fill"], "fill"),
                                "prefilling": s.get("prefilling", False),
                                "prefill_done": s.get("prefill_done"), "prefill_total": s.get("prefill_total"),
                                "prefill_tps": _round(s.get("prefill_tps"), "prefill_tps"),
                                "prefill_eta_s": _round(s.get("prefill_eta_s"), "eta_s")}
                               for s in hub.slots]
    if history:
        now = time.monotonic()
        series = ("ppt_w", "gpu_busy_pct", "cpu_busy_pct", "gen_tps")
        names = sorted({name for _, values in hub.history for name in values.get("traffic", {})})
        payload["history"] = {"interval_s": hub.interval,
                              "seconds_ago": [round(now - t, 1) for t, _ in hub.history],
                              **{name: [_round(values.get(name), name) for _, values in hub.history]
                                 for name in series},
                              # Per interface, `None` where it was down.
                              "traffic": {name: {f"{way}_bit_s": [_round(values.get("traffic", {}).get(name, (None, None))[i],
                                                                         "bit_s") for _, values in hub.history]
                                                 for i, way in enumerate(("down", "up"))}
                                          for name in names}}
    return payload


# --------------------------------------------------------------------------------
# Text

def _fmt(value, spec, unit=""):
    return "–" if value is None else f"{value:{spec}}{unit}"


def _service_line(title, service):
    where = {"all": "all interfaces", "local": "this machine only"}.get(service["scope"])
    address = f"   {service['url']} ({where})" if service["url"] else ""
    note = f" ({service['note']})" if service.get("note") else ""   # an older m97 sends none
    line = f"{title:<11} {service['status']:<9}{address}{note}"
    if service["error"]:
        line += "\n" + " " * 12 + service["error"].partition("\n\n")[0]   # the summary, not the log lines
    return line


def format_report(payload):
    """`snapshot`'s payload as a few lines of text, close to what the page shows."""
    network = payload["network"]
    where = f'trusted network "{network["name"]}"' if network["trusted"] else "not on a trusted network"
    lines = [f"m97 {payload['m97_version']} on {payload['hostname']} — {where}"]
    titles = {"gufo": "gufo", "openwebui": "Open WebUI"}   # for an older m97, which sends no title
    lines += [_service_line(service.get("title") or titles.get(key, key), service)
              for key, service in payload["services"].items()]

    model = payload["model"]
    if model is None:
        lines.append("model       not ready")
    else:
        context = model["context_tokens"]
        parts = [model["name"] or "?", f"{context // 1024} Ki context" if context else None,
                 f"gufo {model['gufo_version']}" if model["gufo_version"] else None]
        lines.append("model       " + ", ".join(part for part in parts if part))
        sessions = payload["sessions"]
        busy = [s for s in sessions if s["busy"]]
        speeds = " · ".join(_fmt(s["tps"], ".1f") for s in busy)
        parts = [f"{_fmt(payload['generation']['tps'], '.1f')} tok/s"]
        if busy:
            parts.append(f"sessions: {speeds} tok/s, {len(sessions) - len(busy)} idle")
        elif sessions:
            parts.append("sessions idle")
        fills = [s["fill"] for s in busy if s["fill"] is not None]
        if fills:
            parts.append(f"fullest context {100 * max(fills):.{1 if max(fills) < 0.1 else 0}f} %")
        if payload["generation"]["deferred"]:
            parts.append(f"{payload['generation']['deferred']:.0f} waiting")
        lines.append("generation  " + "; ".join(parts))
        prefill = payload["generation"].get("prefill")   # an older m97 sends none
        if prefill:
            parts = [f"{prefill['tps']:,} tok/s" if prefill["tps"] is not None else None,
                     f"{prefill['done']:,} of {prefill['total']:,} tokens",
                     f"{prefill['eta_s']} s left" if prefill["eta_s"] is not None else None,
                     f"{prefill['sessions']} sessions" if prefill["sessions"] > 1 else None]
            lines.append("prefill     " + ", ".join(part for part in parts if part))

    h = payload["host"]
    threads = [pct for pct in (h.get("cpu_thread_pct") or {}).values() if pct is not None]
    lines += [f"power       {_fmt(h.get('ppt_w'), '.1f', ' W')}   CPU {_fmt(h.get('cpu_temp_c'), '.0f', ' °C')}"
              f"   GPU {_fmt(h.get('gpu_temp_c'), '.0f', ' °C')}",
              f"GPU         {_fmt(h.get('gpu_busy_pct'), '.0f', ' %')}, {_fmt(h.get('gpu_mhz'), '.0f', ' MHz')}",
              f"CPU         {_fmt(h.get('cpu_busy_pct'), '.0f', ' %')}, busiest thread "
              f"{_fmt(max(threads) if threads else None, '.0f', ' %')}, load {_fmt(h.get('load1'), '.2f')}",
              f"memory      RAM {_fmt(h.get('ram_used_gib'), '.1f')} of {_fmt(h.get('ram_total_gib'), '.0f', ' GiB')}"
              f"   GTT {_fmt(h.get('gtt_used_gib'), '.1f')} of {_fmt(h.get('gtt_total_gib'), '.0f', ' GiB')}"]
    memory = payload.get("memory") or {}   # an older m97 sends none
    if memory.get("parts"):
        lines[-1] += f"   {_fmt(memory['available_gib'], '.1f', ' GiB')} available"
        lines.append(" " * 12 + " · ".join(f"{part['title']} {part['gib']:.1f}" for part in memory["parts"]))

    up = [(name, i) for name, i in (payload.get("interfaces") or {}).items() if i["up"]]   # an older m97 sends none
    for n, (name, i) in enumerate(up):
        ssid = f' "{i["ssid"]}"' if i.get("ssid") else ""
        lines.append(f"{'network' if n == 0 else '':<12}{name}{ssid}   "
                     f"↓ {traffic.format_rate(i['down_bit_s'])}   ↑ {traffic.format_rate(i['up_bit_s'])}")

    if "usage" in payload:   # from an m97 older than 0.3.0, there is none
        for label, hours in (("today", payload["usage"]["today"]), ("7 days", payload["usage"]["last_7_days"])):
            lines.append(f"{'usage' if label == 'today' else '':<12}{label + ':':<8}" + ", ".join(
                f"{title} {hours[key]:.1f} h" for title, key in
                (("serving", "serving_h"), ("loaded idle", "idle_h"), ("loading", "loading_h"),
                 ("stopped", "stopped_h"), ("m97 off", "m97_off_h"))) +
                f"; other GPU use {hours['gpu_other_h']:.1f} h")
        for label, hours in (("today", payload["usage"]["today"]), ("7 days", payload["usage"]["last_7_days"])):
            if hours.get("traffic"):   # an older m97 sends none
                lines.append(f"{'traffic' if label == 'today' else '':<12}{label + ':':<8}" + ", ".join(
                    f"{name} ↓ {traffic.format_bytes(t['down_bytes'])} ↑ {traffic.format_bytes(t['up_bytes'])}"
                    for name, t in hours["traffic"].items()))

    for i, r in enumerate(payload["requests"][:5]):
        local = datetime.datetime.fromisoformat(r["time"].replace("Z", "+00:00")).astimezone()
        prefill = "cached" if r["prompt_cached"] else f"{_fmt(r['prefill_tps'], '.0f')} tok/s prefill"
        lines.append(f"{'recent' if i == 0 else '':<12}{local:%H:%M:%S}  "
                     f"{_fmt(r['prompt_tokens'], ',d')} → {_fmt(r['generated_tokens'], ',d')} tokens  "
                     f"{_fmt(r['output_tps'], '.1f')} tok/s ({_fmt(r['decode_tps'], '.1f')} decoding), {prefill}  "
                     f"finish: {r['finish'] or '–'}")
    return "\n".join(lines)
