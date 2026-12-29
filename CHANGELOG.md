# Changelog

All notable user-visible changes to **m97** are documented here.

This project adheres to [semantic versioning](https://semver.org/). Dates are ISO 8601 (YYYY-MM-DD).

---

## 0.5.1 (in progress)

*No user-visible changes yet.*

## 0.5.0 — Owl service — 2026-12-29

### Added

- **A Network card**: each network interface that is up, with its Wi-Fi network's name, and its traffic down and up.
  - Each direction has a rate in bits per second over a graph of its own scale, so a slow upload still reads beside a fast download.
  - Today's and the last 14 days' traffic below, with each day's on hover. Kept per day in `usage.json`, beside the usage tally.
  - At the bottom of the page, the last 14 days as bars, down and up each on a chart of its own, interfaces stacked.
  - Traffic while m97 was down is counted too, if the machine was not rebooted meanwhile.
  - Only hardware interfaces count: a container's network, a bridge or a VPN tunnel would count the same traffic twice.
  - The same figures in `/api/status` (`interfaces`, and `traffic` under `usage` and `history`), in `/api/usage`, and in `m97 report`.

### Changed

- **The cards are grouped by theme**, each group starting a row of its own: CPU, GPU, and power and temperatures; then memory and network; then the model and generation, above the recent requests.
- **Autostart and Start all space the starts**: while one service is starting, the next waits until 10 s have passed and the disk is not busy (I/O pressure under 25%).
  - At boot, a service started while gufo loaded its model took a couple of minutes to come up, and Raven-server's Chrome often gave up and fell back to Firefox.
  - The service waiting says so beside its status: "autostart: waiting while gufo starts".

### Fixed

- **Autostart waits until NetworkManager has brought up all its connections**, not only the first one. On a machine with a cable and Wi-Fi, the services could start on the one that came up first, and serve this machine only, when it was the Wi-Fi that made the network trusted.
- **`m97 gufo start` and `restart` report the service running once it is**, instead of "starting" until the page's next refresh. Likewise for the other services, and for the page's buttons.

## 0.4.0 — Quoth the Raven — 2026-12-10

### Added

- **Start, stop and restart the services from a shell**: `m97 gufo restart`, and likewise `start`, `stop`, and `m97 openwebui ...`.
  - They go through the running m97, as the page's buttons do, so autostart remembers the outcome. A restart counts as wanted running throughout.
  - The command waits until the action is done, and exits with status 1 if it failed.
  - It works on the server itself, for the user m97 runs as: m97 writes a token at each start to `~/.local/state/m97/control-token`, readable by that user only.
  - A changed `settings.toml` reaches the services only after m97 itself restarts: `m97 stop`, `m97 start`, then the restart.
- **Raven-server and raven-mcp as optional services**, for [Raven](https://github.com/Technologicat/raven)'s web search, page fetch and lorebook over MCP, for Open WebUI and other LLM frontends. Off unless their `command` is set in `[raven-server]` and `[raven-mcp]`.
  - Each gets a row on the page, autostart, crash reports, and `m97 raven-server` / `m97 raven-mcp` with `start`, `stop` or `restart`. Autostart brings up Raven-server first.
  - They run as transient systemd user units, `m97-raven-server` and `m97-raven-mcp`, so they keep running across a restart of m97; their logs are in the journal.
  - raven-mcp is pointed at the Raven-server m97 runs. Both serve the LAN on a trusted network, like the containers.
  - One run by hand shows as running, "started outside m97", and m97 does not stop it.
  - `/api/status` gives each service its `title`, its `unit` state, and the `note` shown beside its status.
- **Start all and Stop all**, at the top of the Services card.
  - Start all starts each stopped service after the ones it needs: Open WebUI once gufo is up, raven-mcp once Raven-server is. Stop all stops them in the reverse order.
  - Stop all leaves alone a service started outside m97. Pressing one while the other is under way cancels the services still waiting.
  - From a shell, `m97 all start` and `m97 all stop`, which wait until every service is done and report each one.
  - The single Start and Stop keep the same order: Start on Open WebUI while gufo is starting waits until gufo is up. With gufo stopped, it is refused, saying to start gufo first.
- **What holds the RAM**, on the Memory card: a bar of its parts, largest first, with a legend and a tooltip on each part.
  - Each service's part counts its RAM and its GTT together, so it answers whether another model or service would fit. Then other programs, the kernel, the page cache (hatched, since most of it is given back when needed), and the free rest.
  - The RAM line says how much is available too.
  - The same parts in `/api/status`, under `memory`, and as a line in `m97 report`.
- **The prefill under way**, for a long prompt computed afresh, say a long chat resumed after its cache is gone.
  - The Generation card gets a line while it runs: `Prefill: 1,365 tok/s · 4,096 of 40,516 · 27 s left`.
  - On the Model card, the session's bar shows the part still to compute in a darker purple, with the computed part creeping across it.
  - The same figures in `/api/status`, per session and in total, and a `prefill` line in `m97 report`.

## 0.3.0 — Midnight oil — 2026-11-24

### Added

- **How the machine's time is spent, per day.** A Usage card at the bottom of the page shows the last 14 days as stacked bars of hours: serving, loaded and idle, loading, stopped, and "m97 off" for the time m97 did not see.
  - Beside it, hours and energy for today and the 14 days: gufo serving, gufo loaded and idle, and other GPU use — the GPU busy while gufo is not serving, whatever is using it.
  - Hovering over a day gives each category's energy in Wh as well.
  - For scripts and agents, `/api/usage?days=N`, and a `usage` key in `/api/status`; `m97 report` prints a line for today and one for the last 7 days.
  - m97 counts it as it samples, and keeps the tally in `~/.local/state/m97/usage.json`.
- **Host folders mounted read-only into Open WebUI**, for its plugins to read: `mounts` in `[openwebui]`, as `"host:container"` strings.
  - A host path that does not exist is skipped, with a warning in the log, rather than keeping Open WebUI from starting.

### Fixed

- **The page no longer jumps up and down while short requests come and go.** The Generation card's "Now, per session" line keeps its space when nothing is decoding.
- **For about a second after m97 started, a service that had been running for hours read as "starting".**
  - m97 had not yet asked the service whether it was ready. Until it has, the status is now `unknown`, on the page, in `/api/status` and in `m97 report`.

## 0.2.0 — Owl post — 2026-11-20

### Added

- **The dashboard's data as JSON, at `/api/status`**, for scripts and for AI agents on other machines: services, model, sessions, sensors and recent requests, with the graphs' series on `?history=1`. Read-only, and open like the page.
  - `m97 report` prints the same as text, from this machine's m97 or another's (`--url`); `--json` gives the data unformatted.
  - Numbers carry the decimals the page shows them with, so a figure quoted from the data is the one a person sees on the page.

## 0.1.0 — Night watch — 2026-11-19

Initial release.
