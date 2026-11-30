# Deferred TODOs

<!-- New items go below this line. -->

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

## README screenshot with the Usage card

*Cluster: docs · Cost: S · Gate: the 14-day window full, from 2026-12-04 · Filed: 2026-11-24*

`docs/media/dashboard.png` predates the Usage card. Retake it once the card's 14 days are all counted: m97
began counting on 2026-11-20, partway through the day, so the first window with no partial day at its start
is the one shown from 2026-12-04. Taken as `CLAUDE.md` says under "Checking the page": two chats running,
some history collected, a 1280 px viewport, full page, the hostname replaced.

Decided with Juha when 0.3.0 was released (2026-11-24).
