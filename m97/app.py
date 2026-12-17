"""The page: what the machine and its LLM server are doing, and buttons to start and stop the services."""

import datetime
import socket
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from nicegui import app, ui

from . import access, gufo, report, services, traffic, usage

__all__ = ["build"]

# Badge (background, text) per status, chosen for contrast: white on green-700 is 5.0:1, black on amber
# 12:1, white on grey-700 6.2:1, white on slate-600 7.6:1 (WCAG AA asks 4.5:1 for small text).
STATUS_COLORS = {"running": ("#15803d", "#ffffff"),
                 "starting": ("#f2c037", "#000000"),
                 "stopping": ("#f2c037", "#000000"),
                 "stopped": ("#616161", "#ffffff"),
                 "unknown": ("#475569", "#ffffff")}


# A busy session's bar, in the usage chart's purples: the context in use in serving's light purple, the part
# of a prompt still to prefill in the darker one, and the free rest in that at 30 %.
CONTEXT_USED = "#b4aaf7"
CONTEXT_PREFILL = "#7c6cf0"
CONTEXT_FREE = "rgba(124,108,240,.3)"


# The memory bar's parts, (light, dark) per part key: gufo in its purple, Open WebUI in orange, the two Raven
# services in a deep and a sky blue, the rest in greys, the page cache hatched since most of it is given back
# when programs need it, and free memory in the empty track's grey. The bar sorts its parts by size, so any two
# may touch: the four colours pass the colourblind-separation and lightness checks for every pair, in both
# modes (checked 2026-11-30), the deep blue against the purple only just. Some are under 3:1 against the card
# (orange and sky blue in light mode, deep blue in dark), so the legend gives every part's name and size in text.
MEMORY_COLORS = {"gufo": ("#7c6cf0", "#7c6cf0"),
                 "openwebui": ("#f47230", "#e76624"),
                 "raven-server": ("#1a5fb4", "#1a5fb4"),
                 "raven-mcp": ("#3fa6e0", "#3fa6e0"),
                 "other": ("#9e9e9e", "#b0b0b0"),
                 "kernel": ("#616161", "#808080")}
MEMORY_HATCHED = {"cache": (("#9e9e9e", "rgba(128,128,128,.25)"), ("#b0b0b0", "rgba(128,128,128,.25)"))}
_HATCH = "repeating-linear-gradient(135deg, {0} 0 2px, transparent 2px 5px), {1}"
MEMORY_CSS = "\n".join(
    [f".m97-mem-{key} {{ background: {light}; }} .body--dark .m97-mem-{key} {{ background: {dark}; }}"
     for key, (light, dark) in MEMORY_COLORS.items()] +
    [f".m97-mem-{key} {{ background: {_HATCH.format(*light)}; }} "
     f".body--dark .m97-mem-{key} {{ background: {_HATCH.format(*dark)}; }}"
     for key, (light, dark) in MEMORY_HATCHED.items()] +
    [".m97-mem-free { background: rgba(128,128,128,.2); }"])
MEMORY_MARGIN = 0.2   # GiB a part must lead the one before it by to take its place in the bar


def _keep_order(previous, sizes, *, margin=MEMORY_MARGIN):
    """The keys of `sizes`, largest first, changed from the order `previous` only where a part has grown past
    the one before it by more than `margin`, so that two parts of about the same size do not trade places at
    each refresh. Keys new since `previous` start at the end."""
    order = [key for key in previous if key in sizes] + [key for key in sizes if key not in previous]
    # A bubble sort that swaps only on a lead of more than `margin`. Each swap removes one such inversion and
    # adds none, so it ends.
    swapped = True
    while swapped:
        swapped = False
        for i in range(len(order) - 1):
            if sizes[order[i + 1]] > sizes[order[i]] + margin:
                order[i], order[i + 1] = order[i + 1], order[i]
                swapped = True
    return order


def _fmt(value, spec, unit=""):
    return "–" if value is None else f"{value:{spec}}{unit}"


def _memory_text(part):
    """A memory part as a sentence, for its tooltip and the bar's accessible name."""
    text = f"{part['title']}: {part['gib']:.1f} GiB"
    if part["key"] == "kernel":
        return text + ", the kernel's own memory"
    if part["key"] == "cache":
        return text + " of files read recently; mostly given back when programs need it"
    if "gpu_gib" not in part:
        return text
    text += f", {part['gpu_gib']:.1f} of it GTT (mapped by the GPU)" if part["gpu_gib"] >= 0.05 else ""
    if part.get("cache_gib", 0) >= 0.05:
        text += f"; and {part['cache_gib']:.1f} GiB of page cache"
    return text


def _spark(name, color, *, max_value=None):
    """ECharts options for a small line chart with no axes, labels or legend."""
    return {"animation": False,
            "grid": {"left": 2, "right": 2, "top": 4, "bottom": 2},
            "xAxis": {"type": "value", "show": False},
            "yAxis": {"type": "value", "show": False, "min": 0, **({"max": max_value} if max_value else {})},
            "tooltip": {"trigger": "axis", "valueFormatter": None},
            "series": [{"name": name, "type": "line", "showSymbol": False, "data": [],
                        "lineStyle": {"width": 1.5, "color": color},
                        "areaStyle": {"color": color, "opacity": 0.15}}]}


# The network card's sparklines, down in cyan and up in magenta: each has a scale of its own, so the two hues
# keep one from being read on the other's scale. The scale never goes below `TRAFFIC_FLOOR` bits per second,
# so that a trickle of background traffic draws as the trickle it is rather than filling the sparkline.
TRAFFIC_DOWN = "#0f9fb5"
TRAFFIC_UP = "#c2559b"
TRAFFIC_FLOOR = 8_000   # 1 kB/s


def _si_js(unit):
    """A JavaScript function giving a number with an SI prefix and `unit`, as `traffic.format_rate` and
    `traffic.format_bytes` do: three significant digits, `–` for none."""
    return f"""v => {{
  if (v == null) return '–';
  const p = ['', 'k', 'M', 'G', 'T']; let i = 0;
  while (Math.abs(v) >= 999.5 && i < p.length - 1) {{ v /= 1000; i++; }}
  const d = (i === 0 || Math.abs(v) >= 99.95) ? 0 : (Math.abs(v) >= 9.995 ? 1 : 2);
  return v.toFixed(d) + ' ' + p[i] + '{unit}';
}}"""


_RATE_FORMATTER = _si_js("bit/s")   # the tooltip of a traffic sparkline


def _traffic_spark(name, color):
    """A `_spark` for one direction of one interface's traffic, on a scale of its own."""
    options = _spark(name, color)
    options["yAxis"][":max"] = f"v => Math.max(v.max, {TRAFFIC_FLOOR})"
    options["tooltip"][":valueFormatter"] = _RATE_FORMATTER
    return options


# The traffic chart's stacks, one per interface, in shades of the direction's colour, light and dark
# alternating so that neighbours in a stack stay apart.
TRAFFIC_SHADES = {"down": (TRAFFIC_DOWN, "#7fd6e4", "#0a6878", "#b5e9f1"),
                  "up": (TRAFFIC_UP, "#e7a3cd", "#86346a", "#f3cfe5")}

# Hover text for a day: each interface's bytes, and with more than one, their total. A day with no record of
# an interface (before m97 counted traffic, or with it unplugged) has no bar and reads `–`.
_TRAFFIC_TOOLTIP = f"""params => {{
  const si = {_si_js("B")};
  let s = params[0].axisValueLabel + '<br>', total = 0;
  for (const p of params) {{ s += p.marker + p.seriesName + ': ' + si(p.value) + '<br>'; total += p.value || 0; }}
  if (params.length > 1) s += 'Total: ' + si(total);
  return s;
}}"""


def _traffic_chart():
    """ECharts options for one direction of the traffic card: a bar per day, interfaces stacked. The series are
    filled in as the interfaces are known."""
    axis = {"color": "#888"}
    return {"animation": False,
            "grid": {"left": 64, "right": 8, "top": 28, "bottom": 24},
            "legend": {"top": 0, "textStyle": axis, "itemWidth": 12, "itemHeight": 12},
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}, ":formatter": _TRAFFIC_TOOLTIP},
            "xAxis": {"type": "category", "data": [], "axisLabel": axis},
            "yAxis": {"type": "value", "min": 0,
                      "axisLabel": dict(axis, **{":formatter": _si_js("B")}),
                      "splitLine": {"lineStyle": {"color": "rgba(128,128,128,.2)"}}},
            "series": []}


# The usage chart's stacks, bottom up: (key in the usage payload, legend, colour). Idle takes the generation
# chart's purple and serving a lighter one, which stands out more on the dark background; loading takes the
# starting badge's amber, stopped its grey; m97 off is left nearly empty.
USAGE_SERIES = (("serving", "Serving", "#b4aaf7"),
                ("idle", "Loaded, idle", "#7c6cf0"),
                ("loading", "Loading", "#f2c037"),
                ("stopped", "Stopped", "#757575"),
                ("m97_off", "m97 off", "rgba(128,128,128,.18)"))

# Hover text for a day: each stack's hours and energy, the day's total energy, and the other GPU use.
_USAGE_TOOLTIP = """params => {
  const d = params[0].data;
  let s = d.date + '<br>', total = 0;
  for (const p of params) {
    s += p.marker + p.seriesName + ': ' + p.value.toFixed(1) + ' h';
    if (p.data.wh != null) { s += ', ' + p.data.wh + ' Wh'; total += p.data.wh; }
    s += '<br>';
  }
  return s + 'Energy: ' + total + ' Wh<br>Other GPU use: ' + d.gpu_other_h.toFixed(1) + ' h, ' + d.gpu_other_wh + ' Wh';
}"""


def _usage_chart():
    """ECharts options for the usage card: a stacked bar of hours per day."""
    axis = {"color": "#888"}
    return {"animation": False,
            "grid": {"left": 36, "right": 8, "top": 32, "bottom": 24},
            "legend": {"top": 0, "textStyle": axis, "itemWidth": 12, "itemHeight": 12},
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}, ":formatter": _USAGE_TOOLTIP},
            "xAxis": {"type": "category", "data": [], "axisLabel": axis},
            "yAxis": {"type": "value", "min": 0, "max": 24, "interval": 6,
                      "axisLabel": dict(axis, formatter="{value} h"),
                      "splitLine": {"lineStyle": {"color": "rgba(128,128,128,.2)"}}},
            "series": [{"name": title, "type": "bar", "stack": "day", "barMaxWidth": 28, "data": [],
                        "itemStyle": {"color": color}}
                       for _, title, color in USAGE_SERIES]}


def build(hub):
    """Register the page, `GET /api/status`, `GET /api/usage` and `POST /api/services`, all served by `hub`."""

    @app.get("/api/status")
    def api_status(history: int = 0):
        return report.snapshot(hub, history=bool(history))

    @app.get("/api/usage")
    def api_usage(days: int = 14):
        return report.usage_report(hub.usage, days=max(1, min(days, 3660)))

    @app.post("/api/services/{key}/{verb}")
    async def api_service(key: str, verb: str, request: Request):
        # For `m97 gufo restart` and the like, on the machine itself; the page's buttons go through `act`.
        if not access.is_local(request.client.host if request.client else None):
            return JSONResponse({"error": "only from the machine m97 runs on"}, status_code=403)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not access.token_matches(hub.control_token, token):
            return JSONResponse({"error": "only for the user m97 runs as: the token is missing or wrong"},
                                status_code=403)
        if key == "all" and verb in ("start", "stop"):
            outcome = await hub.run_all(verb)
            return {"services": {k: {"status": status, "error": error or None}
                                 for k, (status, error) in outcome.items()}}
        if key not in hub.services or verb not in ("start", "stop", "restart"):
            return JSONResponse({"error": f"no such service or action: {key} {verb}"}, status_code=404)
        outcome = await hub.run_action(key, verb)
        if outcome is None:
            return JSONResponse({"error": f"{hub.services[key].title} is {hub.status(key)}; try again when that is done"},
                                status_code=409)
        status, error = outcome
        return {"status": status, "error": error or None}

    @ui.page("/")
    async def index(client):
        ui.page_title(f"m97 · {socket.gethostname()}")
        dark = ui.dark_mode(True)
        # Quasar marks a disabled button only by fading it to 70 % opacity, which beside an enabled one reads as a
        # slightly different shade of the same button. Grey it out instead.
        ui.add_css(".q-btn.disabled { opacity: 0.3 !important; filter: grayscale(1); }")
        ui.add_css(".q-card { border-radius: 10px; } .q-btn { border-radius: 8px; }")
        # Quasar's red (#c10015) is 2.6:1 on the dark background; red-400 is 6.1:1 there, though too light on
        # white. Its variable reaches the Stop buttons and the error text alike. `!important` because Quasar
        # sets the variable as an inline style on <body>, which an ordinary rule cannot override.
        ui.add_css(".body--dark { --q-negative: #f87171 !important; }")
        ui.add_css(MEMORY_CSS)

        # The viewer's choice of dark or light is kept in their browser, which may refuse storage (a private
        # window, blocked site data); then the page simply opens dark.
        def toggle_dark():
            dark.set_value(not dark.value)
            ui.run_javascript(f"try {{ localStorage.setItem('m97-dark', '{'1' if dark.value else '0'}') }} catch (e) {{}}")
        unlocked = {"by_pin": False}   # per page: a right PIN opens the buttons until the page is reloaded

        with ui.header().classes("items-center justify-between px-4 py-2"):
            ui.label(f"m97 · {socket.gethostname()}").classes("text-lg font-medium")
            with ui.row().classes("items-center gap-2"):
                clock_label = ui.label().classes("text-sm opacity-80")
                ui.button(icon="contrast", on_click=toggle_dark).props(
                    "flat round dense color=white").tooltip("Dark or light")

        with ui.column().classes("w-full max-w-6xl mx-auto p-4 gap-4"):

            # ---- Services
            with ui.card().props("flat bordered").classes("w-full"):
                with ui.row().classes("w-full items-center gap-3"):
                    ui.label("Services").classes("text-base font-medium")
                    ui.space()
                    start_all_button = ui.button("Start all", on_click=lambda: act_all("start")).props("unelevated")
                    stop_all_button = ui.button("Stop all", on_click=lambda: act_all("stop"),
                                                color="negative").props("outline")
                rows = {}
                for key, service in hub.services.items():
                    with ui.row().classes("w-full items-center gap-3"):
                        ui.label(service.title).classes("w-28 font-medium")
                        badge = ui.badge("…")
                        spinner = ui.spinner(size="1.2em")
                        detail = ui.label().classes("text-sm opacity-70")
                        address = ui.link(new_tab=True).classes("text-sm font-mono")
                        address_plain = ui.label().classes("text-sm font-mono opacity-80")
                        scope = ui.label().classes("text-sm opacity-70")
                        ui.space()
                        start_button = ui.button("Start", on_click=lambda k=key: act(k, "start")).props("unelevated")
                        stop_button = ui.button("Stop", on_click=lambda k=key: act(k, "stop"),
                                                color="negative").props("outline")
                    with ui.column().classes("w-full gap-0") as error:
                        error_summary = ui.label().classes("text-sm text-negative")
                        with ui.expansion("Details").props("dense").classes("text-sm w-full") as error_more:
                            error_details = ui.label().classes("text-xs font-mono whitespace-pre-wrap opacity-80")
                    rows[key] = (badge, spinner, detail, (address, address_plain, scope), start_button, stop_button,
                                 (error, error_summary, error_more, error_details))
                with ui.row().classes("w-full items-center gap-3"):
                    lock_note = ui.label().classes("text-sm opacity-70")
                    pin_input = ui.input("PIN", password=True).props("dense outlined").classes("w-32")

            # One grid per theme, so that each starts a row of its own at any width; auto-fill rather than
            # auto-fit, so that a grid of two cards keeps the columns of one of three and the cards line up.
            # ---- Load and power
            with ui.grid(columns="repeat(auto-fill, minmax(17rem, 1fr))").classes("w-full gap-4"):
                # CPU and GPU start alike, a readout over a load sparkline of the same height and scale, so the
                # two sparklines sit level across the row and the same height means the same load in both.
                with ui.card().props("flat bordered"):
                    ui.label("CPU").classes("text-base font-medium")
                    cpu_load_label = ui.label().classes("text-xl")
                    cpu_chart = ui.echart(_spark("CPU %", "#3b9ede", max_value=100)).classes("w-full h-16")
                    # One column per physical core, holding a bar per hardware thread of that core; 16 columns
                    # to a row.
                    thread_bars = {}   # CPU number -> (fill, tooltip, core)
                    with ui.element("div").classes("w-full grid gap-x-[3px] gap-y-2").style(
                            f"grid-template-columns: repeat({min(16, len(hub.cpu_cores)) or 1}, minmax(0, 1fr))"):
                        for core, threads in enumerate(hub.cpu_cores):
                            with ui.element("div").classes("flex flex-col gap-[2px]"):
                                for cpu in threads:
                                    with ui.element("div").classes("relative h-5 rounded-sm overflow-hidden").style(
                                            "background: rgba(128,128,128,.2)"):
                                        fill = ui.element("div").classes("absolute bottom-0 left-0 right-0").style(
                                            "background: #3b9ede; height: 0%")
                                        thread_bars[cpu] = (fill, ui.tooltip(), core)
                    cpu_label = ui.label().classes("text-sm opacity-70 mt-auto")

                with ui.card().props("flat bordered"):
                    ui.label("GPU").classes("text-base font-medium")
                    gpu_load_label = ui.label().classes("text-xl")
                    gpu_chart = ui.echart(_spark("GPU %", "#2f9e72", max_value=100)).classes("w-full h-16")
                    gpu_label = ui.label().classes("text-sm opacity-70 mt-auto")

                with ui.card().props("flat bordered"):
                    ui.label("Power and temperatures").classes("text-base font-medium")
                    power_label = ui.label().classes("text-xl")
                    power_chart = ui.echart(_spark("W", "#e8833a")).classes("w-full h-16")
                    temp_label = ui.label().classes("text-sm opacity-70")

            # ---- Memory and network
            with ui.grid(columns="repeat(auto-fill, minmax(17rem, 1fr))").classes("w-full gap-4"):
                with ui.card().props("flat bordered"):
                    ui.label("Memory").classes("text-base font-medium")
                    ram_label = ui.label().classes("text-sm")
                    # A slot per possible part, in the bar and in the legend, each refresh giving it the part
                    # that falls there: its colour, its width in proportion to its size, its text. Slots left
                    # over are hidden.
                    memory_slots, memory_legend = [], []
                    memory_order = []   # the program parts' order on this page, for `_keep_order`
                    with ui.element("div").classes("w-full flex gap-[2px] h-[10px] rounded-full overflow-hidden"
                                                   ) as memory_bar:
                        for _ in range(len(hub.services) + 4):
                            with ui.element("div").classes("h-full min-w-0") as block:
                                memory_slots.append((block, ui.tooltip()))
                    with ui.row().classes("w-full gap-x-3 gap-y-0 mt-1"):
                        for _ in memory_slots:
                            with ui.row().classes("items-center gap-1 no-wrap") as item:
                                swatch = ui.element("div").classes("w-[10px] h-[10px] rounded-sm")
                                memory_legend.append((item, swatch, ui.label().classes("text-xs")))
                    gtt_label = ui.label().classes("text-sm mt-2")
                    gtt_bar = ui.linear_progress(show_value=False, color="secondary").props("rounded size=10px")

                # One block per interface that is up, rebuilt when that set changes: its name and Wi-Fi network,
                # then down and up, each a rate over a sparkline of its own, and the totals.
                with ui.card().props("flat bordered"):
                    ui.label("Network").classes("text-base font-medium")
                    interfaces_box = ui.column().classes("w-full gap-3")
                    interface_blocks = {}   # name -> (title, (down label, chart), (up label, chart), totals, tooltip)
                    no_interfaces = ui.label("No network interface is up.").classes("text-sm opacity-70")
                    traffic_totals = {}     # name -> (totals text, per-day text), refreshed once a minute

            # ---- Model and generation
            with ui.grid(columns="repeat(auto-fill, minmax(17rem, 1fr))").classes("w-full gap-4"):
                with ui.card().props("flat bordered"):
                    ui.label("Model").classes("text-base font-medium")
                    model_label = ui.label().classes("text-xl")
                    model_detail = ui.label().classes("text-sm opacity-70")
                    sessions_row = ui.row().classes("w-full gap-1 mt-2")
                    session_bars = []   # (bar, tooltip) per session, rebuilt when the count changes
                    sessions_label = ui.label().classes("text-sm opacity-70")

                with ui.card().props("flat bordered"):
                    ui.label("Generation").classes("text-base font-medium")
                    speed_label = ui.label().classes("text-xl")
                    speed_chart = ui.echart(_spark("tok/s", "#7c6cf0")).classes("w-full h-16")
                    live_label = ui.label().classes("text-sm")
                    prefill_label = ui.label().classes("text-sm")
                    last_label = ui.label().classes("text-sm opacity-70")

            # ---- Recent requests
            with ui.card().props("flat bordered").classes("w-full"):
                ui.label("Recent requests").classes("text-base font-medium")
                columns = [{"name": "time", "label": "Time", "field": "time", "align": "left"},
                           {"name": "tokens", "label": "Prompt → generated", "field": "tokens", "align": "right"},
                           {"name": "output", "label": "Generation", "field": "output", "align": "right"},
                           {"name": "decode", "label": "Decoding", "field": "decode", "align": "right"},
                           {"name": "prefill", "label": "Prefill", "field": "prefill", "align": "right"},
                           {"name": "ttft", "label": "First token", "field": "ttft", "align": "right"},
                           {"name": "duration", "label": "Duration", "field": "duration", "align": "right"},
                           {"name": "finish", "label": "Finish", "field": "finish", "align": "left"}]
                table = ui.table(columns=columns, rows=[], row_key="id").props("flat dense").classes("w-full")
                no_requests = ui.label("No finished requests yet.").classes("text-sm opacity-70")

            # ---- Usage
            with ui.card().props("flat bordered").classes("w-full"):
                ui.label("Usage, last 14 days").classes("text-base font-medium")
                # The chart and, beside it, the totals for gufo and for the other GPU use; on a phone, one under
                # the other.
                with ui.element("div").classes("w-full grid gap-4 grid-cols-1 md:grid-cols-[minmax(0,1fr)_14rem]"):
                    usage_chart = ui.echart(_usage_chart()).classes("w-full h-64")
                    usage_totals = []   # (key in the usage payload, today label, 14-day label)
                    with ui.column().classes("gap-3 md:pt-8"):
                        for key, title, maybe_note in (
                                ("serving", "gufo serving", None),
                                ("idle", "gufo loaded, idle", None),
                                ("gpu_other", "Other GPU use", f"GPU busier than {usage.GPU_OTHER_PCT} % while gufo "
                                                               f"is not serving, whatever is using it.")):
                            with ui.column().classes("gap-1"):
                                ui.label(title).classes("text-sm font-medium")
                                usage_totals.append((key, ui.label().classes("text-sm"), ui.label().classes("text-sm")))
                                if maybe_note:
                                    ui.label(maybe_note).classes("text-xs opacity-70")
                ui.label("m97 off: time m97 did not see, with the machine off or asleep, or m97 not running."
                         ).classes("text-xs opacity-70")

            # ---- Network traffic
            # Down and up each on a chart of its own, since one scale for both would flatten the upload.
            with ui.card().props("flat bordered").classes("w-full"):
                ui.label("Network traffic, last 14 days").classes("text-base font-medium")
                traffic_charts = {}   # "down" / "up" -> chart
                for way, title in (("down", "↓ Down"), ("up", "↑ Up")):
                    ui.label(title).classes("text-sm font-medium mt-2")
                    traffic_charts[way] = ui.echart(_traffic_chart()).classes("w-full h-48")

        async def may_act():
            """Whether a button press may act; off the trusted networks, checks the PIN, telling the viewer if not."""
            decision = await hub.decision()
            if decision.allowed or unlocked["by_pin"]:
                return True
            if not decision.pin_required:
                ui.notify(decision.reason, type="warning", multi_line=True)
                return False
            if not hub.pin_allowed(client.ip):
                ui.notify("Too many wrong PINs. Try again in a few minutes.", type="negative")
                return False
            if not access.pin_matches(hub.settings["access"]["pin"], pin_input.value):
                hub.pin_failed(client.ip)
                ui.notify("Wrong PIN.", type="negative")
                return False
            unlocked["by_pin"] = True
            pin_input.value = ""
            return True

        async def act(key, verb):
            if await may_act():
                hub.start_service(key) if verb == "start" else hub.stop_service(key)

        async def act_all(verb):
            if await may_act():
                hub.start_all() if verb == "start" else hub.stop_all()

        def refresh_access():
            decision = hub.access
            open_ = decision.allowed or unlocked["by_pin"]
            lock_note.text = "Unlocked with the PIN." if unlocked["by_pin"] and not decision.allowed else decision.reason
            pin_input.visible = decision.pin_required and not open_
            return open_ or decision.pin_required

        def refresh():
            clock_label.text = datetime.datetime.now().strftime("%H:%M:%S")
            usable = refresh_access()
            # The same rules as each row's buttons, over all the rows; a service started outside m97 has nothing
            # for Stop all to do.
            statuses = {key: hub.status(key) for key in hub.services}
            start_all_button.enabled = usable and "stopped" in statuses.values()
            stop_all_button.enabled = usable and any(status in ("running", "starting", "unknown")
                                                     and hub.state[key] != "outside"
                                                     for key, status in statuses.items())

            for key, (badge, spinner, detail, (address, address_plain, scope), start_button, stop_button,
                      (error, error_summary, error_more, error_details)) in rows.items():
                status = hub.status(key)
                badge.text = status
                background, foreground = STATUS_COLORS[status]
                badge.style(f"background: {background} !important; color: {foreground} !important")
                spinner.visible = status in ("starting", "stopping")
                service, where = hub.services[key], hub.scope[key]
                detail.text = hub.shown_note(key)
                url = services.service_url(service, where) or ""
                address.text = url
                address.props(f'href="{url}"')
                address.visible = bool(url) and service.browsable
                address_plain.text = url
                address_plain.visible = bool(url) and not service.browsable
                scope.text = {"all": "all interfaces", "local": "this machine only"}.get(where, "")
                # Stop stays available while starting: it cancels the start and removes the container.
                start_button.enabled = usable and status == "stopped"
                stop_button.enabled = usable and status in ("running", "starting", "unknown")
                # A live error, or one remembered from before m97 restarted. What to read comes before the
                # first blank line; the rest, usually log lines, is folded away.
                message = hub.error[key] or hub.problem[key]
                summary, _, details = message.partition("\n\n")
                error_summary.text, error_details.text = summary, details
                error_more.visible = bool(details)
                error.visible = bool(message)

            props = hub.props or {}
            if hub.ready["gufo"]:
                model_label.text = props.get("model_alias") or props.get("model") or "?"
                n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx")
                version = (props.get("build_info") or "").split(" ")[0]
                parts = [f"{n_ctx // 1024} Ki context" if n_ctx else "", f"gufo {version}" if version else ""]
                model_detail.text = " · ".join(part for part in parts if part)
            else:
                model_label.text = {"starting": "loading…", "stopping": "stopping…"}.get(hub.status("gufo"), "not running")
                model_detail.text = ""
            if len(session_bars) != len(hub.slots):
                sessions_row.clear()
                session_bars.clear()
                with sessions_row:
                    for _ in hub.slots:
                        with ui.element("div").classes("h-3 flex-1 rounded") as bar:
                            session_bars.append((bar, ui.tooltip()))
            refresh_interfaces()
            for (bar, tip), slot in zip(session_bars, hub.slots):
                # A busy session's bar is filled as far as its context is: a request running away in a loop
                # shows as a bar creeping across. While its prompt is prefilled, the part still to compute is
                # the darker purple, and the computed part creeps across it.
                if not slot["busy"]:
                    background = "rgba(128,128,128,.25)"
                elif slot["fill"] is None:
                    background = CONTEXT_USED
                elif slot["prefilling"] and slot["n_ctx"]:
                    edge = max(2.0, 100 * (slot["cached"] + slot["prefill_done"]) / slot["n_ctx"])
                    end = max(edge, 100 * slot["fill"])
                    background = (f"linear-gradient(to right, {CONTEXT_USED} {edge:.1f}%, {CONTEXT_PREFILL} {edge:.1f}%, "
                                  f"{CONTEXT_PREFILL} {end:.1f}%, {CONTEXT_FREE} {end:.1f}%)")
                else:
                    edge = max(2.0, 100 * slot["fill"])   # a sliver even when nearly empty, to read as busy
                    background = f"linear-gradient(to right, {CONTEXT_USED} {edge:.1f}%, {CONTEXT_FREE} {edge:.1f}%)"
                bar.style(f"background: {background}")
                if slot["prefilling"]:
                    progress = _prefill_text(slot["prefill_done"], slot["prefill_total"], slot["prefill_tps"],
                                             slot["prefill_eta_s"], unit=" tokens")
                    tip.text = (f"session {slot['id']}: prefill {progress}; "
                                f"context {_fmt(slot['prompt_tokens'], ',')} of {_fmt(slot['n_ctx'], ',')} tokens")
                elif slot["busy"]:
                    used = (slot["prompt_tokens"] or 0) + (slot["decoded"] or 0)
                    tip.text = (f"session {slot['id']}: generating at {_fmt(slot['tps'], '.1f', ' tok/s')}; "
                                f"context {used:,} of {_fmt(slot['n_ctx'], ',')} tokens "
                                f"({_fmt(None if slot['fill'] is None else 100 * slot['fill'], '.1f', ' %')}), "
                                f"{_fmt(slot['decoded'], ',')} generated")
                else:
                    tip.text = f"session {slot['id']}: idle"
            busy_slots = [s for s in hub.slots if s["busy"]]
            fills = [s["fill"] for s in busy_slots if s["fill"] is not None]
            deferred = hub.metrics.get("llamacpp:requests_deferred") or 0
            sessions_label.text = " · ".join(part for part in (
                f"{len(busy_slots)} of {len(hub.slots)} sessions busy" if hub.slots else "",
                f"{deferred:.0f} waiting" if deferred else "",
                # One decimal below 10 %, where whole percents would read "0 %" for a session that is busy.
                f"fullest context {100 * max(fills):.{1 if max(fills) < 0.1 else 0}f} %" if fills else "") if part)

            speed_label.text = _fmt(hub.gen_tps, ".1f", " tok/s") if hub.ready["gufo"] else "–"
            # A session still prefilling has generated nothing yet; the prefill line below speaks for it.
            live = [slot["tps"] for slot in hub.slots
                    if slot["busy"] and not slot["prefilling"] and slot["tps"] is not None]
            # Blank rather than hidden when nothing is decoding, so the line keeps its height and the page below
            # does not jump with every short request. An empty label has no height; a no-break space has one.
            live_label.text = (f"Now, per session: {' · '.join(f'{tps:.1f}' for tps in live)} tok/s" if live
                               else "\u00a0")  # NO-BREAK SPACE
            prefill = gufo.prefill_summary(hub.slots) if hub.ready["gufo"] else None
            if prefill is None:
                prefill_label.text = "\u00a0"  # NO-BREAK SPACE, as above
            else:
                how_many = f" ({prefill['sessions']} sessions)" if prefill["sessions"] > 1 else ""
                prefill_label.text = (f"Prefill{how_many}: "
                                      + _prefill_text(prefill["done"], prefill["total"], prefill["tps"], prefill["eta_s"]))
            if hub.requests:
                last = hub.requests[-1]
                last_label.text = (f"Last request: {_fmt(gufo.output_tps(last), '.1f')} tok/s generation "
                                   f"({_fmt(last.get('decode_tps'), '.1f')} decoding), "
                                   f"{_fmt(last.get('prefill_tps'), '.0f')} tok/s prefill")
            else:
                last_label.text = ""

            s = hub.latest
            power_label.text = _fmt(s.get("ppt_w"), ".1f", " W")
            temp_label.text = f"CPU {_fmt(s.get('cpu_temp_c'), '.0f', ' °C')} · GPU {_fmt(s.get('gpu_temp_c'), '.0f', ' °C')}"
            cpu_load_label.text = _fmt(s.get("cpu_busy_pct"), ".0f", " %")
            gpu_load_label.text = _fmt(s.get("gpu_busy_pct"), ".0f", " %")
            gpu_label.text = f"clock {_fmt(s.get('gpu_mhz'), '.0f', ' MHz')}"
            ram_used, ram_total = s.get("ram_used_gib"), s.get("ram_total_gib")
            ram_label.text = (f"RAM {_fmt(ram_used, '.1f')} of {_fmt(ram_total, '.0f', ' GiB')} · "
                              f"{_fmt(s.get('ram_available_gib'), '.1f', ' GiB')} available")
            # Under 0.05 GiB a part would be little more than its gap, and the legend would say 0.0.
            parts = {part["key"]: part for part in report.memory_parts(
                s, hub.memory, {key: service.title for key, service in hub.services.items()})
                if part["gib"] >= 0.05}
            programs = {key: part["gib"] for key, part in parts.items() if key not in ("kernel", "cache", "free")}
            memory_order[:] = _keep_order(memory_order, programs)
            shown = [parts[key] for key in [*memory_order, "kernel", "cache", "free"] if key in parts]
            for i, ((block, tip), (item, swatch, label)) in enumerate(zip(memory_slots, memory_legend)):
                block.visible = item.visible = i < len(shown)
                if i < len(shown):
                    part = shown[i]
                    block.classes(replace=f"m97-mem-{part['key']} h-full min-w-0")
                    block.style(f"flex: {part['gib']:.3f} 1 0")
                    swatch.classes(replace=f"m97-mem-{part['key']} w-[10px] h-[10px] rounded-sm")
                    tip.text = _memory_text(part)
                    label.text = f"{part['title']} {part['gib']:.1f}"
            memory_bar.props(f'role="img" aria-label="{". ".join(_memory_text(p) for p in shown)}"')
            gtt_used, gtt_total = s.get("gtt_used_gib"), s.get("gtt_total_gib")
            gtt_label.text = f"GTT (mapped by the GPU) {_fmt(gtt_used, '.1f')} of {_fmt(gtt_total, '.0f', ' GiB')}"
            gtt_bar.value = gtt_used / gtt_total if gtt_used is not None and gtt_total else 0

            per_thread = s.get("cpu_thread_pct") or {}
            for cpu, (fill, tip, core) in thread_bars.items():
                pct = per_thread.get(cpu)
                fill.style(f"background: #3b9ede; height: {0 if pct is None else min(100.0, pct):.0f}%")
                tip.text = f"core {core}, CPU {cpu}: {_fmt(pct, '.0f', ' %')}"
            busy = [pct for pct in per_thread.values() if pct is not None]
            cpu_label.text = " · ".join(part for part in (
                f"{len(hub.cpu_cores)} cores, {len(per_thread)} threads" if per_thread else "",
                f"busiest {max(busy):.0f} %" if busy else "",
                f"load {_fmt(s.get('load1'), '.2f')}") if part)

            now = time.monotonic()
            for chart, series in ((speed_chart, "gen_tps"), (power_chart, "ppt_w"), (cpu_chart, "cpu_busy_pct"),
                                  (gpu_chart, "gpu_busy_pct")):
                chart.options["xAxis"]["min"] = -hub.settings["history"]["seconds"]
                chart.options["xAxis"]["max"] = 0
                chart.options["series"][0]["data"] = [[round(t - now, 1), values[series]]
                                                      for t, values in hub.history if values[series] is not None]
                chart.update()

            table.rows = [{"id": r.get("request", i),
                           "time": r["time"].astimezone().strftime("%H:%M:%S"),
                           "tokens": f"{_fmt(r.get('prompt_tokens'), ',d')} → {_fmt(r.get('generated_tokens'), ',d')}",
                           "output": _fmt(gufo.output_tps(r), ".1f", " tok/s"),
                           "decode": _fmt(r.get("decode_tps"), ".1f", " tok/s"),
                           "prefill": _prefill_cell(r),
                           "ttft": _fmt(_ms_to_s(r.get("ttft_ms")), ".2f", " s"),
                           "duration": _fmt(_ms_to_s(r.get("duration_ms")), ".1f", " s"),
                           "finish": str(r.get("finish", "–"))}
                          for i, r in enumerate(reversed(hub.requests))]
            table.visible = bool(hub.requests)
            no_requests.visible = not hub.requests

        def refresh_interfaces():
            up = sorted(name for name, i in hub.interfaces.items() if i["up"])
            if up != list(interface_blocks):
                interfaces_box.clear()
                interface_blocks.clear()
                with interfaces_box:
                    for name in up:
                        with ui.column().classes("w-full gap-0"):
                            title = ui.label().classes("text-sm font-medium")
                            ways = []
                            for way, arrow, color in (("down", "↓", TRAFFIC_DOWN), ("up", "↑", TRAFFIC_UP)):
                                label = ui.label().classes("text-lg")
                                chart = ui.echart(_traffic_spark(f"{arrow} {name}", color)).classes("w-full h-10")
                                ways.append((label, chart))
                            # The tooltip sits on a wrapper, so the faded text does not fade it too.
                            with ui.element("div").classes("mt-1"):
                                totals = ui.label().classes("text-sm opacity-70 whitespace-pre-line")
                                tooltip = ui.tooltip().classes("text-sm whitespace-pre font-mono")
                        interface_blocks[name] = (title, *ways, totals, tooltip)
            no_interfaces.visible = not up
            now = time.monotonic()
            for name, (title, (down_label, down_chart), (up_label, up_chart), totals, tooltip) in interface_blocks.items():
                maybe_ssid = hub.ssids.get(name)
                title.text = f"{name} · {maybe_ssid}" if maybe_ssid else name
                i = hub.interfaces[name]
                down_label.text = f"↓ {traffic.format_rate(i['down_bit_s'])}"
                up_label.text = f"↑ {traffic.format_rate(i['up_bit_s'])}"
                for k, chart in enumerate((down_chart, up_chart)):
                    chart.options["xAxis"]["min"] = -hub.settings["history"]["seconds"]
                    chart.options["xAxis"]["max"] = 0
                    chart.options["series"][0]["data"] = [
                        [round(t - now, 1), values["traffic"][name][k]] for t, values in hub.history
                        if values.get("traffic", {}).get(name, (None, None))[k] is not None]
                    chart.update()
                totals.text, tooltip.text = traffic_totals.get(name, ("", ""))

        def refresh_traffic_totals(days):
            """Today's and the 14 days' totals per interface, and each day's in the tooltip."""
            traffic_totals.clear()
            for name in {name for d in days for name in d["traffic"]}:
                def carried(d, way, name=name):
                    """The day's bytes one way, `None` for a day with no record of the interface."""
                    return d["traffic"][name][f"{way}_bytes"] if name in d["traffic"] else None

                def both(down, up):
                    return f"↓ {traffic.format_bytes(down)} ↑ {traffic.format_bytes(up)}"
                total = {way: sum(carried(d, way) or 0 for d in days) for way in ("down", "up")}
                per_day = "\n".join(f"{datetime.date.fromisoformat(d['date']):%a %e}  "
                                     f"↓ {traffic.format_bytes(carried(d, 'down')):>9}  "
                                     f"↑ {traffic.format_bytes(carried(d, 'up')):>9}" for d in days)
                traffic_totals[name] = (f"Today {both(carried(days[-1], 'down'), carried(days[-1], 'up'))}\n"
                                        f"14 days {both(total['down'], total['up'])}", per_day)

        def refresh_traffic_chart(days):
            names = sorted({name for d in days for name in d["traffic"]})
            labels = [datetime.date.fromisoformat(d["date"]).strftime("%a %-d") for d in days]
            for way, chart in traffic_charts.items():
                shades = TRAFFIC_SHADES[way]
                chart.options["xAxis"]["data"] = labels
                chart.options["series"] = [
                    {"name": name, "type": "bar", "stack": way, "barMaxWidth": 28,
                     "itemStyle": {"color": shades[k % len(shades)]},
                     "data": [d["traffic"][name][f"{way}_bytes"] if name in d["traffic"] else None for d in days]}
                    for k, name in enumerate(names)]
                chart.update()

        def refresh_usage():
            days = report.usage_report(hub.usage, days=14)["days"]
            refresh_traffic_totals(days)
            refresh_traffic_chart(days)
            usage_chart.options["xAxis"]["data"] = [
                datetime.date.fromisoformat(d["date"]).strftime("%a %-d") for d in days]
            for series, (key, _, _) in zip(usage_chart.options["series"], USAGE_SERIES):
                series["data"] = [{"value": d[f"{key}_h"], "wh": d.get(f"{key}_wh"), "date": d["date"],
                                   "gpu_other_h": d["gpu_other_h"], "gpu_other_wh": d["gpu_other_wh"]}
                                  for d in days]
            usage_chart.update()
            for key, today_label, total_label in usage_totals:
                today = days[-1]
                today_label.text = f"Today {today[f'{key}_h']:.1f} h, {today[f'{key}_wh']} Wh"
                hours = sum(d[f"{key}_h"] for d in days)
                energy = sum(d[f"{key}_wh"] for d in days)
                total_label.text = f"14 days {hours:.1f} h, {energy} Wh"

        refresh()
        ui.timer(hub.interval, refresh)
        refresh_usage()
        ui.timer(60.0, refresh_usage)   # the bars move by minutes, so once a minute is enough

        await client.connected()
        try:
            stored = await ui.run_javascript("try { return localStorage.getItem('m97-dark') } catch (e) { return null }")
        except TimeoutError:
            stored = None
        if stored in ("0", "1"):
            dark.set_value(stored == "1")

    app.on_startup(hub.start)
    app.on_shutdown(hub.stop)


def _prefill_text(done, total, maybe_tps, maybe_eta_s, *, unit=""):
    """`1,420 tok/s · 8,192 of 20,224 · 11 s left`, leaving out what is not known yet; `unit` follows the
    token counts."""
    parts = [f"{maybe_tps:,.0f} tok/s" if maybe_tps is not None else None,
             f"{done:,} of {total:,}{unit}",
             _left(maybe_eta_s)]
    return " · ".join(part for part in parts if part)


def _left(maybe_seconds):
    if maybe_seconds is None:
        return None
    if maybe_seconds < 90:
        return f"{maybe_seconds:.0f} s left"
    return f"{maybe_seconds / 60:.1f} min left"


def _ms_to_s(value):
    return value / 1000 if isinstance(value, (int, float)) else None


def _prefill_cell(record):
    """Prefill speed for the recent-requests table, or "cached" when the whole prompt came from the cache."""
    if gufo.prompt_fully_cached(record):
        return "cached"
    return _fmt(record.get("prefill_tps"), ".0f", " tok/s")
