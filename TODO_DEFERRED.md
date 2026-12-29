# Deferred TODOs

<!-- New items go below this line. -->

## Retake the README screenshot, once the traffic chart has two representative weeks

*Cluster: release · Cost: S · Gate: two weeks of ordinary use of the AI server, likely the second half of January 2027 · Filed: 2026-12-17*

Retake `docs/media/dashboard.png` as CLAUDE.md describes (two chats running, history collected, 1280 px
wide, full page, the hostname replaced with `ai-server`), so that it shows the Network card, the regrouped
cards and the traffic chart. 0.5.0 went out with the old screenshot, so its PyPI page shows the page
without them; the README on GitHub updates with the commit.

The chart wants two weeks of ordinary use: the second half of December 2026 was mostly holiday, with the
machine little used (Juha, 2026-12-29).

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
