# Deferred TODOs

<!-- New items go below this line. -->

## Start Raven-server after gufo has loaded its model

*Cluster: services · Cost: S · Gate: one autostart with Raven's new driver log first, to confirm the cause · Filed: 2026-12-29*

Raven-server's websearch failed to start Chrome at 7 of 8 autostarts on the AI server between 2026-12-19 and
12-28. Each attempt gave up after 78–112 s and fell back to Firefox, so raven-mcp came up 1.5–2 minutes
late. Each time, gufo began loading its model in the same second. Restarted from m97 with gufo loaded and
idle (2026-12-29), Chrome started in under a second, as it does from a shell. So contention with the model
load is the likely cause, not yet confirmed.

**The fix is one line in `services.raven_server_service`: `after=("gufo",)`**, as Open WebUI has, plus a clause
in `Hub._start_in_order`'s docstring and a test. `after` only orders the starts: a gufo that fails to start
does not keep Raven-server from starting (`_in_order` gathers with `return_exceptions=True`). Juha's
suggested direction (2026-12-29): the other services wait while gufo loads.

**Why the gate:** Raven now logs why Chrome failed to start (Raven `416e997d`). With the fix in place, Chrome
probably stops failing, and that log never shows the reason. So read it at one autostart first:
`journalctl --user -u m97-raven-server | grep "Chrome unavailable"`.

Discovered while checking raven-mcp's tools in Open WebUI (2026-12-29).

## Retake the README screenshot and release 0.4.1, once the traffic chart has two weeks of data

*Cluster: release · Cost: S · Gate: 2026-12-31, the first day the 14-day traffic chart is full · Filed: 2026-12-17*

Traffic counting began on 2026-12-17, partway through the day, so the chart's 14 days are all counted days
from 2026-12-31 on. Then retake `docs/media/dashboard.png` as CLAUDE.md describes (two chats running,
history collected, 1280 px wide, full page, the hostname replaced with `ai-server`), so that it shows the
Network card, the regrouped cards and the traffic chart; and release 0.4.1 with the `release` skill. The
changelog's 0.4.1 entries are already written.

## Try YaRN for contexts above Flash-Next's native 262,144

*Cluster: gufo tuning · Cost: S · Gate: a quiet window on the AI server, end of week 49 or week 50 · Filed: 2026-11-30*

Config only: under `[gufo]` in the server's own settings, `context = 524288` (or another size to try) and
`extra_args = ["--enable-yarn"]`, then restart m97 and gufo. gufo keeps each session on the native context
until it holds more than 262,144 tokens. The cache of past tokens is 27.7 KiB per token per session, so each
session at 512 Ki would take about 13.9 GiB of GTT against 6.9 GiB now; with two sessions, about 14 GiB more
than today, out of the ~16 GiB of GTT headroom, and that headroom is also wanted for an image generator.

**The GTT comes out of the same RAM, and that is the tighter limit.** With 11 GiB available on 2026-11-30,
14 GiB more would cross earlyoom's 2 GiB tripwire. Make room in gufo's RAM prompt cache, 7.2 GiB then, with
`--cache-ram-bytes` in the same `extra_args`; or try one longer session, or a smaller step such as 384 Ki.
Then see what quality holds past the native length.

What to test it with is still to be designed. Candidates raised (2026-12-10): a long agentic dev session in
pi, watching whether and how much the work degrades as the context fills; scientific fulltext analysis tasks;
or tasks designed for the purpose.

## Declined

- **vnstat for the network tally.** m97 counts traffic itself from `/proc/net/dev`, which keeps the dependencies minimal. Its handling of counter resets and 32-bit wraparound is a line each now that the kernel's counters are 64-bit, and the gap while m97 is down is recovered within a boot from the counters saved beside the tally. Its one real gain, counting while m97 is down, matters little with m97 running as an always-on service. (Declined 2026-12-17.)
