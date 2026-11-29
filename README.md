# Virtual Office for Hermes

See what your Hermes agent is doing, live. A mission-control board where
each agent shows up as a person working in a little office — which room they
are in, what they are doing right now, today's call/token/cost totals, and a
live event log.

## Plug and play — one command

```bash
git clone https://github.com/reaperads/virtual-office-hermes.git
cd virtual-office-hermes
# edit config.json: set your agent's SSH alias (or "localhost"), timezone, model line
node server.js
# open http://localhost:3000
```

Node >= 18, no dependencies, no build step. The server probes your agent
every 2 minutes and serves the board — add an agent to `config.json` and a
new card appears on the board automatically. No HTML editing, no cron, no
second machine. Your timezone is used for every clock on the board, and
`?feed=` / `?cost=0` override the feed URL and cost display per visit.

## How it works

```
Hermes host(s) ──SSH (read-only probe)──> server.js ──HTTP──> your browser
                                              │
                                   index.html (the board) ──┘
```

1. **`server.js`** (Node, stdlib only) loads `config.json`, probes every
   agent on a schedule, merges the results into one live feed, and serves
   the board at `/`, the feed at `/api/status` (and `/status.json`), and a
   health check at `/health`.
2. **`collector/remote_probe.py`** runs on each Hermes host via SSH stdin
   (or directly, when the agent's `host` is `"localhost"`). It reads only
   operational metadata from the Hermes runtime: gateway state
   (`~/.hermes/gateway_state.json`), usage history from the 9Router database
   (provider, model, tokens, cost, status), the latest session counters from
   `~/.hermes/state.db`, and structured log events (tool name + kind only).
   No message content, no chat ids, no log payloads, no keys.
3. **`index.html`** is the board. It tries its feed sources in order
   (`?feed=` param, `/api/status`, `./status.json`), polls every 5 seconds,
   and renders everything from the feed: agent cards, rooms, traffic, log.
   If every source fails it shows runtime demo data, clearly labelled
   SNAPSHOT, so the board never renders blank.

## One agent or many

Most people run a single Hermes agent — the board works exactly the same
with one: it renders one card for the one agent you configure. Got a second
agent on another machine? Add one entry in `config.json` and a second card
appears automatically. There is no hard-coded agent count anywhere — the
board builds its cards from the feed, and the rooms from the feed's room
list. Rename the rooms in `config.json` (`zones` / `toolZones`) and the
board follows.

## Configuration — `config.json`

| Setting | Default | Notes |
| --- | --- | --- |
| `port` | `3000` | HTTP port the server listens on. |
| `pollIntervalSec` | `120` | How often agents are probed. |
| `displayTzOffsetHours` | `7` | Offset used for the feed's display timestamps. |
| `showCost` | `true` | Set `false` to hide every `$` amount on the board. |
| `agents` | demo | One entry per agent: `key` (feed id), `displayName`, `host` (SSH alias from `~/.ssh/config`, or `"localhost"` to probe this machine directly), `tz` (agent host timezone), `modelLine`. |
| `zones` | 5 rooms | Room names shown on the board. |
| `toolZones` | map | Which tool puts an agent in which room. |

`index.html` has a small config block too, but you rarely need it: the feed
carries the rooms, the tool map, and `showCost`, and the board takes them
from there. `?feed=` and `?cost=0` work per visit without editing anything.

## Static mode (cron + web server) — optional

If you would rather serve a static board (e.g. a public page behind nginx
or a tunnel), the Python collector is still there:

1. Configure `collector/collect_status.py` — one `AGENTS` entry per Hermes
   host, plus `PUBLISH_HOST`, `PUBLISH_PATH`, and `FEED_URL`.
2. Run it on a schedule (see `examples/cron.txt`) and serve `index.html`
   next to your feed (see `examples/nginx-mission.conf`).

The board finds `./status.json` on its own — same page, same demo
fallback, no server needed.

## Feed format

`status.json` / `/api/status` (`feed_version: 1`):

```json
{
  "generated_at_utc": "2026-11-29T10:32:02Z",
  "generated_at_wib": "2026-11-29T17:32:02+07:00",
  "showCost": true,
  "rooms": [{"name": "Meja Kerja", "tool": "thinking"}],
  "toolRooms": {"terminal": "Dev Room"},
  "agents": {
    "atlas": {
      "status": "WORKING",
      "display_name": "Atlas",
      "model_line": "demo-router/auto · demo-model",
      "last_activity_wib": "2026-11-29T17:30:00+07:00",
      "events": [{"ts": "...", "epoch": 0, "kind": "model_call",
                  "tool": "demo-router", "text": "..."}],
      "session": {"tool_call_count": 57, "message_count": 128},
      "tool_counts": {"terminal": 2},
      "sparkline_60m": [0, 0, 1, "..."],
      "zones": {"Meja Kerja": 2},
      "usage_daily": [{"date": "2026-11-29", "requests": 42, "cost": 1.24}]
    }
  }
}
```

## Privacy

The feed carries operational metadata only — no message content, no chat
ids, no credentials, no raw log lines. The demo data is generated in the
browser at runtime and is fake; never paste a snapshot of your real feed
into a public copy.

## License

MIT — see `LICENSE`.
