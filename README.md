# Virtual Office for Hermes

See what your Hermes agent is doing, live. A mission-control board where
each agent shows up as a person working in a little office — which room they
are in, what they are doing right now, today's call/token/cost totals, and a
live event log.

## One agent or many

Most people run a single Hermes agent — the board works exactly the same
with one: it renders one card for the one agent you configure. Got a second
agent on another machine? Add one entry in the collector and one in the
dashboard config, and a second card appears automatically. There is no
hard-coded agent count anywhere.

## How it works

```
Hermes host(s) ──SSH (read-only probe)──> collector ──scp──> web server
                                                              │
dashboard (index.html, static) ────────fetch status.json ─────┘
```

1. **`collector/remote_probe.py`** runs on each Hermes host via SSH stdin. It
   reads only operational metadata from the Hermes runtime: gateway state
   (`~/.hermes/gateway_state.json`), usage history from the 9Router database
   (provider, model, tokens, cost, status), the latest session counters from
   `~/.hermes/state.db`, and structured log events (tool name + kind only).
   No message content, no chat ids, no log payloads, no keys.
2. **`collector/collect_status.py`** runs on your own machine (cron, every 2
   minutes). It probes every agent, merges the results into one
   `status.json`, publishes it to your web server, and verifies the publish.
3. **`index.html`** is a static page. It polls the feed every 15 seconds and
   renders the board. If the live fetch is blocked (some clients block
   cross-origin fetches), it falls back to the built-in demo snapshot so the
   board still renders.

## Quick start — single Hermes agent

1. Clone the repo and open `index.html` — it works out of the box on the
   included demo snapshot (fake agents Atlas and Nova, fake numbers).
2. Point it at your own feed: edit the `CONFIG` block at the top of
   `index.html` — set `FEED_URL` to your published `status.json` and
   `AGENT_NAMES` to one entry, e.g. `{hermes:'Hermes'}` (the key must match
   the `key` in the collector config).
3. Configure the collector: edit the `CONFIG` block in
   `collector/collect_status.py` — one `AGENTS` entry for your Hermes host
   (`key`, SSH alias in `~/.ssh/config`, host timezone, model line), plus
   `PUBLISH_HOST`, `PUBLISH_PATH`, and `FEED_URL`.
4. Run the collector on a schedule (see `examples/cron.txt`) and serve
   `index.html` next to your feed (see `examples/nginx-mission.conf`).

## Adding a second agent

Add one entry to `AGENTS` in `collector/collect_status.py` (the new host's
SSH alias) and one entry to `AGENT_NAMES` in `index.html`. The board builds
one card per entry — no HTML changes needed.

## Configuration

`index.html` config block:

| Setting | Default | Notes |
| --- | --- | --- |
| `FEED_URL` | `./status.json` | URL of the published feed JSON. |
| `SHOW_COST` | `true` | Set `false` to hide every `$` amount on the board (task line, today line, event log). |
| `POLL_MS` | `15000` | Live-feed poll interval. |
| `STALE_MS` | `5*60*1000` | Feed older than this counts as offline. |
| `AGENT_NAMES` | `{atlas:'Atlas', nova:'Nova'}` | Agent ids (feed keys) and display names. One entry = one card. |
| `SNAPSHOT` | demo data | Built-in fallback data. Set to `null` to show nothing until the first live fetch succeeds. |

`collector/collect_status.py` config block: `AGENTS`, `PUBLISH_HOST`,
`PUBLISH_PATH`, `FEED_URL` (see the comments in the file).

Zone labels (`Meja Kerja`, `Perpustakaan`, `Dev Room`, `Ruang Dokumen`,
`Pantry`) are the room names on the board; rename them in the `ZONES` /
`TOOL_ZONE` maps in `collector/collect_status.py` and the matching
`ZONE_BY_NAME` map in `index.html`.

## Feed format

`status.json` (`feed_version: 1`):

```json
{
  "generated_at_utc": "2026-11-29T10:32:02Z",
  "generated_at_wib": "2026-11-29T17:32:02+07:00",
  "agents": {
    "atlas": {
      "status": "WORKING",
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
ids, no credentials, no raw log lines. The snapshot bundled in `index.html`
is demo data; never paste a snapshot of your real feed into a public copy.

## License

MIT — see `LICENSE`.
