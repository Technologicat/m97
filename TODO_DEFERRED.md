# Deferred TODOs

<!-- New items go below this line. -->

## Hold back a service's start while another is starting and the machine is heavily loaded

*Cluster: services · Cost: ? · Gate: a design for "heavily loaded" · Filed: 2026-12-29*

While gufo loads its model at autostart (about 130 s), whatever else starts then is slowed badly. Two cases on
the AI server:

- **Raven-server's Chrome launch** failed at 7 of 8 autostarts between 2026-12-19 and 12-28, each after
  78–112 s, and fell back to Firefox. With gufo loaded and idle, it starts in under a second.
- **raven-mcp's startup** took 122 s at the autostart of 2026-12-29, 100 s of it between initializing the
  Raven client and serving, within gufo's load (01:59:40 to 02:01:53). The same steps take 0.6 s on the idle
  machine. Chrome got through that time, having launched a second after the load began.

**Direction (Juha, 2026-12-29):** don't start more services while at least one is already starting and the
machine is heavily loaded. Rather than naming gufo as the heavy one, as an `after` entry would: there may be
others later.

**Measured on a restart of gufo, 2026-12-29 02:14–02:16:** the load is I/O. `/proc/pressure/io` `some avg10`
went 0 → 13% at 5 s → 46% at 10 s → 68% at 20 s, then held at 85–87% for about 100 s, and fell off once
gufo was ready (112 s). Memory pressure stayed at 0 throughout. 112 s of I/O stall had also accumulated
since the boot, during which nothing else ran.

**The stall needs a cold page cache, as far as one run says.** Raven-server and raven-mcp restarted during
that load at 46% pressure, in 8 s and 2 s, Chrome included, with their files cached from minutes earlier. At
boot, all of it comes from the disk, competing with gufo's reads. Not tested with dropped caches.

**A design constraint that follows:** autostart starts everything at once, and the pressure takes 5–10 s
to show. So a check of the pressure at the moment of a start sees none. The gate has to space the starts
as well: start one, and the next once that one is ready or the pressure is low after a settling time.

**Not `after`:** it means "needs". `_needs_missing` refuses a manual Start while a service in it is not
running, so `after=("gufo",)` on Raven-server would keep it from being started by hand while gufo is down.

Discovered while checking raven-mcp's tools in Open WebUI (2026-12-28/29).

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
